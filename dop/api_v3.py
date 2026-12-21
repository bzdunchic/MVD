# -*- coding: utf-8 -*-
"""NEXORA v3.0 — новые API: управленческий контур, финансы WB, финансы ЯМ.

Подключается к существующему webapp.py через attach(app). Старые ручки Ozon
не меняются: новый код живёт рядом и использует те же БД/реестр кабинетов.
"""
from __future__ import annotations

import datetime as dt
import threading
import traceback
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Query

import config
import database as db
import catalog
import management
import sales_1c
import wb_finance
import ym_finance

router = APIRouter()

JOB = {"running": False, "kind": None, "started_at": None, "progress": "",
       "results": {}, "error": None}
JOB_LOCK = threading.Lock()


def _conn():
    return db.get_conn()


def _accounts(conn):
    """Единый реестр: Ozon из config, WB/ЯМ из mp_accounts."""
    out = [dict(c, client_id=int(c["client_id"]), marketplace="ozon") for c in config.CABINETS]
    try:
        for r in conn.execute("SELECT * FROM mp_accounts WHERE is_active=1"):
            d = dict(r)
            out.append({"slug": d["slug"], "name": d["label"], "client_id": int(d["client_id"]),
                        "marketplace": d["marketplace"], "creds": d.get("creds"),
                        "business_id": d.get("business_id"), "campaign_id": d.get("campaign_id")})
    except Exception:
        pass
    return out


def _pick(accounts, marketplace, cabinets=None):
    accs = [a for a in accounts if a["marketplace"] == marketplace]
    if cabinets and cabinets not in ("all", "все", ""):
        want = {s.strip() for s in str(cabinets).split(",")}
        accs = [a for a in accs if a["slug"] in want]
    return accs


def _period(date_from, date_to):
    today = dt.date.today()
    return (date_from or (today - dt.timedelta(days=30)).isoformat(),
            date_to or (today - dt.timedelta(days=1)).isoformat())


def ensure_all(conn):
    wb_finance.ensure_schema(conn)
    ym_finance.ensure_schema(conn)
    management.ensure_schema(conn)
    catalog.ensure_schema(conn)


# ------------------------------------------------------------------ УПРАВЛЕНИЕ
@router.get("/api/mgmt/summary")
def mgmt_summary(date_from: str = Query(None), date_to: str = Query(None),
                 marketplaces: str = Query("all")):
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _accounts(conn)
        if marketplaces and marketplaces != "all":
            keep = {m.strip() for m in marketplaces.split(",")}
            accs = [a for a in accs if a["marketplace"] in keep]
        return management.summary(conn, accs, d_from, d_to)
    finally:
        conn.close()


@router.get("/api/mgmt/decisions")
def mgmt_decisions(date_from: str = Query(None), date_to: str = Query(None)):
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        return {"items": management.decisions(conn, _accounts(conn), d_from, d_to),
                "period": {"from": d_from, "to": d_to}}
    finally:
        conn.close()


