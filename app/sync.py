# -*- coding: utf-8 -*-
"""MVD · единый пульт синхронизации.

Одна страница «Синхронизация» отвечает на четыре вопроса:
  1. что качать и за какой период   → PARTS + plan()
  2. что уже лежит, где дыры        → health() (источники × кабинеты)
  3. что пошло не так               → history() + журнал области sync
  4. качается ли само               → auto()/set_auto()/tick()

Прогон идёт по частям по очереди: падение одной части не останавливает остальные,
каждая пишет свой результат в sync_step. Тяжёлые части запускаются через jobs,
поэтому HTTP-запрос не висит, а страница показывает прогресс по шагам.
"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta

import mvdlog as LOG

# ── что вообще можно качать ───────────────────────────────────────────────────
PARTS = [
    {"key": "ts_daily", "group": "TrueStats", "default": True,
     "title": "Товары по дням · основа",
     "hint": "продажи, к выводу, прибыль, заказы, остатки по каждому дню. "
             "Без этого пусты все витрины", "unit": "дней"},
    {"key": "ts_hub", "group": "TrueStats", "default": True,
     "title": "Остальные разделы TrueStats",
     "hint": "свод дня, реклама, история остатков, финоперации, себестоимость, склады",
     "unit": "источников"},
    {"key": "ts_sizes", "group": "TrueStats", "default": False,
     "title": "Размерные строки",
     "hint": "модель → цвет → размер и баркоды. Окно целиком, не по дням", "unit": "строк"},
    {"key": "ts_full", "group": "TrueStats", "default": False,
     "title": "Полный кабинет (61 страница)",
     "hint": "тяжёлый снимок всех страниц TrueStats за период — минуты. "
             "Нужен редко: основа качается частью выше", "unit": "страниц"},
    {"key": "cards", "group": "Кабинеты МП", "default": True,
     "title": "Аналитика карточек по дням",
     "hint": "показы, клики, корзины, заказы из API площадок (Ozon / WB / Яндекс). "
             "TrueStats этих данных не отдаёт", "unit": "значений"},
    {"key": "cab", "group": "Кабинеты МП", "default": True,
     "title": "Карточки, баркоды, остатки складов",
     "hint": "снимок offer_id / GTIN / остатки ФБО-ФБС + обновление базы знаний",
     "unit": "строк"},
    {"key": "perf", "group": "Кабинеты МП", "default": False,
     "title": "Ozon Performance · реклама",
     "hint": "расход и заказы по кампаниям. Нужна пара Client ID + Secret "
             "рекламного кабинета", "unit": "строк"},
]
BY_KEY = {p["key"]: p for p in PARTS}
DEFAULT_PARTS = [p["key"] for p in PARTS if p["default"]]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_run(
  id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT,
  frm TEXT, to_d TEXT, mode TEXT, parts TEXT, trigger TEXT,
  ok INTEGER DEFAULT 1, rows INTEGER DEFAULT 0, calls INTEGER DEFAULT 0, note TEXT);
CREATE TABLE IF NOT EXISTS sync_step(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, part TEXT, title TEXT,
  ok INTEGER DEFAULT 1, rows INTEGER DEFAULT 0, days INTEGER DEFAULT 0,
  calls INTEGER DEFAULT 0, secs REAL DEFAULT 0, error TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_sync_step_run ON sync_step(run_id);
CREATE TABLE IF NOT EXISTS sync_state(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sync_cab(
  key_id INTEGER, mp TEXT, label TEXT, part TEXT, ok INTEGER DEFAULT 1,
  rows INTEGER DEFAULT 0, days INTEGER DEFAULT 0, window TEXT,
  last_ok TEXT, last_try TEXT, error TEXT,
  PRIMARY KEY(key_id, part));
"""

_LOCK = threading.Lock()
_PROG = {"running": False, "run_id": 0, "frm": "", "to": "", "mode": "", "parts": [],
         "i": 0, "n": 0, "cur": "", "steps": [], "log": [], "error": "",
         "started": "", "finished": "", "trigger": "кнопка"}
