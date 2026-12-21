# -*- coding: utf-8 -*-
"""MVD · фоновые задания.

Долгие выгрузки (размеры из TS, кабинет Ozon, недели Картины) не вешают HTTP-запрос:
запускаем в потоке, страница крутит статус и в конце перезапрашивает данные.
Правила: одно задание одного ключа параллельно; падение пишется в журнал с трейсбеком;
БД на поток своя (sqlite-соединение не передаём между потоками).
"""
from __future__ import annotations

import threading
import traceback
from datetime import datetime

import mvdlog as LOG
from db import connect

_lock = threading.Lock()
_jobs = {}


def _finish(key, ok, result=None, err=None):
    with _lock:
        j = _jobs.get(key) or {}
        j.update(running=False, ok=ok, result=result, error=err,
                 finished=datetime.now().isoformat(timespec="seconds"))
        _jobs[key] = j


def start(key: str, fn, *args, label: str = "", **kw) -> dict:
    """Запустить fn(conn, *args, **kw) в потоке. Если такое же уже идёт — не дублируем."""
    with _lock:
        cur = _jobs.get(key)
        if cur and cur.get("running"):
            return {**cur, "started": False, "note": "уже выполняется"}
        _jobs[key] = {"key": key, "label": label or key, "running": True, "started_at":
                      datetime.now().isoformat(timespec="seconds"), "log": []}

    def run():
        conn = connect()
        LOG.info("jobs", f"задание «{key}» началось", label=label or key)
        try:
            res = fn(conn, *args, **kw)
            _finish(key, bool(res.get("ok", True) if isinstance(res, dict) else True), res)
            LOG.info("jobs", f"задание «{key}» закончилось", result=str(res)[:240])
        except Exception as e:
            _finish(key, False, None, f"{type(e).__name__}: {str(e)[:240]}")
            LOG.error("jobs", f"задание «{key}» упало", exc=e)
        finally:
            conn.close()

    threading.Thread(target=run, daemon=True, name=f"mvd-{key}").start()
    return {**_jobs[key], "started": True}


def state(key: str = "") -> dict:
    with _lock:
        if key:
            j = dict(_jobs.get(key) or {})
            if j.get("error"):
                j["trace_hint"] = "подробности — в системном журнале (раздел «Журнал»)"
            return j or {"running": False}
        return {k: {kk: vv for kk, vv in v.items() if kk != "log"} for k, v in _jobs.items()}


def running() -> list:
    with _lock:
        return [k for k, v in _jobs.items() if v.get("running")]