@router.get("/api/mgmt/stocks")
def mgmt_stocks():
    """Сводные остатки всех площадок, включая статусы WB «в пути»."""
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _accounts(conn)
        out = {}
        oz = _pick(accs, "ozon")
        if oz:
            ids = [a["client_id"] for a in oz]
            marks = ",".join("?" * len(ids))
            rows = [dict(r) for r in conn.execute(
                f"SELECT wh_type, SUM(quantity) qty, SUM(reserved) reserved FROM stocks"
                f" WHERE cabinet_id IN ({marks}) GROUP BY wh_type", ids)]
            # Статусы отправлений Ozon — те же корзины, что у WB.
            tr = {r["model"]: dict(r) for r in conn.execute(
                f"SELECT pi.model, "
                f" SUM(CASE WHEN po.status_group='in_transit' THEN pi.quantity ELSE 0 END) to_client,"
                f" SUM(CASE WHEN po.status_group='returned' THEN pi.quantity ELSE 0 END) AS [returning]"
                f" FROM posting_items pi JOIN postings po"
                f"   ON po.cabinet_id=pi.cabinet_id AND po.posting_number=pi.posting_number"
                f" WHERE pi.cabinet_id IN ({marks}) GROUP BY pi.model", ids)}
            by_model = {}
            for r in conn.execute(
                    f"SELECT p.model, SUM(s.quantity) sellable, SUM(s.reserved) reserved"
                    f" FROM stocks s JOIN products p"
                    f"   ON p.cabinet_id=s.cabinet_id AND p.sku=s.sku"
                    f" WHERE s.cabinet_id IN ({marks}) GROUP BY p.model", ids):
                t = tr.get(r["model"]) or {}
                by_model[r["model"]] = {
                    "model": r["model"], "sellable": int(r["sellable"] or 0),
                    "reserved": int(r["reserved"] or 0),
                    "to_client": int(t.get("to_client") or 0),
                    "returning": int(t.get("returning") or 0)}
            for m, t in tr.items():
                if m not in by_model:
                    by_model[m] = {"model": m, "sellable": 0, "reserved": 0,
                                   "to_client": int(t.get("to_client") or 0),
                                   "returning": int(t.get("returning") or 0)}
            out["ozon"] = {
                "rows": rows,
                "sellable": sum(int(r["qty"] or 0) for r in rows),
                "reserved": sum(int(r["reserved"] or 0) for r in rows),
                "to_client": sum(v["to_client"] for v in by_model.values()),
                "returning": sum(v["returning"] for v in by_model.values()),
                "by_model": sorted(by_model.values(), key=lambda x: -x["sellable"]),
                "updated_at": conn.execute(
                    f"SELECT MAX(updated_at) FROM stocks WHERE cabinet_id IN ({marks})",
                    ids).fetchone()[0]}
        wb = _pick(accs, "wb")
        if wb:
            out["wb"] = wb_finance.stocks_summary(conn, [a["client_id"] for a in wb])
        # Сквозная таблица по моделям: одна строка = модель по всем площадкам.
        merged = {}
        for mk, blk in out.items():
            for r in blk.get("by_model") or []:
                m = r.get("model") or "—"
                d = merged.setdefault(m, {"model": m, "platforms": [], "sellable": 0,
                                          "to_client": 0, "returning": 0, "by_mk": {}})
                vals = {"sellable": int(r.get("sellable") or 0),
                        "to_client": int(r.get("to_client") or 0),
                        "returning": int(r.get("returning") or 0)}
                d["by_mk"][mk] = vals
                if mk not in d["platforms"]:
                    d["platforms"].append(mk)
                for k, v in vals.items():
                    d[k] += v
        return {"platforms": out,
                "models": sorted(merged.values(), key=lambda x: -x["sellable"]),
                "note": "Сквозной остаток по моделям. Детали и статусы — в разделе каждой площадки."}
    finally:
        conn.close()


@router.post("/api/mgmt/settings")
def mgmt_settings(payload: dict = Body(...)):
    conn = _conn()
    try:
        ensure_all(conn)
        conn.execute(
            "UPDATE mgmt_settings SET tax_rate=COALESCE(?,tax_rate),"
            " fixed_costs=COALESCE(?,fixed_costs), target_margin=COALESCE(?,target_margin),"
            " updated_at=? WHERE id=1",
            (payload.get("tax_rate"), payload.get("fixed_costs"), payload.get("target_margin"),
             dt.datetime.now().isoformat(timespec="seconds")))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ------------------------------------------------------------------ WB
@router.get("/api/wb/finance")
def wb_fin(date_from: str = Query(None), date_to: str = Query(None),
           cabinets: str = Query("all"), level: str = Query("model")):
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _pick(_accounts(conn), "wb", cabinets)
        ids = [a["client_id"] for a in accs]
        e = wb_finance.economics(conn, ids, d_from, d_to, level, management.model_costs(conn))
        e["accounts"] = [{"slug": a["slug"], "name": a["name"]} for a in accs]
        e["period"] = {"from": d_from, "to": d_to}
        st = conn.execute(
            "SELECT cabinet_id,last_from,last_to,last_run,status,message FROM wb_fin_state"
        ).fetchall() if ids else []
        e["state"] = [dict(r) for r in st]
        return e
    finally:
        conn.close()


@router.get("/api/wb/stocks")
def wb_stocks(cabinets: str = Query("all")):
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _pick(_accounts(conn), "wb", cabinets)
        s = wb_finance.stocks_summary(conn, [a["client_id"] for a in accs])
        s["accounts"] = [{"slug": a["slug"], "name": a["name"]} for a in accs]
        s["buckets_order"] = [wb_finance.BUCKET_SELLABLE, wb_finance.BUCKET_TO_CLIENT,
                              wb_finance.BUCKET_RETURN, wb_finance.BUCKET_OTHER]
        return s
    finally:
        conn.close()


