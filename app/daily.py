# -*- coding: utf-8 -*-
"""Подневная база MVD: качаем каждый день, храним у себя, считаем период локально.

Почему так, а не «снимок за окно»:
  * снимок main/products живёт один и тот же, каким бы ни был календарь — отсюда баг
    «меняю даты, цифры те же»;
  * размерные окна (products/sizes) покрывают только те недели, что успели скачать;
  * пользователю нужна своя база: подкачка вчерашнего дня, догрузка пропущенных дней,
    сумма/разбивка по дням и закрывающий месячный отчёт для сверки.

Источник: POST /reporting/main/products с dateFrom == dateTo == день (проверено живьём
07.12: limit=1000 работает, 2941 артикул за день = 3 запроса). Сырые ответы складываются
в data/raw/daily/<день>.json.gz — база пересобирается из файлов без повторных запросов.

Правило агрегации (важно, иначе цифры врут):
  поток (продажи, реализация, к выводу, прибыль, заказы, выкупы, расходы) — СУММА за дни;
  остаток/цена/себестоимость/капитализация — СНИМОК последнего дня периода (их нельзя складывать);
  проценты (% выкупа, ДРР, рентабельность, % вывода) — считаем от сумм, а не средним по дням.
"""
from __future__ import annotations

import gzip
import json
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
RAW = ROOT / "data" / "raw" / "daily"

import mvdlog as LOG                       # noqa: E402
from db import to_num, acc_ids            # noqa: E402

# ── что складываем за дни (поток) ──
FLOW = {
    "sales": "sales",                      # ₽ продажи по цене ПОСЛЕ СПП — главная величина
    "realisation": "realisation",          # ₽ реализация (до СПП) — второстепенная
    "toTransfer": "to_transfer",           # ₽ к выводу (к перечислению продавцу)
    "profit": "profit", "profitFin": "profit_fin",
    "ordersCount": "orders_count", "salesCount": "sales_count", "returnsCount": "returns_count",
    "totalSales": "total_sales",
    "costOfSales": "cost_of_sales", "commission": "commission", "logistics": "logistics",
    "storage": "storage", "advertisingExpenseSum": "advertising", "returns": "returns",
    "refunds": "refunds", "tax": "tax", "acquiring": "acquiring", "otherExpense": "other_expense",
    "storageShare": None, "selfBuyoutAmount": "self_buyout",
    "compensation": "compensation",        # компенсация СПП (Ozon/ЯМ):realisation = sales + она
}
# ── что берём снимком последнего дня (запас) ──
SNAP = {
    "stockBalanceInWh": "stock_wh", "stockBalanceInWayToClient": "way_to",
    "stockBalanceInWayFromClient": "way_from", "stockBalance": "stock_balance",
    "fbsStockBalance": "fbs_stock", "userWarehouseStockBalance": "own_wh",
    "averagePriceBeforeSPP": "price_before", "averagePriceAfterSPP": "price_after",
    "orderPrice": "order_price", "cost": "cost",
    "capitalizationByCost": "cap_cost", "capitalizationByPrice": "cap_price",
    "fbsCapitalizationByCost": "fbs_cap_cost",
}
TEXT = {"vendorCode": "vendor_code", "name": "name", "brand": "brand",
        "category": "category", "groupName": "group_name"}

_guard = threading.Lock()
_state = {"running": False, "done": 0, "total": 0, "day": None, "rows": 0, "calls": 0,
          "error": None, "log": [], "started": None, "finished": None}


def status() -> dict:
    with _guard:
        return dict(_state)


def _say(msg: str):
    with _guard:
        _state["log"] = (_state["log"] + [msg])[-40:]
        _state["day"] = msg.split(" ")[0] if msg[:4].isdigit() else _state["day"]
    LOG.info("daily", msg)


def days_between(frm: str, to: str) -> list:
    a, b = date.fromisoformat(frm), date.fromisoformat(to)
    return [(a + timedelta(days=i)).isoformat() for i in range(max(0, (b - a).days + 1))]


