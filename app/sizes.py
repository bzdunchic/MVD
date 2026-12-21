# -*- coding: utf-8 -*-
"""MVD · размеры со штрихкодами.

Откуда: POST /reporting/main/products/sizes (TrueStats). Это ЕДИНСТВЕННОЕ место, где у TS есть
разрез «модель + цвет + РАЗМЕР» и настоящий штрихкод размерной строки. `main/products` даёт
артикул одной карточкой (sizesCount=8, но размеров не видно) — оттого и баг «виден 1 размер».

Что решает:
  · дрилл и юнит-экономика получают реальные размеры;
  · штрихкод строки — ключ для Excel-выгрузки и для сверки с кабинетом площадки;
  · метрики за выбранный период (dateFrom/dateTo) — цифры пересчитываются от календаря.

Храним в ts_sizes одной строкой на (артикул размера, окно). Окно обязательно в ключе:
«заказы за 7 дней» и «заказы за 30 дней» — разные факты, смешивать нельзя.
"""
from __future__ import annotations

import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mvdlog as LOG                       # noqa: E402
from db import connect, to_num             # noqa: E402

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

BATCH = 40                                  # nmIds в одном запросе: ответ ~80 ключей на размер
METRICS = ("ordersCount", "salesCount", "realisation", "sales", "profit", "cost",
           "costOfSales", "commission", "logistics", "storage", "advertisingExpense",
           "returns", "returnsCount", "refunds", "totalPaid", "totalSales",
           "stockBalance", "stockBalanceInWh", "fbsStockBalance", "stockBalanceOverall",
           "stockBalanceInWayToClient", "stockBalanceInWayFromClient", "userWarehouseStockBalance",
           "toTransfer", "averagePriceBeforeSPP", "averagePriceAfterSPP", "averageRedemption")

_state = {"running": False, "done": 0, "total": 0, "rows": 0, "error": None, "log": []}
_guard = threading.Lock()


def status() -> dict:
    with _guard:
        return {**_state, "log": list(_state["log"][-30:])}