@router.get("/api/wb/dashboard")
def wb_dashboard(date_from: str = Query(None), date_to: str = Query(None),
                 cabinets: str = Query("all")):
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _pick(_accounts(conn), "wb", cabinets)
        ids = [a["client_id"] for a in accs]
        e = wb_finance.economics(conn, ids, d_from, d_to, "model", management.model_costs(conn))
        stocks = wb_finance.stocks_summary(conn, ids)
        t = e["totals"]
        days = max(1, (dt.date.fromisoformat(d_to) - dt.date.fromisoformat(d_from)).days + 1)
        series = []
        if ids:
            marks = ",".join("?" * len(ids))
            series = [dict(r) for r in conn.execute(
                f"SELECT rr_date d, SUM(retail_amount) revenue,"
                f" SUM(for_pay - delivery - storage - acceptance - penalty - deduction - additional) payout,"
                f" SUM(CASE WHEN doc_type IN ('Продажа','Возврат') THEN qty ELSE 0 END) qty"
                f" FROM wb_fin_rows WHERE cabinet_id IN ({marks})"
                f" AND rr_date BETWEEN ? AND ? GROUP BY rr_date ORDER BY rr_date",
                ids + [d_from, d_to])]
        # Выкуп WB = 1 − возвраты/продажи по документам отчёта реализации.
        # Берём из того же источника, что и деньги, — иначе цифры разойдутся.
        buyout = t.get("buyout_pct")
        return {"period": {"from": d_from, "to": d_to}, "days": days,
                "accounts": [{"slug": a["slug"], "name": a["name"]} for a in accs],
                "kpi": {"revenue": t.get("retail"), "payout": t.get("payout"),
                        "profit": t.get("profit"), "qty": t.get("qty"),
                        "ads": t.get("ads"), "drr_pct": t.get("drr_pct"),
                        "buyout_pct": buyout, "qty_sold": t.get("qty_sold"),
                        "qty_returned": t.get("qty_returned"),
                        "payout_gross": t.get("payout_gross"),
                        "profit_per_day": round((t.get("profit") or 0) / days, 2),
                        "margin_pct": round((t.get("profit") or 0) / t["retail"] * 100, 2)
                        if t.get("retail") else None},
                "series": series, "top_models": e["rows"][:15],
                "stocks": stocks["buckets"], "control": e["control"],
                "ads_inside_deduction": t.get("ads_inside_deduction")}
    finally:
        conn.close()


@router.get("/api/wb/radar")
def wb_radar(date_from: str = Query(None), date_to: str = Query(None),
             cabinets: str = Query("all")):
    """Радар WB: убыточные модели, высокий ДРР, дорогая логистика, залежи."""
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        ids = [a["client_id"] for a in _pick(_accounts(conn), "wb", cabinets)]
        e = wb_finance.economics(conn, ids, d_from, d_to, "model", management.model_costs(conn))
        stocks = {r["model"]: r for r in wb_finance.stocks_summary(conn, ids)["by_model"]}
        alerts = []
        for r in e["rows"]:
            st = stocks.get(r["model"]) or {}
            sellable = int(st.get("sellable") or 0)
            if r["profit"] < 0 and r["qty"]:
                alerts.append({"level": "bad", "kind": "loss", "model": r["model"],
                               "text": f"Убыток {r['profit']:,.0f} ₽ на {r['qty']} шт",
                               "value": r["profit"]})
            if r["drr_pct"] is not None and r["drr_pct"] > 20:
                alerts.append({"level": "warn", "kind": "drr", "model": r["model"],
                               "text": f"ДРР {r['drr_pct']}% от розницы", "value": r["drr_pct"]})
            if r["retail"] and r["delivery"] / r["retail"] > 0.15:
                alerts.append({"level": "warn", "kind": "logistics", "model": r["model"],
                               "text": f"Логистика {r['delivery']/r['retail']*100:.1f}% от выручки",
                               "value": round(r["delivery"], 2)})
            if sellable > 20 and not r["qty"]:
                alerts.append({"level": "warn", "kind": "dead", "model": r["model"],
                               "text": f"{sellable} шт на складе, продаж за период нет",
                               "value": sellable})
        order = {"bad": 0, "warn": 1, "info": 2}
        alerts.sort(key=lambda a: (order.get(a["level"], 3), a.get("value") or 0))
        return {"alerts": alerts, "period": {"from": d_from, "to": d_to},
                "models_checked": len(e["rows"])}
    finally:
        conn.close()