def have_days(conn) -> dict:
    """{день: строк} — что уже лежит в подневной базе."""
    try:
        return {r["day"]: r["n"] for r in conn.execute(
            "SELECT day, COUNT(*) n FROM ts_products_daily GROUP BY day")}
    except Exception:                                   # таблица ещё не создана
        return {}


def coverage(conn, frm: str, to: str) -> dict:
    """Сколько дней запрошенного окна реально лежит у нас (и чего не хватает)."""
    have = have_days(conn)
    want = days_between(frm, to)
    got = [d for d in want if have.get(d)]
    miss = [d for d in want if not have.get(d)]
    return {"asked": [frm, to], "days_asked": len(want), "days_have": len(got),
            "have": got, "missing": miss, "rows": sum(have.get(d, 0) for d in got),
            "full": not miss, "last_day": max(have) if have else None,
            "first_day": min(have) if have else None,
            "how": ("сумма подневных строк TS main/products за выбранные дни; "
                    "остатки и цены — снимок последнего дня окна")}


def _market(at):
    from ingest import MARKET
    if isinstance(at, (list, tuple)):
        at = at[0] if at else None
    if isinstance(at, str) and at.isdigit():
        at = int(at)
    return MARKET.get(at)


def _save_raw(day: str, data) -> str:
    """Сырой ответ дня — в папку пользователя (gzip: ~400 КБ вместо 4 МБ)."""
    RAW.mkdir(parents=True, exist_ok=True)
    p = RAW / f"{day}.json.gz"
    with gzip.open(p, "wt", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return str(p)


def read_raw(day: str):
    p = RAW / f"{day}.json.gz"
    if not p.exists():
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def store_day(conn, day: str, rows: list, total=None, calls: int = 0) -> int:
    """Строки одного дня → ts_products_daily (перезапись дня целиком)."""
    from ingest import MARKET                                              # noqa: F401
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute("DELETE FROM ts_products_daily WHERE day=?", (day,))
    n = 0
    for r in rows:
        if not isinstance(r, dict) or r.get("article") is None:
            continue
        art = str(r["article"])
        acc = str(r.get("accountId") or r.get("accountName") or "")
        vals = {"day": day, "article": art, "account_id": acc, "mp": _market(r.get("accountType")),
                "sizes_count": r.get("sizesCount"), "pulled_at": now,
                "abc_profit": r.get("profitAbc"), "abc_realisation": r.get("realisationAbc"),
                "is_linkable": 1 if r.get("isLinkable") else 0}
        for slug, col in FLOW.items():
            if col:
                vals[col] = to_num(r.get(slug))
        for slug, col in SNAP.items():
            vals[col] = to_num(r.get(slug))
        for slug, col in TEXT.items():
            vals[col] = r.get(slug)
        # «К выводу»: TS отдаёт toTransfer только по WB (проверено: toTransfer == sales − commission
        # на 325/325 строк). По Ozon/ЯМ то же правило считаем сами, добавляя компенсацию СПП
        # (проверено: realisation == sales + compensation на 342/342 строк) — и помечаем источник.
        if vals.get("to_transfer") is not None:
            vals["tt_src"] = "TS"
        else:
            s_, c_, k_ = vals.get("sales"), vals.get("compensation"), vals.get("commission")
            if s_ is not None or c_ is not None:
                vals["to_transfer"] = round((s_ or 0) + (c_ or 0) - (k_ or 0), 2)
                vals["tt_src"] = "расчёт"
            else:
                vals["tt_src"] = None
        cols = list(vals)
        conn.execute(f"INSERT OR REPLACE INTO ts_products_daily({','.join(cols)}) "
                     f"VALUES({','.join('?' * len(cols))})", [vals[c] for c in cols])
        n += 1
    conn.execute("INSERT OR REPLACE INTO ts_daily_state(day, rows, total, calls, pulled_at, ok, note) "
                 "VALUES(?,?,?,?,?,?,?)", (day, n, total, calls, now, 1, ""))
    conn.commit()
    return n


def rebuild_from_raw(conn, frm: str = "", to: str = "") -> dict:
    """Пересобрать подневную базу из сохранённых файлов data/raw/daily/*.json.gz.

    Нужна, когда меняется правило расчёта (например, добавили «к выводу»): данные уже
    лежат у пользователя, качать их заново не надо.
    """
    days, rows = 0, 0
    for p in sorted(RAW.glob("*.json.gz")):
        day = p.name.split(".")[0]
        if frm and day < frm:
            continue
        if to and day > to:
            continue
        data = read_raw(day)
        if not data:
            continue
        rows += store_day(conn, day, data.get("byProduct") or [],
                          (data.get("pagination") or {}).get("total"), 0)
        days += 1
    LOG.info("daily", f"пересборка из файлов: {days} дней, {rows} строк")
    return {"ok": True, "days": days, "rows": rows}


def pull_day(conn, day: str, client=None, limit: int = 1000, max_pages: int = 12,
             save_raw: bool = True) -> dict:
    """Один день из TS: main/products за dateFrom == dateTo. 3 запроса на ~3000 артикулов."""
    if client is None:
        from ts_client import TrueStatsClient
        import settings as ST
        st = ST.load()
        client = TrueStatsClient(min_interval=float(st.get("min_interval", 1.05)),
                                 save_raw=False, budget=int(st.get("budget_daily", 10000)))
    body = {"dateFrom": day, "dateTo": day, "groupBy": "nm_id", "limit": int(limit),
            "orderBy": {"field": "realisation", "direction": "desc"}}
    rows, page, calls, total = [], 1, 0, None
    seen = set()
    stats = {}
    while page <= max_pages:
        resp = client.post("/reporting/main/products", {**body, "page": page}, tag=f"day_{day}")
        calls += 1
        arr = (resp or {}).get("byProduct") or []
        total = ((resp or {}).get("pagination") or {}).get("total")
        stats = (resp or {}).get("stats") or stats
        for it in arr:
            key = f"{it.get('article')}|{it.get('accountId')}"
            if key not in seen:
                seen.add(key)
                rows.append(it)
        if len(arr) < limit or (total is not None and len(rows) >= total):
            break
        page += 1
    if save_raw and rows:
        _save_raw(day, {"day": day, "byProduct": rows, "stats": stats,
                        "pagination": {"total": total, "limit": limit}})
    n = store_day(conn, day, rows, total, calls)
    return {"day": day, "rows": n, "total": total, "calls": calls, "stats": stats}


def pull_range(conn, frm: str = "", to: str = "", force: bool = False, reload_days: int = 2,
               limit: int = 1000, client=None) -> dict:
    """Докачка окна: только недостающие дни + последние reload_days (начисления доливаются с лагом).

    Вызывается и кнопкой, и автоматически при выборе периода — пользователю не надо
    жать «собрать недели», «размеры из TS» и «загрузить период» по очереди.
    """
    with _guard:
        if _state["running"]:
            return {"ok": False, "error": "подневная докачка уже идёт", "status": status()}
        _state.update(running=True, done=0, total=0, rows=0, calls=0, error=None, log=[],
                      started=datetime.now().isoformat(timespec="seconds"), finished=None)
    try:
        to = to or (date.today() - timedelta(days=1)).isoformat()
        frm = frm or (date.fromisoformat(to) - timedelta(days=29)).isoformat()
        have = have_days(conn)
        want = days_between(frm, to)
        fresh = set(days_between((date.fromisoformat(to) - timedelta(days=max(0, reload_days - 1))).isoformat(), to))
        todo = [d for d in want if force or d not in have or d in fresh]
        with _guard:
            _state["total"] = len(todo)
        if not todo:
            _say(f"{frm}…{to}: все {len(want)} дней уже в базе")
            return {"ok": True, "days": 0, "rows": 0, "calls": 0, "window": [frm, to],
                    "coverage": coverage(conn, frm, to), "note": "всё уже загружено"}
        if client is None:
            from ts_client import TrueStatsClient
            import settings as ST
            st = ST.load()
            client = TrueStatsClient(min_interval=float(st.get("min_interval", 1.05)),
                                     save_raw=False, budget=int(st.get("budget_daily", 10000)))
        rows = calls = 0
        errors = []
        for i, d in enumerate(todo, 1):
            try:
                r = pull_day(conn, d, client=client, limit=limit)
                rows += r["rows"]
                calls += r["calls"]
                _say(f"{d}: {r['rows']} артикулов ({r['calls']} запр.)")
            except Exception as e:                                       # noqa: BLE001
                errors.append(f"{d}: {type(e).__name__} {str(e)[:120]}")
                conn.execute("INSERT OR REPLACE INTO ts_daily_state(day, rows, total, calls, "
                             "pulled_at, ok, note) VALUES(?,?,?,?,?,?,?)",
                             (d, 0, None, 0, datetime.now().isoformat(timespec="seconds"), 0,
                              str(e)[:200]))
                conn.commit()
                LOG.error("daily", f"день {d} не скачался", exc=e)
            with _guard:
                _state.update(done=i, rows=rows, calls=calls)
        cov = coverage(conn, frm, to)
        out = {"ok": not errors, "days": len(todo), "rows": rows, "calls": calls,
               "window": [frm, to], "coverage": cov, "errors": errors}
        _say(f"итого: {len(todo)} дней, {rows} строк, {calls} запросов; в окне {cov['days_have']}/{cov['days_asked']}")
        return out
    except Exception as e:                                               # noqa: BLE001
        with _guard:
            _state["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        LOG.error("daily", "докачка окна упала", exc=e)
        return {"ok": False, "error": str(e)[:200]}
    finally:
        with _guard:
            _state.update(running=False, finished=datetime.now().isoformat(timespec="seconds"))


# ══ ЛОКАЛЬНАЯ АГРЕГАЦИЯ ═══════════════════════════════════════════════════════
_FLOW_COLS = [c for c in FLOW.values() if c]
_SNAP_COLS = [c for c in SNAP.values() if c]


def articles(conn, flt: dict):
    """Строки артикулов за период из подневной базы — в форме, которую ждут витрины.

    Возвращает (rows, meta) или ([], None), если за окно нет ни одного дня.
    Поток суммируем, запас берём с последнего дня артикула внутри окна.
    """
    frm, to = flt.get("frm"), flt.get("to")
    if not frm or not to:
        return [], None
    cov = coverage(conn, frm, to)
    if not cov["days_have"]:
        return [], None
    where, args = ["day BETWEEN ? AND ?"], [frm, to]
    mps = [x for x in str(flt.get("marketplace") or "").split(",") if x.strip()]
    if mps:
        where.append("mp IN (" + ",".join("?" * len(mps)) + ")")
        args += mps
    ids = acc_ids(flt)
    if ids:
        where.append("account_id IN (" + ",".join("?" * len(ids)) + ")")
        args += ids
    if flt.get("brand"):
        where.append("COALESCE(NULLIF(TRIM(brand),''), '—') = ?")
        args.append(flt["brand"])
    w = " AND ".join(where)
    sums = ",\n               ".join(f"SUM({c}) AS {c}" for c in _FLOW_COLS)
    sql = f"""
        WITH agg AS (
            SELECT article, account_id, MAX(mp) AS mp, COUNT(DISTINCT day) AS days,
                   {sums}
            FROM ts_products_daily WHERE {w} GROUP BY article, account_id
        ), lastv AS (
            SELECT article, account_id, day, {', '.join(_SNAP_COLS)},
                   {', '.join(TEXT.values())}, sizes_count, abc_profit, abc_realisation, is_linkable,
                   ROW_NUMBER() OVER (PARTITION BY article, account_id ORDER BY day DESC) AS rn
            FROM ts_products_daily WHERE {w}
        )
        SELECT a.*, l.day AS last_day, l.sizes_count, l.abc_profit, l.abc_realisation, l.is_linkable,
               {', '.join('l.' + c for c in _SNAP_COLS)}, {', '.join('l.' + c for c in TEXT.values())}
        FROM agg a JOIN lastv l ON l.article=a.article AND l.account_id=a.account_id AND l.rn=1
    """
    rows = [dict(r) for r in conn.execute(sql, args + args).fetchall()]
    out = []
    for d in rows:
        ex = {"stockBalance": d.get("stock_balance"), "stockBalanceInWh": d.get("stock_wh"),
              "stockBalanceInWayToClient": d.get("way_to"),
              "stockBalanceInWayFromClient": d.get("way_from"),
              "fbsStockBalance": d.get("fbs_stock"), "userWarehouseStockBalance": d.get("own_wh"),
              "averagePriceBeforeSPP": d.get("price_before"), "averagePriceAfterSPP": d.get("price_after"),
              "orderPrice": d.get("order_price"), "cost": d.get("cost"),
              "capitalizationByCost": d.get("cap_cost"), "capitalizationByPrice": d.get("cap_price"),
              "fbsCapitalizationByCost": d.get("fbs_cap_cost"),
              "profitAbc": d.get("abc_profit"), "realisationAbc": d.get("abc_realisation"),
              "isLinkable": bool(d.get("is_linkable")),
              "averageNumberOfOrdersPerDay": (to_num(d.get("orders_count")) or 0) / max(1, d["days"]),
              "averageNumberOfSalesPerDay": (to_num(d.get("sales_count")) or 0) / max(1, d["days"])}
        o, s = to_num(d.get("orders_count")) or 0, to_num(d.get("sales_count")) or 0
        ex["averageRedemption"] = round(s / o * 100, 2) if o else None
        adv, real = to_num(d.get("advertising")) or 0, to_num(d.get("realisation")) or 0
        out.append({
            "article": d["article"], "account_id": d["account_id"], "marketplace": d["mp"],
            "name": d.get("name"), "vendor_code": d.get("vendor_code"), "brand": d.get("brand"),
            "category": d.get("category"), "group_name": d.get("group_name"),
            "sizes_count": d.get("sizes_count"),
            "realisation": to_num(d.get("realisation")), "sales": to_num(d.get("sales")),
            "profit": to_num(d.get("profit")), "orders_count": o, "sales_count": s,
            "cost_of_sales": to_num(d.get("cost_of_sales")), "commission": to_num(d.get("commission")),
            "logistics": to_num(d.get("logistics")), "storage": to_num(d.get("storage")),
            "advertising": adv, "returns": to_num(d.get("returns")),
            "stock_balance": to_num(d.get("stock_balance")),
            "drr": round(adv / real * 100, 2) if real else None,
            "cost": to_num(d.get("cost")),
            "extra": json.dumps(ex, ensure_ascii=False),
            # новые величины, которых не было в снимке
            "to_transfer": to_num(d.get("to_transfer")), "profit_fin": to_num(d.get("profit_fin")),
            "returns_count": to_num(d.get("returns_count")), "tax": to_num(d.get("tax")),
            "acquiring": to_num(d.get("acquiring")), "refunds": to_num(d.get("refunds")),
            "days": d["days"], "last_day": d.get("last_day"), "src": "daily",
            "payout_pct": (round((to_num(d.get("to_transfer")) or 0) / to_num(d.get("sales")) * 100, 2)
                           if to_num(d.get("sales")) else None),
            "profitability": (round((to_num(d.get("profit")) or 0) / to_num(d.get("to_transfer")) * 100, 2)
                              if to_num(d.get("to_transfer")) else None),
        })
    meta = dict(cov)
    meta["source"] = "daily"
    meta["matched"] = len(out)
    meta["recalc"] = True
    meta["exact"] = cov["full"]
    return _apply_edits(conn, out, frm, to, "articles"), meta


def _apply_edits(conn, rows, frm, to, kind="articles"):
    """Правки пользователя из хаба данных поверх исходных значений TS."""
    try:
        import hub as H
        return H.apply_to_articles(conn, rows, frm, to) if kind == "articles" \
            else H.apply_to_days(conn, rows, frm, to)
    except Exception:                                              # noqa: BLE001
        return rows


def day_series(conn, flt: dict) -> list:
    """Разбивка по дням для графиков и таблицы «по дням» — из той же подневной базы."""
    frm, to = flt.get("frm"), flt.get("to")
    if not frm or not to:
        return []
    where, args = ["day BETWEEN ? AND ?"], [frm, to]
    mps = [x for x in str(flt.get("marketplace") or "").split(",") if x.strip()]
    if mps:
        where.append("mp IN (" + ",".join("?" * len(mps)) + ")")
        args += mps
    ids = acc_ids(flt)
    if ids:
        where.append("account_id IN (" + ",".join("?" * len(ids)) + ")")
        args += ids
    sql = (f"SELECT day, SUM(sales) sales, SUM(realisation) realisation, SUM(to_transfer) to_transfer, "
           f"SUM(profit) profit, SUM(orders_count) orders_count, SUM(sales_count) sales_count, "
           f"SUM(advertising) advertising, SUM(commission) commission, SUM(logistics) logistics, "
           f"SUM(storage) storage, SUM(returns) returns, SUM(cost_of_sales) cost_of_sales, "
           f"COUNT(*) rows_n FROM ts_products_daily WHERE {' AND '.join(where)} "
           f"GROUP BY day ORDER BY day")
    out = []
    for r in conn.execute(sql, args).fetchall():
        d = dict(r)
        sales, tt, pr = to_num(d["sales"]) or 0, to_num(d["to_transfer"]) or 0, to_num(d["profit"]) or 0
        o, s = to_num(d["orders_count"]) or 0, to_num(d["sales_count"]) or 0
        d["payout_pct"] = round(tt / sales * 100, 2) if sales else None
        d["profitability"] = round(pr / tt * 100, 2) if tt else None
        d["buyout_pct"] = round(s / o * 100, 2) if o else None
        out.append(d)
    return _apply_edits(conn, out, frm, to, "days")


def month_closing(conn, month: str) -> dict:
    """Закрывающий месячный срез из своей базы + сверка с TS (main/stats за тот же месяц).

    Нужен для бухгалтерской сверки: «сколько продали, сколько к выводу, сколько прибыли».
    """
    frm = month + "-01"
    y, m = int(month[:4]), int(month[5:7])
    nxt = date(y + (m == 12), (m % 12) + 1, 1)
    to = (nxt - timedelta(days=1)).isoformat()
    ser = day_series(conn, {"frm": frm, "to": to})
    tot = {k: round(sum(to_num(d.get(k)) or 0 for d in ser), 2)
           for k in ("sales", "realisation", "to_transfer", "profit", "orders_count", "sales_count",
                     "advertising", "commission", "logistics", "storage", "returns", "cost_of_sales")}
    tot["payout_pct"] = round(tot["to_transfer"] / tot["sales"] * 100, 2) if tot["sales"] else None
    tot["profitability"] = round(tot["profit"] / tot["to_transfer"] * 100, 2) if tot["to_transfer"] else None
    cov = coverage(conn, frm, to)
    return {"month": month, "window": [frm, to], "days": ser, "totals": tot, "coverage": cov,
            "how": "сумма своих подневных строк; сверка с TS — кнопкой «сверить месяц»"}