_COV = {"t": 0.0, "key": None, "val": None}
_COV_TTL = 45.0


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _st_get(conn, key: str, default: str = "") -> str:
    r = conn.execute("SELECT value FROM sync_state WHERE key=?", (key,)).fetchone()
    return (r["value"] if r else "") or default


def _st_set(conn, key: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO sync_state(key,value) VALUES(?,?)", (key, str(value)))
    conn.commit()


def days_between(frm: str, to: str) -> list:
    a, b = date.fromisoformat(frm), date.fromisoformat(to)
    return [(a + timedelta(days=i)).isoformat() for i in range(max(0, (b - a).days + 1))]


def _ranges(days: list) -> list:
    """Список дней → непрерывные окна: качаем диапазонами, а не по одному дню."""
    out = []
    for d in sorted(set(days)):
        if out and (date.fromisoformat(d) - date.fromisoformat(out[-1][1])).days == 1:
            out[-1][1] = d
        else:
            out.append([d, d])
    return out


# ── покрытие: что уже загружено (кэш, чтобы страница не тормозила) ────────────
def coverage(conn, frm: str, to: str, force: bool = False) -> dict:
    import hub as HUB
    key = (frm, to)
    with _LOCK:
        if not force and _COV["val"] is not None and _COV["key"] == key \
                and time.time() - _COV["t"] < _COV_TTL:
            return _COV["val"]
    val = HUB.coverage(conn, frm, to)
    with _LOCK:
        _COV.update(t=time.time(), key=key, val=val)
    return val


def coverage_reset() -> None:
    with _LOCK:
        _COV.update(t=0.0, key=None, val=None)


def _gaps(conn, part: str, frm: str, to: str) -> list:
    """Дни, которых не хватает именно этой части (для режима «только дыры»)."""
    import daily as DL
    want = days_between(frm, to)
    if part == "ts_daily":
        return DL.coverage(conn, frm, to)["missing"]
    if part in ("ts_hub", "cards", "perf"):
        cov = coverage(conn, frm, to)
        keys = {"cards": ["cab_funnel"], "perf": ["ozon_perf"]}.get(
            part, [s["key"] for s in cov["sources"]
                   if s["kind"] == "daily" and s["key"] not in ("products_day", "cab_funnel",
                                                                "ozon_perf")])
        miss = set()
        for s in cov["sources"]:
            if s["key"] in keys and s["kind"] == "daily":
                miss.update(s.get("missing") or [])
        return [d for d in want if d in miss]
    return want


# ── план: что именно будет качаться (показать до запуска) ─────────────────────
def plan(conn, frm: str, to: str, parts=None, mode: str = "gaps") -> dict:
    ensure(conn)
    parts = [p for p in (parts or DEFAULT_PARTS) if p in BY_KEY]
    out = []
    for k in parts:
        p = BY_KEY[k]
        row = {"key": k, "title": p["title"], "group": p["group"], "hint": p["hint"],
               "unit": p["unit"]}
        if mode == "gaps" and k in ("ts_daily", "ts_hub", "cards", "perf"):
            miss = _gaps(conn, k, frm, to)
            row["days_need"] = len(miss)
            row["windows"] = _ranges(miss)[:12]
            row["skip"] = not miss
            row["why"] = "всё уже загружено" if not miss else f"не хватает {len(miss)} дн"
        else:
            row["days_need"] = len(days_between(frm, to))
            row["windows"] = [[frm, to]]
            row["skip"] = False
            row["why"] = "перезапросим окно целиком"
        out.append(row)
    return {"frm": frm, "to": to, "mode": mode, "parts": out,
            "need": sum(1 for r in out if not r["skip"])}


# ── прогон ────────────────────────────────────────────────────────────────────
def _say(msg: str) -> None:
    with _LOCK:
        _PROG["log"].append(f"{datetime.now().strftime('%H:%M:%S')} · {msg}")
        _PROG["log"] = _PROG["log"][-200:]
    LOG.info("sync", msg)


def _bad_days(conn, frm, to) -> list:
    """Дни, которые качались, но с ошибкой: их надо перезапросить, даже если строки есть."""
    try:
        return [r["day"] for r in conn.execute(
            "SELECT day FROM ts_daily_state WHERE day BETWEEN ? AND ? AND ok=0 ORDER BY day",
            (frm, to))]
    except Exception:                                                   # noqa: BLE001
        return []


def _step_ts_daily(conn, frm, to, mode) -> dict:
    import daily as DL
    r = DL.pull_range(conn, frm, to, force=(mode != "gaps"), reload_days=1)
    if mode == "gaps":
        # пустые дни докачал pull_range; ошибочные (ok=0) перезапрашиваем отдельно
        again = [d for d in _bad_days(conn, frm, to)]
        rows, calls, errs = int(r.get("rows") or 0), int(r.get("calls") or 0), []
        for d in again:
            try:
                one = DL.pull_day(conn, d)
                rows += int(one.get("rows") or 0)
                calls += int(one.get("calls") or 0)
                LOG.info("sync", f"ошибочный день {d} перезапрошен: {one.get('rows')} строк")
            except Exception as e:                                      # noqa: BLE001
                errs.append(f"{d}: {str(e)[:100]}")
                LOG.error("sync", f"день {d} снова не скачался", exc=e)
        if again:
            r = {**r, "rows": rows, "calls": calls,
                 "days": int(r.get("days") or 0) + len(again),
                 "retried": again,
                 "ok": bool(r.get("ok", True)) and not errs,
                 "error": (str(r.get("error") or "") + "; ".join(errs)).strip("; ")[:300]}
    return r


def _step_ts_hub(conn, frm, to, mode) -> dict:
    import hub as HUB
    cov = coverage(conn, frm, to)
    skip = {"products_day", "sizes", "cab_funnel", "cab_products", "cab_wh_stock", "ozon_perf"}
    keys = [s["key"] for s in cov["sources"] if s["key"] not in skip]
    if mode == "gaps":
        keep = []
        for s in cov["sources"]:
            if s["key"] in keys and (s.get("missing") or s["kind"] != "daily"):
                keep.append(s["key"])
        keys = keep or keys
    if not keys:
        return {"ok": True, "rows": 0, "note": "всё уже загружено", "done": 0, "total": 0}
    r = HUB.pull_all(conn, frm, to, keys)
    rows = sum(int(x.get("rows") or 0) for x in r.get("results") or [])
    return {"ok": r.get("ok"), "rows": rows, "calls": sum(int(x.get("calls") or 0)
                                                         for x in r.get("results") or []),
            "done": r.get("done"), "total": r.get("total"),
            "error": "; ".join(f"{x['source']}: {x.get('error')}" for x in r.get("results") or []
                               if not x.get("ok"))[:300],
            "detail": r.get("results")}


def _step_ts_sizes(conn, frm, to, mode) -> dict:
    import sizes as SZ
    r = SZ.pull(conn, frm=frm, to=to)
    return {"ok": bool(r.get("ok", True)), "rows": int(r.get("rows") or 0),
            "calls": int(r.get("calls") or 0), "error": r.get("error") or "",
            "articles": r.get("articles")}


def _count_facts(conn) -> int:
    n = 0
    for tb in ("ts_facts_daily", "ts_products_daily", "ts_agg_summary"):
        try:
            n += int(conn.execute(f"SELECT COUNT(*) FROM {tb}").fetchone()[0])
        except Exception:                                               # noqa: BLE001
            pass
    return n


def _step_ts_full(conn, frm, to, mode) -> dict:
    """Полный прогон TS. live.sync() фоновый: ждём его окончания и считаем реальный прирост."""
    import live
    before = _count_facts(conn)
    r = live.sync(cfg={"frm": frm, "to": to}, force=True, keep_window=True)
    if not r.get("started"):
        return {"ok": False, "rows": 0, "error": str(r.get("reason") or "прогон не стартовал")}
    waited, limit = 0.0, 40 * 60.0
    while waited < limit:
        time.sleep(3)
        waited += 3
        st = live.status()
        if not st.get("running"):
            break
        _PROG["cur"] = f"Полный TrueStats · шаг {st.get('done', 0)}/{st.get('total', 0)}"
    st = live.status()
    if st.get("running"):
        return {"ok": False, "rows": max(0, _count_facts(conn) - before),
                "error": f"прогон не успел за {int(limit / 60)} мин и продолжится в фоне"}
    err = st.get("error") or ""
    got = max(0, _count_facts(conn) - before)
    LOG.info("sync", f"полный TS: +{got} строк, {st.get('calls')} запросов" + (f", ошибка {err}" if err else ""))
    return {"ok": not err, "rows": got, "calls": int(st.get("calls") or 0),
            "days": len(days_between(frm, to)), "error": str(err)[:300],
            "detail": (st.get("log") or [])[-25:]}


def _step_cards(conn, frm, to, mode) -> dict:
    import cards as CD
    log = []
    r = CD.sync_window(conn, frm, to, log=log)
    _cab_results(conn, "cards", r.get("log") or [])
    bad = [x for x in (r.get("log") or []) if x.get("stopped")]
    return {"ok": not bad, "rows": int(r.get("rows") or 0), "calls": int(r.get("calls") or 0),
            "error": "; ".join(str(x.get("label") or "") + ": " + str(x.get("stopped"))
                               for x in bad)[:300],
            "detail": log[-40:]}


def _step_cab(conn, frm, to, mode) -> dict:
    import fbo as FBO
    import kb as KB
    rows, errs, det = 0, [], []
    for mp in ("Ozon", "Wildberries"):
        try:
            r = FBO.pull_cabinet(conn, mp=mp, with_products=True)
            rows += int(r.get("products") or 0) + int(r.get("stocks") or 0)
            if r.get("error"):
                errs.append(f"{mp}: {r['error']}")
            for k in r.get("keys") or []:
                if k.get("error"):
                    errs.append(f"{mp} {k.get('cab')}: {k['error']}")
            det.append({"mp": mp, "products": r.get("products"), "stocks": r.get("stocks"),
                        "error": r.get("error")})
        except Exception as e:                                          # noqa: BLE001
            errs.append(f"{mp}: {type(e).__name__} {str(e)[:120]}")
    try:
        KB.harvest(conn)
    except Exception as e:                                              # noqa: BLE001
        LOG.warn("sync", f"база знаний не обновилась: {str(e)[:120]}")
    return {"ok": not errs, "rows": rows, "error": "; ".join(errs)[:300], "detail": det}


def _step_perf(conn, frm, to, mode) -> dict:
    """Реклама Ozon. OP.pull отдаёт values/errors по кабинетам — раскладываем честно."""
    import ozonperf as OP
    r = OP.pull(conn, frm=frm, to=to)
    cabs = r.get("cabinets") or []
    errs = r.get("errors") or []
    _cab_results(conn, "perf", [{"marketplace": "Ozon", "label": c.get("cab"),
                                 "error": c.get("error"), "rows": c.get("values") or 0,
                                 "window": [frm, to]} for c in cabs])
    msg = "; ".join(f"{e.get('cab')}: {e.get('error')}" for e in errs)
    if not cabs:
        msg = msg or "нет кабинетов с парой ключей Performance API (Client ID + Secret)"
    if errs:
        LOG.warn("sync", "Performance: " + msg[:300])
    return {"ok": bool(r.get("ok")) and not errs, "rows": int(r.get("values") or 0),
            "calls": int(r.get("calls") or 0), "days": len(days_between(frm, to)),
            "error": (msg or str(r.get("error") or ""))[:300], "detail": cabs}


_STEPS = {"ts_daily": _step_ts_daily, "ts_hub": _step_ts_hub, "ts_sizes": _step_ts_sizes,
          "ts_full": _step_ts_full, "cards": _step_cards, "cab": _step_cab, "perf": _step_perf}


def _cab_results(conn, part: str, rows: list) -> None:
    """Раскладываем итог по кабинетам: «один кабинет Ozon встал» должно быть видно."""
    import keys as K
    by_label = {}
    for rec in conn.execute("SELECT id, marketplace, label, slug, client_id FROM cab_keys"):
        by_label[(K.norm_mp(rec["marketplace"]), (rec["label"] or rec["slug"] or "").lower())] = rec["id"]
        by_label[(K.norm_mp(rec["marketplace"]), str(rec["client_id"] or ""))] = rec["id"]
    for r in rows:
        mp = K.norm_mp(r.get("marketplace") or "")
        label = str(r.get("label") or r.get("account") or "")
        kid = by_label.get((mp, label.lower())) or by_label.get((mp, str(r.get("client_id") or ""))) or 0
        err = str(r.get("stopped") or r.get("error") or "")[:300]
        ok = 0 if err else 1
        win = "→".join(str(x) for x in (r.get("window") or []))
        conn.execute("""INSERT INTO sync_cab(key_id,mp,label,part,ok,rows,days,window,last_ok,last_try,error)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(key_id,part) DO UPDATE SET
                          mp=excluded.mp, label=excluded.label, ok=excluded.ok,
                          rows=excluded.rows, days=excluded.days, window=excluded.window,
                          last_ok=CASE WHEN excluded.ok=1 THEN excluded.last_try ELSE sync_cab.last_ok END,
                          last_try=excluded.last_try, error=excluded.error""",
                     (int(kid), mp, label, part, ok, int(r.get("values") or r.get("rows") or 0),
                      int(r.get("days") or 0), win, (_now() if ok else ""), _now(), err))
    conn.commit()


def progress() -> dict:
    with _LOCK:
        return {**_PROG, "steps": list(_PROG["steps"]), "log": list(_PROG["log"][-60:])}


def run(conn, frm: str, to: str, parts=None, mode: str = "gaps", trigger: str = "кнопка") -> dict:
    """Один прогон = выбранные части по очереди. Вызывается внутри jobs-потока."""
    ensure(conn)
    parts = [p for p in (parts or DEFAULT_PARTS) if p in BY_KEY]
    if not parts:
        return {"ok": False, "error": "не выбрана ни одна часть"}
    if not frm or not to:
        to = (date.today() - timedelta(days=1)).isoformat()
        frm = (date.fromisoformat(to) - timedelta(days=6)).isoformat()
    with _LOCK:
        if _PROG["running"]:
            return {"ok": False, "error": "прогон уже идёт", "running": True}
        _PROG.update(running=True, frm=frm, to=to, mode=mode, parts=parts, i=0, n=len(parts),
                     cur="", steps=[], log=[], error="", started=_now(), finished="",
                     trigger=trigger)
    cur = conn.execute("INSERT INTO sync_run(started,frm,to_d,mode,parts,trigger) VALUES(?,?,?,?,?,?)",
                       (_now(), frm, to, mode, ",".join(parts), trigger))
    run_id = int(cur.lastrowid)
    conn.commit()
    with _LOCK:
        _PROG["run_id"] = run_id
    _say(f"прогон #{run_id}: {frm} → {to} · режим «{mode}» · частей {len(parts)} ({trigger})")
    total_rows = total_calls = 0
    bad = []
    try:
        for i, k in enumerate(parts, 1):
            p = BY_KEY[k]
            with _LOCK:
                _PROG.update(i=i, cur=p["title"])
            t0 = time.time()
            try:
                r = _STEPS[k](conn, frm, to, mode) or {}
            except Exception as e:                                      # noqa: BLE001
                r = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
                LOG.error("sync", f"часть {k} упала", exc=e)
            secs = round(time.time() - t0, 1)
            ok = bool(r.get("ok", True)) and not r.get("error")
            rows = int(r.get("rows") or 0)
            calls = int(r.get("calls") or 0)
            days = int(r.get("days") or r.get("done") or 0)
            err = str(r.get("error") or "")[:300]
            again = r.get("retried") or []
            det = str(r.get("detail") or r.get("note") or "")
            if again:
                det = ("перезапрошены ошибочные дни: " + ", ".join(again) + ("; " + det if det else ""))
            total_rows += rows
            total_calls += calls
            if not ok:
                bad.append(k)
            conn.execute("INSERT INTO sync_step(run_id,part,title,ok,rows,days,calls,secs,error,detail)"
                         " VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (run_id, k, p["title"], 1 if ok else 0, rows, days, calls, secs, err,
                          det[:2000]))
            conn.commit()
            with _LOCK:
                _PROG["steps"].append({"part": k, "title": p["title"], "ok": ok, "rows": rows,
                                       "days": days, "calls": calls, "secs": secs, "error": err,
                                       "retried": again})
            _say(f"{p['title']}: {'ok' if ok else 'ОШИБКА ' + err[:120]} · "
                 f"{rows} строк · {days} дн/ед · {calls} запр · {secs} с")
        coverage_reset()
    finally:
        ok_all = not bad
        conn.execute("UPDATE sync_run SET finished=?, ok=?, rows=?, calls=?, note=? WHERE id=?",
                     (_now(), 1 if ok_all else 0, total_rows, total_calls,
                      ("всё ок" if ok_all else "с ошибками: " + ", ".join(bad))[:300], run_id))
        conn.commit()
        _st_set(conn, "last_run", _now())
        _st_set(conn, "last_ok", _now() if ok_all else _st_get(conn, "last_ok"))
        with _LOCK:
            _PROG.update(running=False, finished=_now(), cur="",
                         error="" if ok_all else "с ошибками: " + ", ".join(bad))
        _say(f"прогон #{run_id} завершён: {total_rows} строк, {total_calls} запросов, "
             + ("всё ок" if ok_all else "ошибки в " + ", ".join(bad)))
    return {"ok": ok_all, "run_id": run_id, "rows": total_rows, "calls": total_calls,
            "bad": bad, "window": [frm, to], "mode": mode, "parts": parts}