def _say(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    with _guard:
        _state["log"].append(line)
    LOG.info("sizes", msg)


def articles(conn, mp: str = "", account_id: str = "", limit: int = 0) -> list:
    """Артикулы (nmId) из таблицы товаров — это и есть id карточки для ручки sizes."""
    where, args = ["article IS NOT NULL"], []
    mps = [x for x in str(mp or "").split(",") if x.strip()]
    if mps:
        where.append("marketplace IN (" + ",".join("?" * len(mps)) + ")")
        args += mps
    if account_id:
        where.append("account_id = ?")
        args.append(str(account_id))
    sql = (f"SELECT article, MAX(account_id) AS account_id, marketplace FROM ts_products "
           f"WHERE {' AND '.join(where)} GROUP BY article ORDER BY MAX(COALESCE(realisation,0)) DESC")
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [str(r["article"]) for r in conn.execute(sql, args)]


def chunked(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fetch(client, nm_ids, frm: str, to: str):
    """Один запрос к TS → генератор строк (уже сплющенных по размерам)."""
    body = {"dateFrom": frm, "dateTo": to, "nmIds": [str(x) for x in nm_ids]}
    data = client.post("/reporting/main/products/sizes", body, tag="sizes")
    for it in (data or {}).get("items") or []:
        nm, acc = str(it.get("nmId") or ""), str(it.get("accountId") or "")
        for s in it.get("sizes") or []:
            yield {"nm_id": nm, "ts_account": acc,
                   "article": str(s.get("article") or ""), "size": str(s.get("size") or "").strip(),
                   "barcode": str(s.get("barcode") or ""),
                   "barcodes": ",".join(str(b) for b in (s.get("barcodes") or []) if b),
                   **{m: to_num(s.get(m)) for m in METRICS}}


def store(conn, rows, frm: str, to: str) -> int:
    now = datetime.now().isoformat(timespec="seconds")
    sql = """INSERT INTO ts_sizes (nm_id, ts_account, article, size, barcode, barcodes, mp, cab,
                                   frm, to_d, pulled_at, %s)
             VALUES (%s) ON CONFLICT(article, size, frm, to_d) DO UPDATE SET
               nm_id=excluded.nm_id, ts_account=excluded.ts_account, barcode=excluded.barcode,
               barcodes=excluded.barcodes, mp=excluded.mp, cab=excluded.cab,
               pulled_at=excluded.pulled_at, %s""" % (
        ", ".join(METRICS), ", ".join(["?"] * (11 + len(METRICS))),
        ", ".join(f"{m}=excluded.{m}" for m in METRICS))
    acc_map, cab_map = _cab_maps(conn)
    n = 0
    for r in rows:
        acc = acc_map.get(r["ts_account"], {})
        vals = [r["nm_id"], r["ts_account"], r["article"], r["size"], r["barcode"], r["barcodes"],
                acc.get("marketplace") or "", acc.get("cab") or "", frm, to, now]
        vals += [r.get(m) for m in METRICS]
        conn.execute(sql, vals)
        n += 1
    conn.commit()
    return n


def pull_warehouses(conn, frm: str = "", to: str = "", client=None) -> dict:
    """Свои склады из TrueStats (POST /warehouse/my/warehouses — только чтение).

    Нужны, чтобы «Отгрузка ФБО» показывала, откуда именно везём (склад ФБС, транзитный),
    а не только склады маркетплейса из кабинета. Отказ не считается ошибкой выгрузки.
    """
    from datetime import date as _d
    to = to or (date.today() - timedelta(days=1)).isoformat()
    frm = frm or (_d.fromisoformat(to) - timedelta(days=13)).isoformat()
    try:
        if client is None:
            from ts_client import TrueStatsClient
            import settings as ST
            client = TrueStatsClient(min_interval=1.0, save_raw=False,
                                     budget=int(ST.load().get("budget_daily", 10000)))
        data = client.post("/warehouse/my/warehouses", {"dateFrom": frm, "dateTo": to},
                           tag="warehouses")
    except Exception as e:                                # noqa: BLE001
        return {"ok": False, "error": str(e)[:160]}
    items = (data or {}).get("items") or []
    if not items:
        return {"ok": False, "error": "TrueStats вернул пустой список складов"}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    n = 0
    for w in items:
        if not isinstance(w, dict):
            continue
        wid = str(w.get("warehouseId") or "")
        name = str(w.get("label") or "")
        if not wid and not name:
            continue
        shops = [s for s in (w.get("autoWriteoffShops") or []) if isinstance(s, dict)]
        conn.execute("""INSERT INTO ts_warehouses(wh_id, name, grp, mp, qty, in_transit, articles,
                            pulled_at) VALUES(?,?,?,?,?,?,?,?)
                        ON CONFLICT(wh_id) DO UPDATE SET name=excluded.name, grp=excluded.grp,
                            mp=excluded.mp, qty=excluded.qty, articles=excluded.articles,
                            pulled_at=excluded.pulled_at""",
                     ("own:" + wid, name, "свой склад (TrueStats)", "own", to_num(w.get("quantity")),
                      None, len(shops), now))
        n += 1
    conn.commit()
    return {"ok": True, "rows": n, "date": (data or {}).get("date")}


def _cab_maps(conn):
    """TS-account → площадка и название кабинета (для фильтров и для Excel)."""
    acc, cab = {}, {}
    try:
        for r in conn.execute("SELECT account_id, marketplace, label FROM cab_registry"):
            acc[str(r["account_id"])] = {"marketplace": r["marketplace"], "cab": r["label"]}
    except Exception:
        pass
    try:
        for r in conn.execute("SELECT account_id, marketplace, cab FROM ts_accounts"):
            acc.setdefault(str(r["account_id"]), {"marketplace": r["marketplace"], "cab": r["cab"] or ""})
            cab[str(r["account_id"])] = r["cab"] or ""
    except Exception:
        pass
    return acc, cab


def pull(conn, frm: str = "", to: str = "", mp: str = "", account_id: str = "",
         articles_list=None, limit: int = 0, client=None) -> dict:
    """Тянем размеры и кладём в ts_sizes. Блокируем повторный запуск: кнопка в UI нажимается дважды."""
    with _guard:
        if _state["running"]:
            return {"ok": False, "error": "выгрузка размеров уже идёт", "status": status()}
        _state.update(running=True, done=0, total=0, rows=0, error=None, log=[])
    try:
        to = to or (date.today() - timedelta(days=1)).isoformat()
        frm = frm or (date.fromisoformat(to) - timedelta(days=6)).isoformat()
        arts = [str(a) for a in (articles_list or []) if a] or articles(conn, mp, account_id, limit)
        if not arts:
            _fail("в БД нет артикулов для этого разреза — сначала синхронизируйте таблицу товаров")
            return {"ok": False, "error": "нет артикулов", "status": status()}
        if client is None:
            from ts_client import TrueStatsClient
            import settings as ST
            client = TrueStatsClient(min_interval=1.0, save_raw=True,
                                     budget=int(ST.load().get("budget_daily", 10000)))
        groups = list(chunked(arts, BATCH))
        with _guard:
            _state["total"] = len(groups)
        _say(f"размеры: {len(arts)} артикулов, {len(groups)} запросов, окно {frm}…{to}")
        total = 0
        for g in groups:
            try:
                rows = list(fetch(client, g, frm, to))
                total += store(conn, rows, frm, to)
                _say(f"запрос {len(g)} артикулов → {len(rows)} размерных строк")
            except Exception as e:
                LOG.error("sizes", f"запрос размеров не прошёл ({len(g)} артикулов)", exc=e)
                with _guard:
                    _state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
                if "Невалидный параметр" in str(e) or "obligator" in str(e).lower():
                    break
            with _guard:
                _state["done"] += 1
                _state["rows"] = total
        with _guard:
            _state["running"] = False
        _say(f"итого в ts_sizes: {total} строк за окно {frm}…{to}")
        return {"ok": not _state["error"], "rows": total, "articles": len(arts),
                "window": [frm, to], "calls": client.calls, "status": status()}
    except Exception as e:
        LOG.error("sizes", "выгрузка размеров упала", exc=e)
        _fail(f"{type(e).__name__}: {str(e)[:200]}", exc=e)
        return {"ok": False, "error": str(e)[:300], "status": status()}


def _fail(msg, exc=None):
    if exc:
        LOG.error("sizes", msg, exc=exc)
    else:
        LOG.error("sizes", msg)
    with _guard:
        _state.update(running=False, error=msg[:300])


def have_window(conn, frm: str, to: str) -> int:
    try:
        return conn.execute("SELECT COUNT(*) FROM ts_sizes WHERE frm=? AND to_d=?",
                            (frm, to)).fetchone()[0]
    except Exception:
        return 0


def for_articles(conn, frm: str = "", to: str = "", articles_list=None, mp: str = "",
                 newest_first: bool = True) -> dict:
    """Размерные строки по артикулам: {nm_id: [rows...]} размеры уже по возрастанию.

    Берём самое свежее окно не позднее запрошенного: если пользователь открыл период, который
    ещё не докачан, витрина не показывает мусор — она честно сообщает об этом наверх.
    """
    where, args = ["1=1"], []
    if articles_list:
        where.append("nm_id IN (" + ",".join("?" * len(articles_list)) + ")")
        args += [str(a) for a in articles_list]
    if mp:
        mps = [x for x in str(mp).split(",") if x.strip()]
        where.append("mp IN (" + ",".join("?" * len(mps)) + ")")
        args += mps
    if frm and to:
        w = conn.execute("SELECT frm, to_d FROM ts_sizes WHERE frm<=? AND to_d>=? "
                         "GROUP BY frm, to_d ORDER BY to_d DESC, MAX(pulled_at) DESC LIMIT 1",
                         (to, frm)).fetchone()
        if not w:
            return {}
        where += ["frm = ?", "to_d = ?"]
        args += [w["frm"], w["to_d"]]
    else:
        w = conn.execute("SELECT frm, to_d FROM ts_sizes GROUP BY frm, to_d "
                         "ORDER BY to_d DESC, MAX(pulled_at) DESC LIMIT 1").fetchone()
        if not w:
            return {}
        where += ["frm = ?", "to_d = ?"]
        args += [w["frm"], w["to_d"]]
    out = {}
    for r in conn.execute(f"SELECT * FROM ts_sizes WHERE {' AND '.join(where)}", args):
        out.setdefault(str(r["nm_id"]), []).append(dict(r))
    from views import size_key                 # общий порядок: безразмерный → числа → буквы
    for lst in out.values():
        lst.sort(key=lambda x: size_key(x.get("size") or ""))
    return out


def pick_window(conn, mp: str, frm: str, to: str) -> dict:
    """Какое окно ts_sizes взять под запрошенный период.

    Порядок: точное совпадение → окно, целиком накрывающее период → самое длинное пересечение.
    О качестве всегда сообщаем: иначе «поменял даты, а цифры те же» выглядит как обман.
    """
    from datetime import date as _d
    try:
        rows = conn.execute("SELECT frm, to_d, COUNT(*) n FROM ts_sizes WHERE mp=? GROUP BY frm, to_d",
                            (mp,)).fetchall()
    except Exception:                              # файл БД создан до таблицы размеров
        return {"frm": None, "to": None, "exact": False, "cover_days": 0, "asked": [frm, to]}
    if not rows:
        return {"frm": None, "to": None, "exact": False, "cover_days": 0, "asked": [frm, to]}
    a, b = _d.fromisoformat(frm), _d.fromisoformat(to)

    def qual(r):
        f2, t2 = _d.fromisoformat(r["frm"]), _d.fromisoformat(r["to_d"])
        inter = max(0, (min(b, t2) - max(a, f2)).days + 1)
        span = (t2 - f2).days + 1
        return (1 if (r["frm"] == frm and r["to_d"] == to) else 0,
                1 if (f2 <= a and t2 >= b) else 0, inter,
                -abs(span - ((b - a).days + 1)), inter / span)

    best = max(rows, key=qual)
    q = qual(best)
    if not q[2]:                                   # ни одного дня пересечения — считаем, что окна нет
        return {"frm": None, "to": None, "exact": False, "cover_days": 0, "asked": [frm, to],
                "far": True, "nearest": [best["frm"], best["to_d"]]}
    return {"frm": best["frm"], "to": best["to_d"], "rows": best["n"], "exact": bool(q[0]),
            "covers": bool(q[1]), "cover_days": q[2], "asked": [frm, to]}


def has_table(conn) -> bool:
    return bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='ts_sizes'").fetchone())


def window_used(conn) -> list:
    try:
        return [{"frm": r["frm"], "to": r["to_d"], "rows": r["n"], "arts": r["a"],
                 "pulled_at": r["p"]} for r in conn.execute(
                "SELECT frm, to_d, COUNT(*) n, COUNT(DISTINCT nm_id) a, MAX(pulled_at) p "
                "FROM ts_sizes GROUP BY frm, to_d ORDER BY to_d DESC LIMIT 12")]
    except Exception:
        return []
