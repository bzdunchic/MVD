# -*- coding: utf-8 -*-
"""MVD — запуск одним скриптом:  python mvd.py [порт] [--doctor] [--repair] [--no-browser]

Правило запуска: окно НЕ должно молча закрываться. Любая ошибка пишется в
data/logs/boot-error.log, показывается в консоли и окно ждёт Enter — иначе
пользователь видит только «старт бат свернулся и пропал».

Зависимости: только стандартная библиотека Python 3.8+ (аннотации отложены).
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "app"))
LOGDIR = ROOT / "data" / "logs"


def _console() -> None:
    """Консоль Windows по умолчанию cp866: печать «→» или «₽» роняет процесс
    UnicodeEncodeError'ом. Переводим потоки в UTF-8 с заменой непечатаемого."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                          # noqa: BLE001
            pass


def _hold(text: str = "") -> None:
    if text:
        print(text, flush=True)
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            input("\nНажмите Enter, чтобы закрыть окно… ")
    except Exception:                                              # noqa: BLE001
        pass


def _env_report() -> str:
    import platform
    return (f"python={sys.version.split()[0]} exe={sys.executable}\n"
            f"os={platform.platform()} cwd={os.getcwd()}\n"
            f"argv={sys.argv}\n")


def free_port(port: int) -> int:
    """Порт занят (например, уже запущен второй MVD) — не падаем, а берём следующий."""
    for p in range(port, port + 12):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", p))
                return p
            except OSError:
                continue
    return port


def _browser_when_ready(port: int) -> None:
    """Браузер открываем ПОСЛЕ того, как сервер ответил, а не до запуска —
    иначе первая вкладка всегда «сайт недоступен»."""
    import urllib.request
    url = f"http://127.0.0.1:{port}/api/health"
    for _ in range(120):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    webbrowser.open(f"http://localhost:{port}")
                    return
        except Exception:                                          # noqa: BLE001
            continue


def doctor() -> int:
    """Самопроверка: python, файлы, БД, схема, токен, порт. Ничего не качает."""
    print("MVD · самопроверка", flush=True)
    print("  python:", sys.version.split()[0], "·", sys.executable)
    ok = True
    if sys.version_info < (3, 8):
        print("  ✗ нужен Python 3.8+ (лучше 3.11)"); ok = False
    need = ["app/server.py", "app/db.py", "app/daily.py", "app/kb.py", "app/hub.py",
            "app/static/index.html", "app/static/app.js", "mvd.py"]
    miss = [f for f in need if not (ROOT / f).exists()]
    print("  файлы:", "все на месте" if not miss else f"✗ нет {miss}")
    ok = ok and not miss
    try:
        import db as D
        c = D.connect()
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        n = c.execute("SELECT COUNT(*) FROM ts_products_daily").fetchone()[0]
        days = c.execute("SELECT COUNT(DISTINCT day) FROM ts_products_daily").fetchone()[0]
        print(f"  БД: {D.DB_PATH}")
        print(f"  таблиц: {len(tables)} · подневных строк: {n} · дней: {days}")
        c.close()
        sys.path.insert(0, str(ROOT / "tools"))
        import db_doctor
        dg = db_doctor.diagnose(D.DB_PATH)
        print(f"  целостность: {'OK' if dg['integrity'] == ['ok'] else 'НАРУШЕНА'}"
              f" · запись: {'OK' if dg['write_ok'] else 'падает'}"
              f" · открытие приложением: {'OK' if dg['app_ok'] else 'падает'}")
        if not dg["ok"]:
            print("  → запустите start.bat --repair")
        ok = ok and dg["ok"]
        try:
            import fbo as FB
            au = FB.audit_cabinets(D.connect())
            for x in au["duplicates"]:
                print(f"  ✗ задвоение кабинетов: {x['a']} и {x['b']} — {x['common']} общих SKU")
                ok = False
            for x in au["no_key"]:
                print(f"  ! {x['cab']}: нет ключа кабинета (данные TS есть, из кабинета не качаем)")
        except Exception as e:                                     # noqa: BLE001
            print("  ! проверка кабинетов:", type(e).__name__, str(e)[:100])
    except Exception as e:                                         # noqa: BLE001
        print("  ✗ БД не открывается:", type(e).__name__, str(e)[:160]); ok = False
    try:
        import settings as S
        tok = S.read_secret("TRUESTATS_TOKEN") or ""
        print("  токен TrueStats:", (tok[:6] + "…" + f"({len(tok)} симв)") if tok else "✗ нет — положите в secrets/truestats.env")
        ok = ok and bool(tok)
    except Exception as e:                                         # noqa: BLE001
        print("  ✗ секреты:", type(e).__name__, str(e)[:120])
    try:
        import keys as K
        from db import connect
        c = connect(); K.seed_once(c)
        rows = list(c.execute("SELECT marketplace,label,client_id,api_key,secret FROM cab_keys WHERE active=1"))
        print("  ключи кабинетов:", len(rows))
        for r in rows:
            print(f"    {r['marketplace']:14s} {r['label']:18s} ключ {'есть' if r['api_key'] else 'нет'}"
                  f" · client_id {r['client_id'] or '—'} · perf-secret {'есть' if r['secret'] else 'нет'}")
        c.close()
    except Exception as e:                                         # noqa: BLE001
        print("  ✗ ключи:", type(e).__name__, str(e)[:120])
    p = free_port(8788)
    print("  порт 8788:", "свободен" if p == 8788 else f"занят → возьмём {p}")
    print("ИТОГ:", "готово к запуску" if ok else "есть проблемы — см. строки с ✗")
    return 0 if ok else 1


