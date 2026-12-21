# -*- coding: utf-8 -*-
"""MVD — клиент TrueStats Public API (только чтение).

Фиксированные параметры (проверено живым запросом 06.12.2026):
  BASE = https://api.truestats.ru        (НЕ /api/public — там только страница документации)
  auth = заголовок X-Api-Token
  лимиты = 60 запросов/мин и 10 000/сутки НА ТОКЕН (429 + X-RateLimit-* / Retry-After)

Правила проекта NEXORA перенесены сюда: адаптивный троттл, пауза из текста ошибки,
сырые ответы сохраняются как доказательная база, отсутствие данных = None (не 0).
"""
from __future__ import annotations

import json
import os
import time
import threading
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

BASE = "https://api.truestats.ru"
ROOT = Path(__file__).resolve().parent.parent          # .../mvd
RAW = ROOT / "data" / "raw" / "truestats"


def load_token() -> str:
    """Токен берём из окружения или из secrets/truestats.env. В логи не пишем."""
    tok = os.environ.get("TRUESTATS_TOKEN")
    if tok:
        return tok.strip()
    for p in (ROOT.parent / "secrets" / "truestats.env", ROOT / ".env"):
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith("TRUESTATS_TOKEN="):
                    return line.split("=", 1)[1].strip()
    raise RuntimeError("TRUESTATS_TOKEN не найден (secrets/truestats.env)")


class RateBudget:
    """Счётчик суточного бюджета: 10 000 запросов на токен."""

    def __init__(self, limit: int = 10_000):
        self.limit = limit
        self.day = date.today()
        self.used = 0
        self._lock = threading.Lock()

    def take(self) -> None:
        with self._lock:
            if date.today() != self.day:
                self.day, self.used = date.today(), 0
            if self.used >= self.limit:
                raise RuntimeError("Суточный бюджет TrueStats исчерпан (10 000 запросов)")
            self.used += 1


class TrueStatsClient:
    def __init__(self, token: str | None = None, min_interval: float = 1.05, save_raw: bool = True):
        self.token = token or load_token()
        self.min_interval = min_interval      # 60/мин => >= 1.0 c
        self.save_raw = save_raw
        self.budget = RateBudget()
        self._lock = threading.Lock()
        self._last = 0.0
        self.calls = 0

    # --- троттл: базовый шаг, при 429 поднимаемся до Retry-After, потом снижаемся ---
    def _wait(self) -> None:
        with self._lock:
            delta = time.monotonic() - self._last
            if delta < self.min_interval:
                time.sleep(self.min_interval - delta)
            self._last = time.monotonic()

    def request(self, method: str, path: str, body: dict | None = None,
                params: dict | None = None, retries: int = 4, tag: str = ""):
        url = BASE + path
        if params:
            from urllib.parse import urlencode
            url += "?" + urlencode(params, doseq=True)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        last_err = None
        for attempt in range(retries):
            self._wait()
            self.budget.take()
            self.calls += 1
            req = urllib.request.Request(
                url, data=payload, method=method,
                headers={
                    "X-Api-Token": self.token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "MVD/0.1 (TrueStats read-only)",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    raw = r.read().decode("utf-8", "ignore")
                data = json.loads(raw) if raw else None
                if self.save_raw:
                    self._save(method, path, body, params, data, tag)
                # успех — плавно возвращаемся к базовому интервалу
                self.min_interval = max(1.05, self.min_interval * 0.9)
                return data
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "ignore")[:500]
                last_err = f"HTTP {e.code}: {detail}"
                if e.code == 429:
                    wait = float(e.headers.get("Retry-After") or 30)
                    self.min_interval = min(30.0, max(self.min_interval, wait / 2))
                    time.sleep(min(wait, 120))
                    continue
                if e.code in (401, 403):
                    raise RuntimeError(f"Доступ запрещён ({e.code}). {detail}") from None
                if e.code >= 500 and attempt < retries - 1:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise RuntimeError(last_err) from None
            except Exception as e:                                  # сеть/таймаут
                last_err = f"{type(e).__name__}: {e}"
                if attempt < retries - 1:
                    time.sleep(2 * (attempt + 1))
                    continue
        raise RuntimeError(f"Не удалось выполнить {method} {path}: {last_err}")

    def get(self, path, params=None, tag=""):
        return self.request("GET", path, params=params, tag=tag)

    def post(self, path, body, tag=""):
        return self.request("POST", path, body=body, tag=tag)

    def _save(self, method, path, body, params, data, tag):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        slug = (tag or path.strip("/").replace("/", "_"))[:80]
        d = RAW / slug
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{stamp}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        meta = {"method": method, "path": path, "body": body, "params": params, "at": stamp}
        (d / f"{stamp}.request.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    c = TrueStatsClient()
    r = c.get("/v1/data-readiness", tag="probe_readiness")
    print("data-readiness items:", len(r.get("items", [])), "| calls:", c.calls,
          "| budget used:", c.budget.used)