# ── что показывает страница ───────────────────────────────────────────────────
def history(conn, n: int = 20) -> list:
    ensure(conn)
    runs = [dict(r) for r in conn.execute(
        "SELECT * FROM sync_run ORDER BY id DESC LIMIT ?", (int(n),))]
    for r in runs:
        r["steps"] = [dict(x) for x in conn.execute(
            "SELECT part,title,ok,rows,days,calls,secs,error FROM sync_step WHERE run_id=?"
            " ORDER BY id", (r["id"],))]
    return runs


def health(conn, frm: str, to: str) -> dict:
    """Источники × кабинеты: что лежит, что встало, где нет ключа."""
    import keys as K
    import hub as HUB
    ensure(conn)
    cov = coverage(conn, frm, to)
    src = []
    for s in cov["sources"]:
        st = s.get("state") or {}
        pulled = st.get("pulled_at") or s.get("pulled_at") or ""
        age_h = None
        if pulled:
            try:
                age_h = round((datetime.now() - datetime.fromisoformat(pulled[:19]))
                              .total_seconds() / 3600.0, 1)
            except Exception:                                           # noqa: BLE001
                age_h = None
        gaps = len(s.get("missing") or [])
        if s["kind"] != "daily":
            state = "ok" if s["rows"] else "empty"
        elif st and not st.get("ok", 1):
            state = "error"
        elif gaps and s["have"]:
            state = "gaps"
        elif not s["have"]:
            state = "empty"
        else:
            state = "ok"
        src.append({"key": s["key"], "title": s["title"], "mp": s["mp"], "kind": s["kind"],
                    "rows": s["rows"], "have": s["have"], "asked": len(cov["days"]),
                    "gaps": gaps, "state": state, "pulled_at": pulled, "age_h": age_h,
                    "error": (st.get("note") or "") if st and not st.get("ok", 1) else "",
                    "note": s.get("note", "")})
    cabs = []
    for rec in K.public(conn)["keys"]:
        mp = K.norm_mp(rec["marketplace"])
        acc = str(rec.get("client_id") or "")
        f = conn.execute("SELECT COUNT(*) n, COUNT(DISTINCT day) d, MAX(day) mx FROM cab_funnel"
                         " WHERE marketplace=? AND account_id=?", (mp, acc)).fetchone()
        last = conn.execute("SELECT * FROM sync_cab WHERE key_id=? ORDER BY last_try DESC",
                            (rec["id"],)).fetchone()
        err = (last["error"] if last else "") or ""
        if not rec.get("has_key"):
            state = "nokey"
        elif last and not last["ok"]:
            state = "error"
        elif not (f["n"] or 0):
            state = "empty"
        else:
            state = "ok"
        cabs.append({"id": rec["id"], "mp": mp, "label": rec.get("label") or rec.get("slug"),
                     "client_id": acc, "has_key": bool(rec.get("has_key")),
                     "rows": f["n"] or 0, "days": f["d"] or 0, "last_day": f["mx"] or "",
                     "state": state, "error": err,
                     "last_try": (last["last_try"] if last else "") or "",
                     "last_ok": (last["last_ok"] if last else "") or "",
                     "last_check": rec.get("last_check") or "",
                     "last_status": rec.get("last_status") or ""})
    a = auto(conn)
    return {"frm": frm, "to": to, "sources": src, "cabinets": cabs, "auto": a,
            "days": cov["days"], "matrix": cov["sources"],
            "total_rows": cov["total_rows"],
            "gaps": sum(x["gaps"] for x in src),
            "errors": [x for x in src if x["state"] == "error"] +
                      [x for x in cabs if x["state"] == "error"],
            "last_run": _st_get(conn, "last_run"), "last_ok": _st_get(conn, "last_ok"),
            "progress": progress()}


