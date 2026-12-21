# -*- coding: utf-8 -*-
"""MVD · настройки и секреты — единая точка редактирования.

Идея «по красоте»: код трогать не нужно.
  mvd/secrets/truestats.env   — только секреты (chmod 600, в git не попадает)
  mvd/settings.json           — всё остальное, правится из вкладки «Настройки» в браузере
Секретное поле в API всегда отдаётся маскированным; настоящее значение уходит только
на сервер TS.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "secrets" / "truestats.env"
SETTINGS = ROOT / "settings.json"
_LOCK = threading.Lock()

DEFAULTS = {
    "period_days": 7,                 # окно дневного среза при синхронизации
    "reload_days": 7,                 # перезаписывать последние N дней (начисления «доливаются»)
    "drr_base": "drr",                # какой ДРР считать основным: drr | drrSum | drrz | drrBonus | drr_after_spp
    "theme": "auto",                  # light | dark | auto
    "light_hours": [7, 19],           # авто-тема по времени
    "budget_daily": 10000,            # суточный бюджет TS на токен
    "min_interval": 1.05,             # троттл, сек (60/мин)
    "products_pages": 3,              # сколько страниц main/products тянуть за прогон (50 артикулов/стр.)
    "backfill_from": "2025-04-15",    # с какой даты тянем историю
    "cabinets_enabled": False,        # слой кабинетов (воронка/индекс цены) — ещё не включён
    "onec_enabled": False,            # 1С — в статусе «ожидание»
    "onec_inbox": [],                 # пути и маски, когда 1С начнёт выгружать
    "save_raw": True,                 # доказательная база: сырые ответы на диске
}
SECRET_KEYS = ("TRUESTATS_TOKEN",)


def read_secret(key: str = "TRUESTATS_TOKEN") -> str | None:
    v = os.environ.get(key)
    if v:
        return v.strip()
    if SECRETS.exists():
        for line in SECRETS.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def write_secret(key: str, value: str) -> None:
    """Обновить ОДНУ строку секрета, сохранив комментарии и формат файла."""
    value = value.strip()
    if key == "TRUESTATS_TOKEN" and not re.match(r"^ts_[0-9a-f]{40,}$", value):
        raise ValueError("Похоже, это не токен TrueStats: ждём ts_<hex≥40>, получилась длина "
                         f"{len(value)}. Ничего не записывал.")
    SECRETS.parent.mkdir(exist_ok=True)
    lines = SECRETS.read_text(encoding="utf-8-sig").splitlines() if SECRETS.exists() else []
    done = False
    for i, line in enumerate(lines):
        if line.strip().startswith(f"{key}="):
            lines[i] = f"{key}={value}"; done = True; break
    if not done:
        lines.append(f"{key}={value}")
    SECRETS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(SECRETS, 0o600)
    except OSError:
        pass


def mask(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 12:
        return value[:3] + "…"
    return f"{value[:8]}…{value[-4:]}"          # префикс+хвост: по ним узнаёт свой токен, подсмотреть нельзя


def load() -> dict:
    cur = dict(DEFAULTS)
    if SETTINGS.exists():
        try:
            cur.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            pass
    return cur


def save(patch: dict) -> dict:
    with _LOCK:
        cur = load()
        clean = {}
        for k, v in (patch or {}).items():
            if k in SECRET_KEYS:
                if v:                                   # пустая строка = не менять
                    write_secret(k, str(v))
                continue
            if k not in DEFAULTS:
                continue                                # никаких новых полей через API
            if isinstance(DEFAULTS[k], bool):
                v = bool(v)
            elif isinstance(DEFAULTS[k], (int, float)) and not isinstance(DEFAULTS[k], bool):
                v = type(DEFAULTS[k])(float(v))
            elif isinstance(DEFAULTS[k], list):
                v = list(v) if isinstance(v, list) else [x.strip() for x in str(v).splitlines() if x.strip()]
            clean[k] = v
        cur.update(clean)
        SETTINGS.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return cur


def public_view() -> dict:
    tok = read_secret()
    st = load()
    return {
        "settings": st,
        "token": {"present": bool(tok), "masked": mask(tok), "source":
                  "окружение TRUESTATS_TOKEN" if os.environ.get("TRUESTATS_TOKEN")
                  else str(SECRETS.relative_to(ROOT)) if SECRETS.exists() else "не задан"},
        "defaults": DEFAULTS,
        "drr_options": [
            ("drr", "TS: Реклама ÷ Реализация (до СПП)"),
            ("drrSum", "TS: Реклама с бонусами ÷ Реализация"),
            ("drrz", "TS: Реклама ÷ Сумма заказов"),
            ("drrBonus", "TS: Бонусы ÷ Реализация"),
            ("drr_after_spp", "MVD: Реклама ÷ Продажи после СПП (методология NEXORA)"),
        ],
    }


if __name__ == "__main__":
    print(json.dumps(public_view(), ensure_ascii=False, indent=1))