# ------------------------------------------------------------------ ЯМ
@router.get("/api/ym/dashboard")
def ym_dashboard(date_from: str = Query(None), date_to: str = Query(None),
                 cabinets: str = Query("all")):
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _pick(_accounts(conn), "ym", cabinets)
        ids = [a["client_id"] for a in accs]
        e = ym_finance.economics(conn, ids, d_from, d_to, "model", management.model_costs(conn))
        t = e["totals"]
        months = []
        if ids:
            marks = ",".join("?" * len(ids))
            months = [dict(r) for r in conn.execute(
                f"SELECT month,"
                f" SUM(CASE WHEN doc_type='Доставлено' THEN qty_delivered ELSE 0 END) qty,"
                f" SUM(CASE WHEN doc_type IN ('Доставлено','Возврат') THEN sale_amount ELSE 0 END) revenue"
                f" FROM ym_realization WHERE cabinet_id IN ({marks})"
                f" GROUP BY month ORDER BY month", ids)]
        return {"period": {"from": d_from, "to": d_to},
                "accounts": [{"slug": a["slug"], "name": a["name"]} for a in accs],
                "kpi": {"revenue": t.get("revenue"), "payout": t.get("payout"),
                        "profit": t.get("profit"), "qty": t.get("qty"),
                        "buyout_pct": t.get("buyout_pct"), "fees": t.get("fees"),
                        "ads": t.get("ads"), "drr_pct": t.get("drr_pct"),
                        "margin_pct": round((t.get("profit") or 0) / t["revenue"] * 100, 2)
                        if t.get("revenue") else None},
                "months": months, "top_models": e["rows"][:15],
                "summary": e.get("summary", []),
                "payments": e["payments"], "note": e["note"]}
    finally:
        conn.close()


@router.get("/api/ym/finance")
def ym_fin(date_from: str = Query(None), date_to: str = Query(None),
           cabinets: str = Query("all"), level: str = Query("model")):
    d_from, d_to = _period(date_from, date_to)
    conn = _conn()
    try:
        ensure_all(conn)
        ids = [a["client_id"] for a in _pick(_accounts(conn), "ym", cabinets)]
        e = ym_finance.economics(conn, ids, d_from, d_to, level, management.model_costs(conn))
        e["period"] = {"from": d_from, "to": d_to}
        return e
    finally:
        conn.close()