def panel(conn, frm: str, to: str) -> dict:
    """Один запрос на всю страницу «Синхронизация»: части, состояние, история, таймер."""
    h = health(conn, frm, to)
    return {"frm": frm, "to": to, "parts": PARTS, "default_parts": DEFAULT_PARTS,
            "health": h, "history": history(conn, 12), "auto": h["auto"],
            "progress": h["progress"], "plan": plan(conn, frm, to, DEFAULT_PARTS, "gaps")}


# ── автодокачка по таймеру ────────────────────────────────────────────────────
AUTO_DEFAULT = {"on": True, "every_h": 6, "days_back": 3, "parts": ["ts_daily", "cards"],
                "reload_last": 2}


def auto(conn) -> dict:
    ensure(conn)
    raw = _st_get(conn, "auto")
    cfg = dict(AUTO_DEFAULT)
    if raw:
        try:
            import json
            cfg.update(json.loads(raw))
        except Exception:                                               # noqa: BLE001
            pass
    cfg["parts"] = [p for p in (cfg.get("parts") or []) if p in BY_KEY] or ["ts_daily"]
    last = _st_get(conn, "auto_last")
    cfg["last"] = last
    nxt = ""
    if cfg["on"]:
        try:
            base = datetime.fromisoformat(last[:19]) if last else datetime.now()
            nxt = (base + timedelta(hours=float(cfg["every_h"]))).isoformat(timespec="seconds")
        except Exception:                                               # noqa: BLE001
            nxt = ""
    cfg["next"] = nxt
    cfg["due"] = bool(cfg["on"] and (not last or nxt and datetime.now().isoformat() >= nxt))
    return cfg


