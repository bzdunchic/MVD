# -*- coding: utf-8 -*-
"""MVD · «Картина» — понедельная матрица заказов/выкупов по модель+цвет.

Строим по образцу файла коллег (листы «Динамика»): слева артикул, остатки, КСЗ, комментарий;
правее — блоки недель, в каждой три колонки: Заказы | Выкуп | %выкупа (плюс рост к прошлой
неделе). Источник — те же самые окна TrueStats `/reporting/main/products/sizes`: неделя — это
просто окно из 7 дней, поэтому цифры пересчитываются от календаря, а не берутся из снимка.

Комментарий («РК», «новинка») и дата выхода ни в одном API не лежат — их ведём руками
в таблице, они хранятся в article_note и не теряются между синхронизациями.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from datetime import date, datetime, timedelta
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mvdlog as LOG                       # noqa: E402
import sizes                               # noqa: E402
from db import connect, to_num             # noqa: E402

_job = {"running": False, "week": 0, "weeks": 0, "rows": 0, "error": None, "log": []}
_lock = threading.Lock()


def status() -> dict:
    with _lock:
        return dict(_job)


def week_windows(anchor: str | None = None, n: int = 8) -> list:
    """N недель до anchor (по умолчанию — позавчера): [(frm, to, label), …] от старых к новым."""
    end = date.fromisoformat(anchor) if anchor else (date.today() - timedelta(days=1))
    out = []
    for i in range(n - 1, -1, -1):
        to = end - timedelta(days=7 * i)
        frm = to - timedelta(days=6)
        out.append((frm.isoformat(), to.isoformat(), f"{frm:%d.%m}"))
    return out


def build(conn, mp="Ozon", cab="", n=8, anchor="", client=None, only_missing=True) -> dict:
    """Докачиваем окна недель в ts_sizes. Долго (n × артикулы/40 запросов) — поэтому в потоке."""
    with _lock:
        if _job["running"]:
            return {"ok": False, "error": "построение уже идёт"}
        _job.update(running=True, week=0, weeks=n, rows=0, error=None, log=[])
    wins = week_windows(anchor or None, n)
    if client is None:                            # один клиент на весь прогон: интервал и бюджет
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import settings as ST
        from ts_client import TrueStatsClient
        client = TrueStatsClient(min_interval=1.1, save_raw=True,
                                 budget=int(ST.load().get("budget_daily", 10000)))
    done = []
    try:
        for frm, to, lab in wins:
            have = conn.execute("SELECT COUNT(*) n FROM ts_sizes WHERE mp=? AND frm=? AND to_d=?",
                                (mp, frm, to)).fetchone()["n"]
            if only_missing and have:
                done.append({"frm": frm, "to": to, "label": lab, "rows": have, "skipped": True})
                with _lock:
                    _job["week"] += 1
                continue
            with _lock:
                _job["log"].append(f"{datetime.now():%H:%M:%S} неделя {lab}: качаю размеры")
            r = sizes.pull(conn, frm=frm, to=to, mp=mp, client=client)
            done.append({"frm": frm, "to": to, "label": lab, "rows": r.get("rows", 0),
                         "error": r.get("error")})
            with _lock:
                _job["week"] += 1
                _job["rows"] = r.get("rows", 0)
        with _lock:
            _job["running"] = False
        LOG.info("picture", f"недели собраны: {len(done)}", mp=mp, rows=sum(d["rows"] for d in done))
        return {"ok": True, "weeks": done}
    except Exception as e:
        LOG.error("picture", "построение Картины упало", exc=e)
        with _lock:
            _job.update(running=False, error=f"{type(e).__name__}: {str(e)[:200]}")
        return {"ok": False, "error": str(e)[:300], "weeks": done}


def _weekly(conn, mp, cab, frm, to) -> dict:
    """Неделя → {модель|цвет: {orders, sales, ₽продажи, к выводу, прибыль, fbo, fbs}}.

    Источник №1 — своя подневная база (ts_products_daily): недели собираются сами,
    кнопка «собрать недели» не нужна. Источник №2 — размерные окна ts_sizes (запасной).
    """
    import views as V
    V.learn_colors(conn)
    acc_ids = []
    for one in [x.strip() for x in str(cab or "").split(",") if x.strip()]:
        acc_ids += [str(c["account_id"]) for c in V.cabinets(conn) if c["label"] == one]
    acc_ids = sorted(set(acc_ids))
    out = {}
    try:
        sql = ("SELECT article, account_id, MAX(vendor_code) vc, SUM(orders_count) o, "
               "SUM(sales_count) s, SUM(sales) sale, SUM(to_transfer) tt, "
               "SUM(realisation) real, SUM(profit) prof "
               "FROM ts_products_daily WHERE day BETWEEN ? AND ?")
        args = [frm, to]
        if mp:
            sql += " AND mp=?"
            args.append(mp)
        if acc_ids:
            sql += " AND account_id IN (" + ",".join("?" * len(acc_ids)) + ")"
            args += acc_ids
        sql += " GROUP BY article, account_id"
        rows = list(conn.execute(sql, args))
    except Exception:                                            # noqa: BLE001
        rows = []
    if rows:
        last = conn.execute("SELECT MAX(day) d FROM ts_products_daily WHERE day BETWEEN ? AND ?",
                            (frm, to)).fetchone()["d"]
        stock = {(r["article"], r["account_id"]): r for r in conn.execute(
            "SELECT article, account_id, fbs_stock, stock_balance FROM ts_products_daily WHERE day=?",
            (last,))}
        for r in rows:
            vc = r["vc"] or r["article"]
            key = _art_key(vc)
            d = out.setdefault(key, {"orders": 0, "sales": 0, "realisation": 0, "profit": 0,
                                     "sale_rub": 0, "to_transfer": 0, "fbo": 0, "fbs": 0,
                                     "label": _disp(vc)})
            d["orders"] += int(to_num(r["o"]) or 0)
            d["sales"] += int(to_num(r["s"]) or 0)
            d["realisation"] += to_num(r["real"]) or 0
            d["profit"] += to_num(r["prof"]) or 0
            d["sale_rub"] += to_num(r["sale"]) or 0
            d["to_transfer"] += to_num(r["tt"]) or 0
            st = stock.get((r["article"], r["account_id"]))
            if st:
                d["fbo"] += int(to_num(st["stock_balance"]) or 0)
                d["fbs"] += int(to_num(st["fbs_stock"]) or 0)
        for d in out.values():
            d["buyout"] = round(d["sales"] / d["orders"], 4) if d["orders"] else None
        return out
    sql = """SELECT COALESCE(NULLIF(c.offer_id,''), NULLIF(p.vendor_code,''), z.nm_id) AS vc,
                    z.nm_id, SUM(z.ordersCount) o, SUM(z.salesCount) s,
                    SUM(z.realisation) real, SUM(z.profit) prof,
                    MAX(z.stockBalanceInWh) fbo, MAX(z.fbsStockBalance) fbs
             FROM ts_sizes z
             LEFT JOIN ts_products p ON p.article = z.nm_id
             LEFT JOIN cab_products c ON c.mp = z.mp AND c.sku = z.article AND c.cab = z.cab
             WHERE z.mp=? AND z.frm=? AND z.to_d=?"""
    args = [mp, frm, to]
    cabs = [x.strip() for x in str(cab or "").split(",") if x.strip()]
    if cabs:
        sql += " AND z.cab IN (" + ",".join("?" * len(cabs)) + ")"
        args += cabs
    sql += " GROUP BY 1, 2"
    for r in conn.execute(sql, args):
        key = _art_key(r["vc"] or r["nm_id"])
        d = out.setdefault(key, {"orders": 0, "sales": 0, "realisation": 0, "profit": 0,
                                 "sale_rub": 0, "to_transfer": 0, "fbo": 0, "fbs": 0,
                                 "label": _disp(r["vc"] or r["nm_id"])})
        d["orders"] += int(to_num(r["o"]) or 0)
        d["sales"] += int(to_num(r["s"]) or 0)
        d["realisation"] += to_num(r["real"]) or 0
        d["profit"] += to_num(r["prof"]) or 0
        d["fbo"] = max(d["fbo"], int(to_num(r["fbo"]) or 0))
        d["fbs"] = max(d["fbs"], int(to_num(r["fbs"]) or 0))
    for d in out.values():
        d["buyout"] = round(d["sales"] / d["orders"], 4) if d["orders"] else None
    return out


def _art_key(vc: str) -> str:
    """Модель + цвет без размера, нормализованно: «ФРИДА3-красный» (WB) и
    «Фрида-3/Красный/48» (Ozon) дают один ключ «фрида3|красный»."""
    import views as V
    model, color, _size = V.split_vendor(vc)
    return V.model_key(model) + "|" + str(color or "—").strip().casefold()


def _disp(vc: str) -> str:
    """Показ артикула: Модель/Цвет (без размера)."""
    import views as V
    model, color, _size = V.split_vendor(vc)
    return model + ("/" + color if color else "")


def _stored_windows(conn, mp: str) -> list:
    """Все окна размеров площадки: [(frm, to_d, rows)], от старых к новым."""
    return [(r["frm"], r["to_d"], r["n"]) for r in conn.execute(
        "SELECT frm, to_d, COUNT(*) n FROM ts_sizes WHERE mp=? GROUP BY frm, to_d ORDER BY frm", (mp,)).fetchall()]


def matrix(conn, mp="Ozon", cab="", n=8, anchor="", search="", sort="orders") -> dict:
    """Готовая матрица: строки — артикулы, колонки — недели (заказы/выкуп/%выкупа/рост).

    Якорь по умолчанию — конец самого свежего загруженного окна: иначе при пустой базе
    страница просит недели «до вчера» и показывает ноль, хотя данные лежат.
    """
    if not anchor:
        last = None
        try:
            last = conn.execute("SELECT MAX(day) t FROM ts_products_daily" +
                                (" WHERE mp=?" if mp else ""), (mp,) if mp else ()).fetchone()
        except Exception:                                        # noqa: BLE001
            last = None
        if not (last and last["t"]):
            last = conn.execute("SELECT MAX(to_d) t FROM ts_sizes WHERE mp=?", (mp,)).fetchone()
        anchor = (last["t"] if last and last["t"] else None)
    wins = week_windows(anchor or None, n)
    stored = _stored_windows(conn, mp)
    # недели считаем по СВОИМ дням: сколько дней недели реально лежит в подневной базе
    try:
        daily_days = {r["day"]: r["n"] for r in conn.execute(
            "SELECT day, COUNT(*) n FROM ts_products_daily" + (" WHERE mp=?" if mp else "") +
            " GROUP BY day", (mp,) if mp else ())}
    except Exception:                                            # noqa: BLE001
        daily_days = {}
    loaded = []
    for frm, to, lab in wins:
        if daily_days:
            from datetime import date as _d
            span = (_d.fromisoformat(to) - _d.fromisoformat(frm)).days + 1
            got = [d for d in daily_days if frm <= d <= to]
            loaded.append({"frm": frm, "to": to, "label": lab,
                           "rows": sum(daily_days[d] for d in got), "used": [frm, to],
                           "approx": False, "days_have": len(got), "days_want": span,
                           "src": "daily"})
            continue
        hit = next(((f2, t2, nn) for f2, t2, nn in stored if f2 == frm and t2 == to), None)
        approx = False
        if not hit:                                # неделя такой же длины, но со сдвигом ≤3 дней
            from datetime import date as _d
            want = (_d.fromisoformat(to) - _d.fromisoformat(frm)).days + 1
            cand = [(abs((_d.fromisoformat(t2) - _d.fromisoformat(to)).days), f2, t2, nn)
                    for f2, t2, nn in stored
                    if (_d.fromisoformat(t2) - _d.fromisoformat(f2)).days + 1 == want
                    and abs((_d.fromisoformat(t2) - _d.fromisoformat(to)).days) <= 3]
            if cand:
                dd, f2, t2, nn = min(cand)
                hit, approx = (f2, t2, nn), True
        loaded.append({"frm": frm, "to": to, "label": lab, "rows": hit[2] if hit else 0,
                       "used": [hit[0], hit[1]] if hit else None, "approx": approx,
                       "src": "sizes"})
    # неделя без единого дня данных — это «нет данных», а не нули продаж
    have = [w for w in loaded if w["rows"] and (w.get("src") != "daily" or w.get("days_have"))]
    per = [(w, _weekly(conn, mp, cab, (w["used"] or [w["frm"], w["to"]])[0],
                              (w["used"] or [w["frm"], w["to"]])[1])) for w in have]
    keys = set()
    for _w, d in per:
        keys |= set(d)
    notes = {r["model"]: dict(r) for r in conn.execute(
        "SELECT * FROM article_note WHERE mp=?", (mp,)).fetchall()}
    last = per[-1][1] if per else {}
    prev = per[-2][1] if len(per) > 1 else {}
    rows = []
    for k in keys:
        label = next((d[k]["label"] for _w, d in reversed(per) if k in d), k)
        if search and search.lower() not in label.lower():
            continue
        cur, before = last.get(k, {}), prev.get(k, {})
        orders, sales = cur.get("orders", 0), cur.get("sales", 0)
        wk_rate = mean([d[k]["orders"] for _w, d in per[-4:] if k in d] or [0])
        stock = (cur.get("fbo", 0) or 0) + (cur.get("fbs", 0) or 0)
        cells = []
        for _w, d in per:
            e = d.get(k) or {"orders": 0, "sales": 0, "buyout": None}
            cells.append({"orders": e["orders"], "sales": e["sales"], "buyout": e["buyout"]})
        growth = (round(orders / before["orders"] - 1, 3) if before.get("orders") and orders else None)
        rows.append({
            "key": k, "article": label,
            "model": label.split("/")[0].strip(), "color": label.split("/")[1].strip() if "/" in label else "",
            "fbs": cur.get("fbs", 0), "fbo": cur.get("fbo", 0), "stock": stock,
            "ksd_year": round(stock / (wk_rate * 52), 2) if wk_rate > 0 else None,
            "ksd_week": round(stock / wk_rate, 2) if wk_rate > 0 else None,
            "note": (notes.get(k) or {}).get("note") or "",
            "launch": (notes.get(k) or {}).get("launch_date") or "",
            "orders": orders, "sales": sales,
            "buyout": round(sales / orders, 4) if orders else None,
            "growth": growth, "realisation": cur.get("realisation") or 0,
            "profit": cur.get("profit") or 0, "cells": cells,
        })
    keyf = {"orders": lambda r: -r["orders"], "sales": lambda r: -r["sales"],
            "stock": lambda r: -r["stock"], "article": lambda r: r["article"].lower(),
            "buyout": lambda r: -(r["buyout"] or 0), "growth": lambda r: -(r["growth"] or -9)}[sort] \
        if sort in ("orders", "sales", "stock", "article", "buyout", "growth") else (lambda r: -r["orders"])
    rows.sort(key=keyf)
    tot = {"weeks": len(per), "positions": len(rows),
           "orders": sum(r["orders"] for r in rows), "sales": sum(r["sales"] for r in rows),
           "fbo": sum(r["fbo"] for r in rows), "fbs": sum(r["fbs"] for r in rows),
           "realisation": round(sum(r["realisation"] for r in rows), 2),
           "profit": round(sum(r["profit"] for r in rows), 2),
           "by_week": [{"label": w["label"], "frm": w["frm"], "to": w["to"],
                        "orders": sum(d[k]["orders"] for k in d),
                        "sales": sum(d[k]["sales"] for k in d),
                        "buyout": round(sum(d[k]["sales"] for k in d) /
                                        max(1, sum(d[k]["orders"] for k in d)), 4),
                        "used": w.get("used"), "approx": bool(w.get("approx"))}
                       for w, d in per]}
    tot["buyout"] = round(tot["sales"] / tot["orders"], 4) if tot["orders"] else None
    missing = [w["label"] for w in loaded if not w["rows"]]
    return {"rows": rows, "totals": tot, "weeks": loaded, "missing": missing,
            "mp": mp, "cab": cab, "n": n,
            "how": ("окна недель взяты из ts_sizes (TrueStats products/sizes); рост — неделя к "
                    "предыдущей; КСЗ = остаток / средний недельный заказ"
                    + (" · " + str(sum(1 for w in loaded if w.get("approx"))) + " нед. подменены ближайшим окном"
                       if any(w.get("approx") for w in loaded) else "")
                    + (f" · нет данных за {len(missing)} нед. ({', '.join(missing[:4])}) — нажмите «Собрать недели»"
                       if missing else "").rstrip(" —")),
            "note": "колонка «Состав» и «Дата выхода» в карточках площадок не лежат — заполняются руками"}