def ensure_db(auto_repair: bool = True) -> bool:
    """База должна открываться. Если файл повреждён — чиним сами, не роняя запуск.

    Починка неразрушающая: исходный файл уезжает в data/backup/, читаемое спасается
    в новый файл, недостающее добирается из data/raw (без запросов к API).
    """
    import gc
    import sqlite3
    import db as D
    err = ""
    try:
        c = D.connect()
        c.close()
        return True
    except sqlite3.DatabaseError as e:
        err = str(e)
        # ВАЖНО: наружу из except идем текстом, а не объектом. Пока жив объект
        # исключения, жив и traceback, а в нём — кадры connect() с соединением SQLite,
        # которое на Windows держит data/mvd.db-wal. Починка не смогла бы отвести
        # журнал в backup: PermissionError [WinError 32].
        del e
    gc.collect()
    print(f"БД не открывается ({err}). Запускаю починку: копия → журнал/спасение → пересборка из сырья.",
          flush=True)
    if not auto_repair:
        print("Автопочинка отключена (--no-repair). Запустите: python mvd.py --repair", flush=True)
        raise sqlite3.DatabaseError(err)
    sys.path.insert(0, str(ROOT / "tools"))
    import db_doctor
    # force=True: приложение открыть файл не смогло, значит «целостность ok»
    # ничего не гарантирует и починка обязана идти до конца
    rep = db_doctor.repair(D.DB_PATH, force=True, app_error=err)
    if rep.get("final_app_ok"):
        c = D.connect()
        c.close()
        print("Починка завершена: база открывается, сервер поднимается.", flush=True)
        return True
    if rep.get("action") in ("salvage-pending", "fresh-pending"):
        print("Спасённая база готова и ждёт в data/ — закройте все окна MVD "
              "(лучше перезагрузите компьютер) и запустите repair.bat ещё раз.", flush=True)
        raise SystemExit(1)
    print("Починка не смогла восстановить файл — подробности в data/logs/db-repair-*.log",
          flush=True)
    raise SystemExit(1)


def run(port: int, browser: bool = True, auto_repair: bool = True, sync: bool = True) -> None:
    import ingest
    import server
    ensure_db(auto_repair=auto_repair)
    src = server.pick_source()
    if src:
        print(f"источник данных: {src}", flush=True)
    try:
        res = ingest.run()
        print(f"разбор: {res['daily']['days']} дней · {res['daily']['facts']} фактов · "
              f"{res['kpi']['kpi']} KPI · {res['products']['rows']} из "
              f"{res['products']['total_articles']} артикулов · водопад {res['kpi']['waterfall']} строк",
              flush=True)
    except Exception as e:                                         # noqa: BLE001
        # разбор снапа не критичен: сервер поднимется на том, что уже в БД
        print(f"разбор снапа пропущен ({type(e).__name__}: {str(e)[:120]}) — работаем на данных из БД",
              flush=True)
    p = free_port(port)
    if p != port:
        print(f"порт {port} занят — поднимаюсь на {p}", flush=True)
    if browser:
        threading.Thread(target=_browser_when_ready, args=(p,), daemon=True).start()
    try:
        server.main(p, sync=sync)
    finally:
        try:
            import db as D
            if D.checkpoint():
                print("WAL слит в data/mvd.db — файл можно копировать и архивировать", flush=True)
        except Exception:                                          # noqa: BLE001
            pass


def main() -> int:
    _console()
    args = sys.argv[1:]
    if "--doctor" in args:
        return doctor()
    if "--repair" in args:
        sys.path.insert(0, str(ROOT / "tools"))
        import db_doctor
        rep = db_doctor.repair(force_rebuild="--rebuild" in args, force="--force" in args)
        return 0 if rep.get("final_app_ok") or rep.get("action") == "none" else 1
    port = next((int(a) for a in args if a.isdigit()), 8788)
    try:
        run(port, browser="--no-browser" not in args, auto_repair="--no-repair" not in args,
            sync="--no-sync" not in args)
        return 0
    except KeyboardInterrupt:
        print("\nостановлено пользователем", flush=True)
        return 0
    except BaseException:                                          # noqa: BLE001
        tb = traceback.format_exc()
        LOGDIR.mkdir(parents=True, exist_ok=True)
        f = LOGDIR / "boot-error.log"
        f.write_text(_env_report() + "\n" + tb, encoding="utf-8")
        print("\n" + "=" * 62, flush=True)
        print("MVD НЕ ЗАПУСТИЛСЯ. Окно оставлено открытым специально.", flush=True)
        print("=" * 62, flush=True)
        print(tb, flush=True)
        print(f"Тот же текст сохранён: {f}", flush=True)
        print("Пришлите его ассистенту — по нему видно точную причину.", flush=True)
        _hold()
        return 1


if __name__ == "__main__":
    sys.exit(main())