def set_auto(conn, patch: dict) -> dict:
    import json
    ensure(conn)
    cfg = auto(conn)
    for k in ("on", "every_h", "days_back", "parts", "reload_last"):
        if k not in (patch or {}):
            continue
        v = patch[k]
        if k == "on":
            cfg[k] = bool(v)
        elif k == "parts":
            cfg[k] = [p for p in (v or []) if p in BY_KEY] or ["ts_daily"]
        else:
            try:
                cfg[k] = max(1, int(v)) if k != "every_h" else max(0.25, float(v))
            except Exception:                                           # noqa: BLE001
                pass
    _st_set(conn, "auto", json.dumps({k: cfg[k] for k in AUTO_DEFAULT}, ensure_ascii=False))
    LOG.info("sync", "автодокачка настроена", on=cfg["on"], every_h=cfg["every_h"],
             days_back=cfg["days_back"], parts=cfg["parts"])
    return auto(conn)


def tick(conn) -> dict:
    """Вызывается планировщиком раз в минуту. Пора ли качать и что именно."""
    cfg = auto(conn)
    if not cfg["on"] or not cfg["due"]:
        return {"started": False, "auto": cfg}
    if progress()["running"]:
        return {"started": False, "note": "прогон уже идёт", "auto": cfg}
    to = (date.today() - timedelta(days=1)).isoformat()
    frm = (date.fromisoformat(to) - timedelta(days=max(1, int(cfg["days_back"])) - 1)).isoformat()
    _st_set(conn, "auto_last", _now())
    return {"started": True, "frm": frm, "to": to, "parts": cfg["parts"], "auto": cfg}