# ------------------------------------------------------------------ СИНК
def _job_worker(kind, cabinets, date_from, date_to, months, force=False):
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _accounts(conn)
        results = {}
        if kind in ("wb", "all"):
            for a in _pick(accs, "wb", cabinets):
                key = a["slug"]
                try:
                    wp = f"WB {a['name']}"
                    JOB["progress"] = f"{wp}: отчёт реализации"
                    cl = wb_finance.WBFinanceClient(a["creds"])
                    fin = wb_finance.ingest_finance(
                        conn, a["client_id"], cl, date_from, date_to,
                        on_progress=lambda m: JOB.update(progress=f"{wp}: {m}"))
                    JOB["progress"] = f"WB {a['name']}: реклама"
                    ads = wb_finance.ingest_ads(conn, a["client_id"], cl, date_from, date_to)
                    # Каталог ПЕРЕД остатками: метод остатков не отдаёт артикул
                    # продавца, модель берётся по штрихкоду из каталога. Если
                    # грузить наоборот, первый прогон даёт остатки «без модели».
                    JOB["progress"] = f"WB {a['name']}: каталог карточек"
                    try:
                        cat = catalog.ingest_wb_cards(conn, a["client_id"],
                                                      catalog.WBCatalogClient(a["creds"]))
                    except Exception as e:
                        cat = {"error": str(e)[:200]}
                    JOB["progress"] = f"WB {a['name']}: остатки по статусам"
                    stk = wb_finance.ingest_stocks(conn, a["client_id"], cl)
                    results[key] = {"finance": fin, "ads": ads, "stocks": stk, "catalog": cat}
                except Exception as e:
                    results[key] = {"error": str(e)[:300]}
        if kind in ("ym", "all"):
            for a in _pick(accs, "ym", cabinets):
                key = a["slug"]
                try:
                    # Прогресс ЯМ отдаём прямо в статус: площадка ставит паузы
                    # до 2 минут, и без текста пользователь считает синк зависшим.
                    prefix = f"ЯМ {a['name']}"
                    cl = ym_finance.YMReportClient(
                        a["creds"], raw_dir=config.RAW_DIR,
                        on_progress=lambda m: JOB.update(progress=f"{prefix}: {m}"))
                    camp = a.get("campaign_id")
                    biz = a.get("business_id") or camp
                    out = {"realization": [], "services": None, "payments": None, "errors": []}
                    # Каждый шаг независим: ошибка одного отчёта не должна
                    # обнулять остальные (раньше весь кабинет падал целиком).
                    for y, m in months:
                        JOB["progress"] = f"{prefix}: реализация {y}-{m:02d}"
                        try:
                            out["realization"].append(
                                ym_finance.ingest_realization(conn, a["client_id"], cl, camp, y, m,
                                                              force=force))
                        except Exception as e:
                            out["errors"].append(f"реализация {y}-{m:02d}: {str(e)[:200]}")
                    JOB["progress"] = f"{prefix}: услуги"
                    try:
                        out["services"] = ym_finance.ingest_services(conn, a["client_id"], cl, biz,
                                                                     date_from, date_to)
                    except Exception as e:
                        out["errors"].append("услуги: " + str(e)[:200])
                    JOB["progress"] = f"{prefix}: платежи"
                    try:
                        out["payments"] = ym_finance.ingest_payments(conn, a["client_id"], cl, biz,
                                                                     date_from, date_to)
                    except Exception as e:
                        out["errors"].append("платежи: " + str(e)[:200])
                    ok = not out["errors"]
                    if ok:
                        out.pop("errors")
                    conn.execute(
                        "INSERT OR REPLACE INTO ym_fin_state(cabinet_id,last_run,status,message,months_loaded)"
                        " VALUES(?,?,?,?,?)",
                        (a["client_id"], dt.datetime.now().isoformat(timespec="seconds"),
                         "OK" if ok else "PARTIAL",
                         "реализация+услуги+платежи" if ok else "; ".join(out["errors"])[:500],
                         ",".join(f"{y}-{m:02d}" for y, m in months)))
                    conn.commit()
                    results[key] = out
                except Exception as e:
                    results[key] = {"error": str(e)[:300]}
        JOB["results"] = results
        JOB["progress"] = "готово"
    except Exception as e:
        JOB["error"] = f"{e}\n{traceback.format_exc()[-800:]}"
    finally:
        conn.close()
        JOB["running"] = False


@router.post("/api/v3/sync")
def v3_sync(payload: dict = Body(...)):
    """Загрузка финансов WB/ЯМ. Пишет только в локальную БД, на площадки — только чтение."""
    kind = (payload.get("kind") or "all").lower()
    if kind not in ("wb", "ym", "all"):
        raise HTTPException(422, "kind должен быть wb | ym | all")
    d_from, d_to = _period(payload.get("date_from"), payload.get("date_to"))
    months = payload.get("months")
    if not months:
        a, b = dt.date.fromisoformat(d_from), dt.date.fromisoformat(d_to)
        seen, cur = [], dt.date(a.year, a.month, 1)
        while cur <= b:
            seen.append([cur.year, cur.month])
            cur = dt.date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        months = seen
    else:
        months = [[int(str(m)[:4]), int(str(m)[5:7])] for m in months]
    with JOB_LOCK:
        if JOB["running"]:
            raise HTTPException(409, "Синхронизация уже идёт")
        JOB.update(running=True, kind=kind, started_at=dt.datetime.now().isoformat(timespec="seconds"),
                   progress="старт", results={}, error=None)
    threading.Thread(target=_job_worker,
                     args=(kind, payload.get("cabinets"), d_from, d_to, months,
                           bool(payload.get("force"))),
                     daemon=True).start()
    return {"ok": True, "kind": kind, "period": {"from": d_from, "to": d_to}, "months": months}


@router.get("/api/v3/sync/status")
def v3_sync_status():
    return dict(JOB)


