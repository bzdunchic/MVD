# -*- coding: utf-8 -*-
"""MVD · L0 → L1: разбор сохранённых ответов TrueStats в БД.

Сырьё не правим (архитектура §2): читаем из data/raw/probe/, пишем в ts_*.
Каждая загрузка регистрируется в src_call — откуда взялось число, всегда видно в UI.

Режим live (когда появится токен) подставляет сюда те же функции, меняя только источник
байтов: tools/ts_client.get_json(path) вместо файлов на диске.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db as _db
from db import (PERCENT_METRICS, STOCK_METRICS, connect, to_num)

import os
# Источник снапа: data/raw/probe (архив из поставки) или data/raw/live (наши живые прогоны).
# data/raw/ никогда не правим и не удаляем — правило №12.
RAW = Path(os.environ.get("MVD_RAW_DIR") or (_db.ROOT / "data" / "raw" / "probe"))


def set_source(path):
    """Сменить каталог снапа (вызывает live.sync перед разбором)."""
    global RAW
    RAW = Path(path)
    return str(RAW)
MARKET = {0: "WB", 1: "Ozon", 2: "YM"}

# колонок в ответах больше, чем метрик в каталоге (ФАКТУРА §6) — заводим словарь сами
KIND_OVERRIDE = {
    "date": "text", "daysCount": "count", "financialMod": "text",
    "customMetrics": "json", "accountIdsFilter": "json",
}


def _load(name):
    p = RAW / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _kind(slug, value=None):
    if slug in KIND_OVERRIDE:
        return KIND_OVERRIDE[slug]
    if slug in STOCK_METRICS:
        return "stock"
    if slug in PERCENT_METRICS:
        return "percent"
    if isinstance(value, int) and abs(value) < 10 ** 7 and slug.endswith("Count"):
        return "count"
    if isinstance(value, int):
        return "count"
    return "flow"


def load_dicts(conn):
    """Справочники: метрики, аккаунты, готовность, фасеты."""
    pm = _load("03_product_metrics.json") or []
    cur = conn.cursor()
    for m in pm:
        meta = m.get("meta") or {}
        cur.execute(
            "INSERT OR REPLACE INTO ts_metric_dict(slug,header,suffix,filter_type,kind,base,hint,seen_in)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (m.get("slug"), m.get("header"), meta.get("suffix"), meta.get("filterType"),
             _kind(m.get("slug")), None, (meta.get("hint") or "")[:900], "catalog"))

    fc = _load("02_facets.json") or {}
    for a in fc.get("accounts", []):
        cur.execute("INSERT OR REPLACE INTO ts_accounts(id,name,account_type,marketplace) VALUES (?,?,?,?)",
                    (str(a.get("id")), a.get("name"), a.get("accountType"), MARKET.get(a.get("accountType"))))
    d = fc.get("date") or {}
    for k, v in [("date_min", d.get("minDate")), ("date_max", d.get("maxDate")),
                 ("latest_report_detailed", fc.get("latestReportDetailedDate")),
                 ("earliest_preliminary", fc.get("earliestPreliminaryDate")),
                 ("brands_n", len(fc.get("brands") or [])), ("categories_n", len(fc.get("categories") or [])),
                 ("groups_n", len(fc.get("groups") or [])),
                 ("legal_entities", ", ".join(x["name"] for x in (fc.get("legalEntities") or []) if isinstance(x, dict)))]:
        cur.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES (?,?)", (k, str(v)))

    rd = _load("01_data_readiness.json") or {}
    for i in rd.get("items", []):
        cur.execute("INSERT OR REPLACE INTO ts_readiness(account_id,data_type,status,last_date,error)"
                    " VALUES (?,?,?,?,?)",
                    (str(i.get("accountId")), i.get("dataType"), i.get("status"),
                     i.get("lastDataDate"), i.get("errorMessage")))

    for f in sorted(RAW.glob("*.request.json")):
        meta = json.loads(f.read_text(encoding="utf-8"))
        cur.execute("INSERT OR IGNORE INTO src_call(source,method,path,body,file,fetched_at,note) VALUES (?,?,?,?,?,?,?)",
                    ("truestats", meta.get("method"), meta.get("path"),
                     json.dumps(meta.get("body"), ensure_ascii=False), f.name.replace(".request.json", ".json"),
                     meta.get("at"), "сохранено зондом"))
    conn.commit()
    return {"metrics": len(pm), "accounts": len(fc.get("accounts") or []),
            "readiness": len(rd.get("items") or [])}


def load_daily(conn):
    """aggregated-view/day → ts_facts_daily (day × metric). 79 колонок на строку."""
    av = _load("04_aggregated_day.json") or {}
    rows = av.get("result") or []
    cur = conn.cursor()
    n = 0
    for r in rows:
        day = r.get("date")
        if not day:
            continue
        for k, v in r.items():
            if k == "customMetrics" or isinstance(v, (dict, list)):
                val, raw = None, json.dumps(v, ensure_ascii=False)
            else:
                val, raw = to_num(v), None if v is None else str(v)
            cur.execute("INSERT OR REPLACE INTO ts_facts_daily(day,metric,value,raw) VALUES (?,?,?,?)",
                        (day, k, val, raw))
            n += 1
    for k, v in (av.get("summary") or {}).items():           # итог за период — отдельная таблица
        cur.execute("INSERT OR REPLACE INTO ts_agg_summary(metric,value,raw) VALUES (?,?,?)",
                    (k, to_num(v) if not isinstance(v, (dict, list)) else None,
                     None if v is None else json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)))
    conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES ('period_from',?)",
                 (rows[-1]["date"] if rows else None,))
    conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES ('period_to',?)",
                 (rows[0]["date"] if rows else None,))

    # ── форма метрики по дням: что реально меняется, а что TS повторяет ──────────
    # На живых данных обнаружено: ВСЕ запасы (stockBalance, capitalizationByCost, …) приходят
    # ОДНИМ И ТЕМ ЖЕ числом в каждой из 7 строк. Значит дневной grain для них nonexistent,
    # а summary = значение × число дней. Это не «остаток на день», это снимок периода.
    kinds = {r["slug"]: r["kind"] for r in conn.execute("SELECT slug,kind FROM ts_metric_dict")}
    shapes = {}
    for r in conn.execute("SELECT metric, day, value FROM ts_facts_daily WHERE metric<>'date'"):
        shapes.setdefault(r["metric"], []).append(r["value"])
    for metric, vals in shapes.items():
        uniq = len({v for v in vals if v is not None})
        kind = kinds.get(metric, "stock" if metric in STOCK_METRICS else
                         "percent" if metric in PERCENT_METRICS else "flow")
        rule = {"stock": "snapshot", "percent": "weighted_or_kpi"}.get(kind, "sum")
        note = ("значение постоянно по всем дням → дневной grain недоступен; summary = значение × days"
                if uniq <= 1 and len(vals) > 1 else "")
        conn.execute("INSERT OR REPLACE INTO ts_metric_shape(metric,days,uniq,is_constant,agg_rule,note)"
                     " VALUES (?,?,?,?,?,?)", (metric, len(vals), uniq, 1 if uniq <= 1 else 0, rule, note))
    conn.commit()
    const = [m for m, v in shapes.items() if len({x for x in v if x is not None}) <= 1 and len(v) > 1]
    return {"days": len(rows), "facts": n, "constant_over_days": sorted(const)}


def load_kpi(conn):
    """main/stats → ts_kpi + ts_waterfall + ts_breakdown (готовые разрезы)."""
    st = _load("05_main_stats.json") or {}
    cur = conn.cursor()
    for k, v in (st.get("stats") or {}).items():
        if isinstance(v, dict):
            cur.execute("INSERT OR REPLACE INTO ts_kpi(metric,value,raw) VALUES (?,?,?)",
                        (k, None, json.dumps(v, ensure_ascii=False)))
        else:
            cur.execute("INSERT OR REPLACE INTO ts_kpi(metric,value,raw) VALUES (?,?,?)",
                        (k, to_num(v), None if v is None else str(v)))
    for i, w in enumerate(st.get("profitDetalization") or []):
        cur.execute("INSERT OR REPLACE INTO ts_waterfall(idx,title,amount) VALUES (?,?,?)",
                    (i, w.get("title"), to_num(w.get("amount"))))
    for kind in ("mpDiscountDetalization", "compensationDetalization",
                 "compensationWithPointsDetalization", "advertisingDetalization"):
        for i, w in enumerate(st.get(kind) or []):
            cur.execute("INSERT OR REPLACE INTO ts_breakdown(kind,idx,title,amount,payload) VALUES (?,?,?,?,?)",
                        (kind, i, w.get("title"), to_num(w.get("amount")), json.dumps(w, ensure_ascii=False)))
    conn.commit()
    return {"kpi": len(st.get("stats") or {}), "waterfall": len(st.get("profitDetalization") or [])}


def load_products(conn):
    """main/products.byProduct → ts_products. 109 колонок: значимые — полями, хвост — в extra."""
    pr = _load("06_main_products.json") or {}
    # TS slug → колонка БД. Явная таблица, без «змейки» на глаз.
    TS2COL = {
        "realisation": "realisation", "sales": "sales", "orders": "orders",
        "ordersCount": "orders_count", "profit": "profit", "profitFin": "profit_fin",
        "costOfSales": "cost_of_sales", "commission": "commission", "logistics": "logistics",
        "storage": "storage", "advertisingExpenseSum": "advertising", "returns": "returns",
        "refunds": "refunds", "salesCount": "sales_count", "stockBalance": "stock_balance",
        "profitability": "profitability", "drr": "drr", "drrSum": "drr_sum", "gmroi": "gmroi",
        "salesTurnover": "sales_turnover", "commentsCount": "comments_count", "cost": "cost",
    }
    cur = conn.cursor()
    cols = set()
    rows = pr.get("byProduct") or []
    for r in rows:
        cols |= set(r)
        # ловушка №9 (найдена при загрузке): accountType в строке товара — МАССИВ [1], не число
        at = r.get("accountType")
        if isinstance(at, (list, tuple)):
            at = at[0] if at else None
        if isinstance(at, str) and at.isdigit():
            at = int(at)
        rest = {k: r.get(k) for k in r if k not in TS2COL}
        rec = {
            "article": str(r.get("article")), "account_id": str(r.get("accountId") or r.get("accountName")),
            "account_type": at, "marketplace": MARKET.get(at),
            "name": r.get("name"), "brand": r.get("brand"), "category": r.get("category"),
            "vendor_code": r.get("vendorCode"), "image": r.get("image"), "link": r.get("link"),
            "group_id": str(r.get("groupId") or "") or None, "group_name": r.get("groupName"),
            "has_multiple_sizes": 1 if r.get("hasMultipleSizes") else 0, "sizes_count": r.get("sizesCount"),
            "share_in_total_profit": to_num(r.get("shareInTotalProfit")),
            "extra": json.dumps(rest, ensure_ascii=False),
        }
        for slug, col in TS2COL.items():
            if slug in r:
                rec[col] = to_num(r.get(slug))
        names = ", ".join(f":{k}" for k in rec)
        cur.execute(f"INSERT OR REPLACE INTO ts_products({', '.join(rec)}) VALUES ({names})", rec)
    for i, t in enumerate((pr.get("topFiveProducts") or [])):
        cur.execute("INSERT OR REPLACE INTO ts_breakdown(kind,idx,title,amount,payload) VALUES (?,?,?,?,?)",
                    ("topFiveProducts", i, str(t.get("name") or t.get("article")), to_num(t.get("profit")),
                     json.dumps(t, ensure_ascii=False)))
    conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES ('articles_total',?)",
                 (str(pr.get("total")),))
    conn.commit()
    return {"rows": len(rows), "columns_seen": len(cols), "total_articles": pr.get("total")}


def load_widgets(conn):
    w = _load("07_widgets.json") or {}
    cur = conn.cursor()
    n = 0
    for t in w.get("topWidgets") or []:
        for i, it in enumerate(t.get("items") or []):
            cur.execute("INSERT OR REPLACE INTO ts_widgets(kind,rank,payload) VALUES (?,?,?)",
                        (t.get("type"), i, json.dumps(it, ensure_ascii=False)))
            n += 1
    conn.commit()
    return {"widgets": n}


def run():
    conn = connect()
    res = {}
    res["dicts"] = load_dicts(conn)
    res["daily"] = load_daily(conn)
    res["kpi"] = load_kpi(conn)
    res["products"] = load_products(conn)
    res["widgets"] = load_widgets(conn)
    conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES ('ingested_at',?)",
                 (datetime.now(timezone.utc).isoformat(timespec="seconds"),))
    mode = "live" if RAW.name == "live" else "raw_probe"
    conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES ('ingest_mode',?)", (mode,))
    conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES ('raw_dir',?)", (str(RAW),))
    conn.commit()
    conn.close()
    return res


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=1))