def start_scheduler(minutes: float = 1.0) -> None:
    """Фоновый таймер: сам докачивает последние дни, чтобы дыры не копились."""
    import jobs as JB
    from db import connect

    def loop():
        while True:
            try:
                conn = connect()
                try:
                    t = tick(conn)
                finally:
                    conn.close()
                if t.get("started"):
                    LOG.info("sync", "автодокачка по таймеру", frm=t["frm"], to=t["to"],
                             parts=t["parts"])
                    JB.start("sync", run, t["frm"], t["to"], t["parts"], "gaps",
                             label=f"автодокачка {t['frm']}…{t['to']}", trigger="таймер")
            except Exception as e:                                      # noqa: BLE001
                LOG.warn("sync", f"планировщик не сработал: {str(e)[:140]}")
            time.sleep(max(10.0, float(minutes) * 60.0))

    threading.Thread(target=loop, daemon=True, name="mvd-sync-timer").start()


# ── журнал синхронизаций: файл, который можно прислать в чат ──────────────────
SYNC_AREAS = ("sync", "daily", "jobs", "hub", "cards", "kb", "sizes", "fbo", "ozon", "wb", "ym")


def log_text(conn, hours: int = 48, runs: int = 15) -> str:
    """Один файл: прогоны по шагам + строки журнала всех загрузочных областей."""
    ensure(conn)
    out = [f"# MVD · журнал синхронизаций · собран {datetime.now().isoformat(timespec='seconds')}",
           f"# окно журнала: последние {hours} ч · прогонов в отчёте: {runs}", ""]
    a = auto(conn)
    out += [f"автодокачка: {'вкл' if a['on'] else 'выкл'} · каждые {a['every_h']} ч · "
            f"последние {a['days_back']} дн · части: {', '.join(a['parts'])}",
            f"последний прогон: {_st_get(conn, 'last_run') or '—'} · "
            f"последний успешный: {_st_get(conn, 'last_ok') or '—'}", ""]
    out.append("## ПРОГОНЫ")
    for r in history(conn, runs):
        out.append(f"\n#{r['id']} · {r['started']} → {r['finished'] or 'идёт'} · "
                   f"{r['frm']}…{r['to_d']} · режим {r['mode']} · {r['trigger']} · "
                   f"{'OK' if r['ok'] else 'С ОШИБКАМИ'} · {r['rows']} строк · {r['calls']} запросов")
        for s in r["steps"]:
            out.append(f"   {'ok ' if s['ok'] else 'ERR'} {s['part']:<10} {s['title']:<38} "
                       f"{s['rows']:>8} строк · {s['days']:>4} дн/ед · {s['calls']:>5} запр · "
                       f"{s['secs']:>7} с" + (f" · {s['error']}" if s["error"] else ""))
    out.append("\n## СТРОКИ ЖУРНАЛА (загрузочные области)")
    try:
        import mvdlog as L
        rows = L.tail(n=6000)["events"]
        cut = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        for r in rows:
            ts = str(r.get("t") or "")
            area = str(r.get("area") or "")
            if area not in SYNC_AREAS or (ts and ts[:19] < cut):
                continue
            ctx = r.get("ctx") or {}
            ctx_s = " ".join(f"{k}={str(v)[:200]}" for k, v in ctx.items()) if ctx else ""
            out.append(f"{ts} | {str(r.get('lvl') or ''):<5} | {area:<10} | "
                       f"{r.get('msg') or ''}" + (f" | {ctx_s}" if ctx_s else ""))
    except Exception as e:                                              # noqa: BLE001
        out.append(f"(журнал прочитать не удалось: {type(e).__name__}: {str(e)[:120]})")
    return "\n".join(out) + "\n"
