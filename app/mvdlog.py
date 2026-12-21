# -*- coding: utf-8 -*-
"""MVD · системный журнал.

Зачем: пользователь скачивает файл и отдаёт агенту — по нему видно, что реально происходило:
какие ручки дёргались, сколько заняли, что упало с трейсбеком, что пришёл из браузера.
Пишем JSONL: одна строка = одно событие, читается и человеком, и машиной.

Правила:
  · секреты в журнал не пишутся НИКОГДА (токены/ключи режутся mask_secret);
  · файл растёт днями, держим не больше KEEP дней и MAX_MB на файл;
  · падение журнала не должно уронить приложение — log() молча глотает свои ошибки.
"""
from __future__ import annotations

import json
import os
import re
import threading
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "data" / "logs"
KEEP_DAYS = 14
MAX_MB = 8
_LOCK = threading.Lock()

# что считать секретом в значениях
_SECRET_KEY = re.compile(r"(api[_-]?key|token|secret|password|client[_-]?id)", re.I)
_LONG = re.compile(r"\b[A-Za-z0-9_-]{24,}\b")


def mask_secret(v):
    """Не светить токены в журнале: ключи площадок — это то, что не должно уезжать в чаты."""
    if isinstance(v, dict):
        return {k: ("***" if _SECRET_KEY.search(str(k)) and vv else mask_secret(vv))
                for k, vv in v.items()}
    if isinstance(v, (list, tuple)):
        return [mask_secret(x) for x in v]
    if isinstance(v, str) and _LONG.search(v):
        return _LONG.sub(lambda m: m.group(0)[:6] + "…" + m.group(0)[-4:], v)
    return v


def _path(day: date | None = None) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR / f"mvd-{(day or date.today()).isoformat()}.jsonl"


def log(level: str, area: str, msg: str, **ctx):
    entry = {"t": datetime.now().isoformat(timespec="milliseconds"), "lvl": level,
             "area": area, "msg": str(msg)[:600]}
    if ctx:
        entry["ctx"] = mask_secret(ctx)
    try:
        line = json.dumps(entry, ensure_ascii=False, default=str)
    except Exception:
        return
    try:
        with _LOCK:
            p = _path()
            if p.exists() and p.stat().st_size > MAX_MB * 1024 * 1024:
                p = p.with_name(p.name.replace(".jsonl", f".{datetime.now():%H%M%S}.jsonl"))
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except OSError:
        pass


def info(area, msg, **ctx):  log("info", area, msg, **ctx)
def warn(area, msg, **ctx):  log("warn", area, msg, **ctx)


def error(area, msg, exc=None, **ctx):
    ctx = dict(ctx)
    if exc is not None:
        ctx["trace"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-2500:]
        ctx["type"] = type(exc).__name__
    log("error", area, msg, **ctx)


def rotate():
    """Старые дни долой — журнал не должен съесть диск."""
    cut = date.today() - timedelta(days=KEEP_DAYS)
    n = 0
    for p in sorted(LOG_DIR.glob("mvd-*.jsonl")) if LOG_DIR.exists() else []:
        m = re.search(r"mvd-(\d{4}-\d{2}-\d{2})", p.name)
        if m and date.fromisoformat(m.group(1)) < cut:
            try:
                p.unlink(); n += 1
            except OSError:
                pass
    return n


def files() -> list:
    if not LOG_DIR.exists():
        return []
    out = []
    for p in sorted(LOG_DIR.glob("mvd-*.jsonl"), reverse=True):
        m = re.search(r"mvd-(\d{4}-\d{2}-\d{2})", p.name)
        out.append({"name": p.name, "day": m.group(1) if m else "", "size": p.stat().st_size,
                    "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")})
    return out


def tail(n: int = 300, lvl: str = "", area: str = "", day: str = "") -> dict:
    days = [day] if day else [f["day"] for f in files()][:2]
    rows = []
    for d in days:
        p = LOG_DIR / f"mvd-{d}.jsonl"
        if not p.exists():
            continue
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            chunk = f.readlines()
        for line in chunk:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if lvl and e.get("lvl") != lvl:
                continue
            if area and area not in str(e.get("area", "")):
                continue
            rows.append(e)
    rows.sort(key=lambda x: x.get("t", ""))
    return {"events": rows[-int(n):], "total": len(rows), "files": files(),
            "counts": {k: sum(1 for x in rows if x.get("lvl") == k) for k in ("info", "warn", "error")}}


def as_text(day: str = "") -> str:
    """Человекочитаемый дамп для скачивания: одной строкой на событие."""
    out = [f"# MVD · системный журнал · {datetime.now():%Y-%m-%d %H:%M} · файл mvd-{day or date.today().isoformat()}.jsonl",
           "# формат: время | уровень | область | сообщение | контекст", ""]
    for e in tail(20000, day=day)["events"]:
        ctx = ""
        if e.get("ctx"):
            ctx = " ".join(f"{k}={str(v)[:160]}" for k, v in e["ctx"].items())
        out.append(f"{e.get('t','')} | {e.get('lvl',''):5} | {e.get('area',''):18} | {e.get('msg','')} | {ctx}".rstrip(" |"))
    return "\n".join(out) + "\n"


def summarize(hours: int = 24) -> dict:
    """Короткая сводка для карточки в интерфейсе: что вообще происходило."""
    since = datetime.now() - timedelta(hours=hours)
    rows = tail(20000)["events"]
    fresh = [r for r in rows if r.get("t", "") >= since.isoformat(timespec="milliseconds")]
    areas = {}
    for r in fresh:
        a = r.get("area", "?")
        d = areas.setdefault(a, {"info": 0, "warn": 0, "error": 0})
        d[r.get("lvl", "info")] = d.get(r.get("lvl", "info"), 0) + 1
    return {"events": len(fresh), "errors": sum(1 for r in fresh if r.get("lvl") == "error"),
            "warns": sum(1 for r in fresh if r.get("lvl") == "warn"),
            "areas": sorted(areas.items(), key=lambda kv: -sum(kv[1].values()))[:12],
            "last": fresh[-1] if fresh else None}


def env_hint() -> str:
    return os.environ.get("MVD_LOG", "on")