# ------------------------------------------------------------------ КАТАЛОГ / 1С
@router.get("/api/catalog/status")
def catalog_status():
    """Покрытие сквозного каталога: сколько карточек и ШК по каждому кабинету."""
    conn = _conn()
    try:
        ensure_all(conn)
        return catalog.coverage(conn)
    finally:
        conn.close()


@router.post("/api/catalog/sync")
def catalog_sync(payload: dict = Body(default={})):
    """Обновить каталог кабинетов. WB — из content-api, Ozon/ЯМ — из products."""
    conn = _conn()
    try:
        ensure_all(conn)
        accs = _accounts(conn)
        out = {"accounts": [], "errors": []}
        want = (payload or {}).get("marketplace", "all")
        for a in _pick(accs, "wb", (payload or {}).get("cabinets")):
            if want not in ("all", "wb"):
                break
            try:
                r = catalog.ingest_wb_cards(conn, a["client_id"],
                                            catalog.WBCatalogClient(a["creds"]))
                out["accounts"].append(dict(r, slug=a["slug"], name=a["name"], marketplace="wb"))
            except Exception as e:
                out["errors"].append({"slug": a["slug"], "error": str(e)[:250]})
        out["from_products"] = catalog.ingest_from_products(conn)
        return out
    finally:
        conn.close()


@router.get("/api/projects/1c")
def projects_1c(file: str = Query(None)):
    """Отчёт 1С «Продажи по контрагентам» → проекты (кабинеты площадок).

    Без параметра берём самый свежий файл из data/1c/inbox.
    """
    conn = _conn()
    try:
        ensure_all(conn)
        path = file
        if not path:
            # НЕ зовём production_core.scan_inbox: он прогоняет каждый файл
            # через DOM-парсер, а лист этого отчёта — 40 МБ XML (процесс убивало
            # по памяти). Здесь нужен только список файлов, читаем потоково.
            root = config.BASE_DIR / "data" / "1c" / "inbox"
            cand = [p for p in root.rglob("*")
                    if p.is_file() and p.suffix.lower() in (".xlsx", ".xls")
                    and "processed" not in p.parts and not p.name.startswith("~$")]
            if not cand:
                raise HTTPException(404, "Нет файла 1С в data/1c/inbox. "
                                         "Положите туда отчёт «Продажи» с группировкой "
                                         "по контрагентам (см. ВЫГРУЗКИ_1С_ИНСТРУКЦИЯ.md).")
            cand.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            path = str(cand[0])
        parsed = sales_1c.parse_sales(path)
        res = sales_1c.split_by_cabinet(conn, parsed)
        res["file"] = Path(path).name
        res["catalog"] = catalog.coverage(conn)
        tot = sum(l["amount"] for l in parsed["leaves"])
        g = parsed.get("grand") or {}
        res["control"] = {"rows": len(parsed["leaves"]), "sum_rows": round(tot, 2),
                          "grand": g.get("amount"),
                          "delta": round(tot - (g.get("amount") or 0), 2)}
        return res
    finally:
        conn.close()


@router.post("/api/catalog/alias")
def catalog_alias(payload: dict = Body(...)):
    """Ручная связь «модель 1С → кабинет площадки». Задаёт человек, не алгоритм."""
    conn = _conn()
    try:
        ensure_all(conn)
        return catalog.set_alias(conn, payload.get("name_1c", ""),
                                 payload.get("marketplace", "wb"),
                                 int(payload.get("cabinet_id") or 0),
                                 payload.get("model_mp", ""), payload.get("note", ""))
    finally:
        conn.close()


@router.get("/api/v3/health")
def v3_health():
    """Что загружено в новые контуры — честная карта покрытия данных."""
    conn = _conn()
    try:
        ensure_all(conn)
        out = {}
        for table, label in (("wb_fin_rows", "wb_finance_rows"), ("wb_fin_reports", "wb_reports"),
                             ("wb_ads_daily", "wb_ads_rows"), ("wb_stock_status", "wb_stock_rows"),
                             ("ym_realization", "ym_realization_rows"), ("ym_services", "ym_services"),
                             ("ym_payments", "ym_payments")):
            try:
                out[label] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except Exception:
                out[label] = 0
        return {"ok": True, "counts": out, "job": dict(JOB)}
    finally:
        conn.close()


def attach(app):
    app.include_router(router)
