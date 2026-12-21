# -*- coding: utf-8 -*-
"""MVD · L3 — HTTP-сервер и витрина API.

Только stdlib: sqlite3 + http.server. Никаких pip-зависимостей — запуск одним скриптом
на Windows (правило №9 «портативность», «без CDN»). Это сознательный отказ от FastAPI из
архитектуры §7: тот же ванильный слой, но не требует установки вообще.

/api/*  — готовые срезы под экраны. Каждое число несёт источник и формулу (архитектура §1).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db as _db
import metrics as M
import settings as ST
import views as V
import cards as CD
import keys as KY
import sizes as SZ
import fbo as FBO
import picture as PIC
import jobs as JB
import kb as KB
import hub as HUB
import sync as SYNC
import ozonperf as OP
import xlsx
import mvdlog as LOG                                   # системный журнал: все шаги и ошибки
from db import connect, to_num

STATIC = Path(__file__).resolve().parent / "static"
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
        ".png": "image/png", ".jpg": "image/jpeg", ".ico": "image/x-icon", ".woff2": "font/woff2"}


def _jall(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _kpi(conn) -> dict:
    return {r["metric"]: r["value"] for r in conn.execute("SELECT metric,value FROM ts_kpi")}


def _meta(conn) -> dict:
    return dict(conn.execute("SELECT key,value FROM ts_meta").fetchall())


def _accounts(conn):
    return _jall(conn, "SELECT * FROM ts_accounts ORDER BY account_type,name")


def _readiness(conn):
    return _jall(conn, "SELECT * FROM ts_readiness ORDER BY status DESC, account_id")


# ── эндпоинты ───────────────────────────────────────────────────────
def _drr_view(k):
    """Все варианты ДРР + явная пометка, какой из них основной по настройкам."""
    base = ST.load().get("drr_base", "drr")
    rows = M.drr_table(k)
    for r in rows:
        r["primary"] = (r["slug"] == base)
    rows.sort(key=lambda r: (not r["primary"], r["slug"]))
    return rows


def _breakdown(conn):
    """Готовые разрезы KPI-ручки + topFiveProducts; поля payload разбираем в словарь."""
    out = {}
    for r in conn.execute("SELECT kind,title,amount,payload FROM ts_breakdown ORDER BY kind,idx").fetchall():
        try:
            extra = json.loads(r["payload"] or "{}")
        except json.JSONDecodeError:
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        extra.setdefault("title", r["title"])
        extra.setdefault("amount", r["amount"])
        out.setdefault(r["kind"], []).append(extra)
    return out


def api_summary(conn, q=None):
    k = _kpi(conn)
    wf = _jall(conn, "SELECT idx,title,amount FROM ts_waterfall ORDER BY idx")
    md = _meta(conn)
    agg = {r["metric"]: r["value"] for r in conn.execute("SELECT metric,value FROM ts_agg_summary")}
    days = _pivot(conn)
    calls = _jall(conn, "SELECT source,method,path,fetched_at,note FROM src_call ORDER BY id")
    # ловушка №1 вживую: сумма дневных остатков против summary/KPI
    stock_sum = conn.execute("SELECT SUM(value) FROM ts_facts_daily WHERE metric='stockBalance'").fetchone()[0]
    stock_const = conn.execute("SELECT value FROM ts_facts_daily WHERE metric='stockBalance'"
                               " ORDER BY day DESC LIMIT 1").fetchone()[0]
    shapes = _jall(conn, "SELECT * FROM ts_metric_shape WHERE is_constant=1 ORDER BY metric")
    return {
        "period": {"from": md.get("period_from"), "to": md.get("period_to"),
                   "date_min": md.get("date_min"), "date_max": md.get("date_max"),
                   "latest_detailed": md.get("latest_report_detailed"),
                   "earliest_preliminary": md.get("earliest_preliminary")},
        "mode": md.get("ingest_mode"), "ingested_at": md.get("ingested_at"),
        "coverage": {
            "articles_total": int(md.get("articles_total") or 0),
            "articles_loaded": conn.execute("SELECT COUNT(*) FROM ts_products").fetchone()[0],
            "pages_total": -(-int(md.get("articles_total") or 0) // 50),
        },
        "kpi": k,
        "agg_summary": agg,
        "constant_metrics": shapes,
        "waterfall": wf,
        "waterfall_check": {"sum": round(sum(w["amount"] or 0 for w in wf), 2), "profit": k.get("profit")},
        "breakdown": _breakdown(conn),
        "drr": _drr_view(k),
        "trend": days,
        "accounts": _accounts(conn),
        "readiness": _readiness(conn),
        "legal_entities": md.get("legal_entities"),
        "groups_n": md.get("groups_n"), "brands_n": md.get("brands_n"), "categories_n": md.get("categories_n"),
        "unidentified": _unidentified(conn),
        "checks": M.identity_checks(k, wf, agg) + [{
            "name": "Остаток в agg/day — это НЕ дневной ряд, а один снимок на все дни",
            "a": stock_const, "b": k.get("stockBalance"),
            "delta": round((stock_const or 0) - (k.get("stockBalance") or 0), 2), "tol": 0.01,
            "formula": f"{len(days)} одинаковых значений {stock_const:,.0f} → agg.summary даёт "
                       f"{stock_sum:,.0f} (= ×{len(days)}); KPI-ручка за тот же период даёт "
                       f"{k.get('stockBalance'):,.0f}. Дневной grain по запасам недоступен — "
                       "нужны /warehouse/history или /stock-history (ещё не зондированы)",
            "src": "TS agg/day + main/stats", "verdict": "DIFF",
        }, {
            "name": "Процент выкупа нельзя пересчитать из полей ответа",
            "a": None, "b": k.get("averageRedemption"), "delta": None, "tol": None,
            "formula": "перебором по всем парам 91 поля main/stats и 79 полей agg/day (±0.04 п.п.) "
                       "значение 44.56% не воспроизводится: TS считает его по своей базе «принятых решений», "
                       "её в ответе нет. Берём из KPI за нужный период, не выдумываем формулу (правило №13)",
            "src": "TS main/stats", "verdict": "note",
        }],
        "provenance": calls,
        "warnings": [
            "revenueStructure из TS не является водопадом P&L — см. проверку identity_checks",
            f"Загружена страница 1 из {-(-int(md.get('articles_total') or 0)//50)} товаров: "
            "суммы по товарам не равны суммам по кабинету",
        ],
    }


def _pivot(conn):
    rows = conn.execute("""SELECT day, metric, value FROM ts_facts_daily
                           WHERE metric IN ('realisation','sales','profit','ordersCount','advertisingExpenseSum',
                                            'commission','costOfSales','logistics','stockBalance','returns','refunds')
                           ORDER BY day DESC""").fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["day"], {"day": r["day"]})[r["metric"]] = r["value"]
    return sorted(out.values(), key=lambda x: x["day"], reverse=True)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _effective_group():
    """Группа товара = наша локальная правка, иначе то, что пришло из TS. Одна формула на весь фронт."""
    return "COALESCE(NULLIF(TRIM(m.group_name), ''), NULLIF(TRIM(p.group_name), ''))"


def api_products(conn, q=None):
    q = q or {}
    sort = (q.get("sort", ["realisation"])[0])
    allowed = {"realisation", "sales", "profit", "orders_count", "commission", "logistics",
               "cost_of_sales", "advertising", "stock_balance", "profitability", "drr",
               "sales_turnover", "gmroi", "comments_count", "returns", "name", "brand"}
    if sort not in allowed:
        sort = "realisation"
    direction = "ASC" if (q.get("dir", ["desc"])[0].lower() == "asc") else "DESC"
    where, args = ["1=1"], []
    if q.get("market", [""])[0]:
        where.append("p.marketplace=?"); args.append(q["market"][0])
    if q.get("q", [""])[0]:
        t = f"%{q['q'][0]}%"
        where.append("(p.name LIKE ? OR p.article LIKE ? OR p.vendor_code LIKE ? OR p.brand LIKE ?)")
        args += [t, t, t, t]
    if q.get("nogroup", [""])[0] in ("1", "true", "да"):
        where.append(f"{_effective_group()} IS NULL")
    limit = min(int(q.get("limit", ["200"])[0]), 1000)
    sql = (f"SELECT p.*, {_effective_group()} AS group_effective, "
           f"CASE WHEN TRIM(COALESCE(m.group_name,'')) <> '' THEN 1 ELSE 0 END AS group_mapped "
           f"FROM ts_products p LEFT JOIN map_article_group m "
           f"ON m.article = p.article AND (m.account_id = p.account_id OR m.account_id = 0) "
           f"WHERE {' AND '.join(where)} ORDER BY p.{sort} {direction} LIMIT ?")
    rows = _jall(conn, sql, args + [limit])
    prof = [r["profit"] or 0 for r in rows]
    abcs = M.abc(prof)
    for r, a in zip(rows, abcs):
        r["abc_profit"] = a
        try:
            r["extra"] = json.loads(r.get("extra") or "{}")
        except json.JSONDecodeError:
            r["extra"] = {}
    return {"rows": rows, "n": len(rows), "sort": sort, "dir": direction.lower(),
            "nogroup": q.get("nogroup", [""])[0] or None,
            "totals": {k: sum((r[k] or 0) for r in rows) for k in
                       ("realisation", "sales", "profit", "commission", "logistics", "advertising",
                        "cost_of_sales", "stock_balance", "orders_count")}}


def _unidentified(conn):
    """«Неопознанный товар» = артикул без группы (в TS или в нашей правке).
    База одна: загруженные в этом окне артикулы. На всю прибыль периода не делим никогда."""
    g = _effective_group()
    row = conn.execute(
        f"SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN {g} IS NULL THEN p.profit END),0) up,"
        f" COALESCE(SUM(p.profit),0) tp, COALESCE(SUM(CASE WHEN {g} IS NULL THEN p.realisation END),0) ur"
        f" FROM ts_products p LEFT JOIN map_article_group m"
        f" ON m.article=p.article AND (m.account_id=p.account_id OR m.account_id=0)").fetchone()
    mapped = conn.execute("SELECT COUNT(*) FROM map_article_group").fetchone()[0]
    share = (row[1] / row[2] * 100) if row[2] else None
    return {"articles": row[0], "ungrouped_articles": None if not row[0] else conn.execute(
        f"SELECT COUNT(*) FROM ts_products p LEFT JOIN map_article_group m"
        f" ON m.article=p.article AND (m.account_id=p.account_id OR m.account_id=0)"
        f" WHERE {g} IS NULL").fetchone()[0],
        "profit": round(row[1], 2), "realisation": round(row[3], 2),
        "profit_loaded_total": round(row[2], 2),
        "share_of_loaded_profit": None if share is None else round(share, 2),
        "mapped_localy": mapped,
        "basis": "база: только загруженные артикулы текущего окна; на прибыль всего периода не делить",
        "examples": [dict(a) for a in conn.execute(
            f"SELECT p.article, p.name, p.brand, p.marketplace, p.profit FROM ts_products p "
            f"LEFT JOIN map_article_group m ON m.article=p.article "
            f"AND (m.account_id=p.account_id OR m.account_id=0) WHERE {g} IS NULL "
            f"ORDER BY p.profit DESC LIMIT 12")]}


# ══ СТРАНИЦЫ ПЛОЩАДОК ═══════════════════════════════════════════════════════
# TS игнорирует фильтры по аккаунтам/площадкам (проверено 12 вариантами тела 06.12),
# поэтому считаем сами от ОДНОЙ базы — таблицы артикулов. Расхождение с KPI кабинета
# показываем явно, а не «подгоняем»: в KPI есть начисления без привязки к артикулу.

MP_SUM = ["realisation", "sales", "profit", "cost_of_sales", "commission", "logistics",
          "storage", "advertising", "returns", "refunds", "orders_count", "sales_count",
          "stock_balance", "comments_count"]


def _mp_where(m):
    return ("p.marketplace = ?", [m]) if m else ("1=1", [])


def _mp_sums(conn, m):
    w, a = _mp_where(m)
    cols = ", ".join(f"COALESCE(SUM(p.{c}),0) AS {c}" for c in MP_SUM)
    row = conn.execute(f"SELECT COUNT(*) AS articles, {cols} FROM ts_products p WHERE {w}", a).fetchone()
    d = {k: row[k] for k in row.keys()}
    r = d["realisation"] or 0
    d["margin"] = (d["profit"] / r * 100) if r else None
    d["drr_articles"] = (d["advertising"] / r * 100) if r else None
    d["avg_profit_per_article"] = (d["profit"] / d["articles"]) if d["articles"] else None
    d["expense_sum"] = sum(d[k] for k in ("cost_of_sales", "commission", "logistics", "storage",
                                          "advertising", "returns", "refunds"))
    d["unexplained"] = round(r - d["expense_sum"] - d["profit"], 2)
    return d


def api_market(conn, q=None):
    q = q or {}
    m = (q.get("m", [""])[0] or "").strip()
    known = [r[0] for r in conn.execute(
        "SELECT DISTINCT marketplace FROM ts_products WHERE marketplace IS NOT NULL ORDER BY 1")]
    if m and m not in known:
        # отсутствие данных — не ноль и не ошибка: показываем подключённые аккаунты и причину
        md0 = _meta(conn)
        accs = [dict(r) for r in conn.execute(
            "SELECT id, name FROM ts_accounts WHERE marketplace = ? ORDER BY name", (m,))]
        return {"marketplace": m, "known": known, "empty_reason":
                f"в загруженной части кабинета нет ни одного артикула {m}",
                "accounts_expected": accs,
                "coverage": {"loaded": int(conn.execute("SELECT COUNT(*) FROM ts_products").fetchone()[0]),
                             "cabinet": int(md0.get("articles_total") or 0)},
                "period": {"from": md0.get("period_from"), "to": md0.get("period_to")},
                "hint": "Настройки и синк → «⤓ Весь кабинет» (61 страница товаров)"}
    k = {r["metric"]: r["value"] for r in conn.execute("SELECT metric, value FROM ts_kpi")}
    md = _meta(conn)
    overview = []
    total = _mp_sums(conn, "")
    for mp in known:
        d = _mp_sums(conn, mp)
        d["marketplace"] = mp
        d["share_profit"] = (d["profit"] / total["profit"] * 100) if total["profit"] else None
        d["share_realisation"] = (d["realisation"] / total["realisation"] * 100) if total["realisation"] else None
        overview.append(d)
    overview.sort(key=lambda x: -(x["realisation"] or 0))
    detail = _mp_sums(conn, m)
    w, a = _mp_where(m)
    g = _effective_group()
    j = "LEFT JOIN map_article_group m ON m.article=p.article AND (m.account_id=p.account_id OR m.account_id=0)"

    def rows(sql, args=()):
        return [dict(r) for r in conn.execute(sql, args)]

    accounts = rows(f"""SELECT p.account_id, COALESCE(acc.name, p.account_id) AS name,
        COUNT(*) AS articles, COALESCE(SUM(p.realisation),0) AS realisation,
        COALESCE(SUM(p.profit),0) AS profit, COALESCE(SUM(p.advertising),0) AS advertising
        FROM ts_products p LEFT JOIN ts_accounts acc ON acc.id = p.account_id
        WHERE {w} GROUP BY p.account_id ORDER BY realisation DESC""", a)
    brands = rows(f"""SELECT COALESCE(NULLIF(TRIM(p.brand),''),'— без бренда —') AS name,
        COUNT(*) AS articles, COALESCE(SUM(p.realisation),0) AS realisation,
        COALESCE(SUM(p.profit),0) AS profit FROM ts_products p WHERE {w}
        GROUP BY 1 ORDER BY profit DESC LIMIT 15""", a)
    groups = rows(f"""SELECT COALESCE({g},'— не опознан —') AS name, COUNT(*) AS articles,
        COALESCE(SUM(p.realisation),0) AS realisation, COALESCE(SUM(p.profit),0) AS profit
        FROM ts_products p {j} WHERE {w} GROUP BY 1 ORDER BY profit DESC LIMIT 15""", a)
    cats = rows(f"""SELECT COALESCE(NULLIF(TRIM(p.category),''),'— без категории —') AS name,
        COUNT(*) AS articles, COALESCE(SUM(p.realisation),0) AS realisation,
        COALESCE(SUM(p.profit),0) AS profit FROM ts_products p WHERE {w}
        GROUP BY 1 ORDER BY realisation DESC LIMIT 12""", a)
    top = rows(f"""SELECT p.article, p.name, p.brand, p.marketplace, p.realisation, p.profit,
        p.advertising, p.stock_balance, {g} AS grp FROM ts_products p {j} WHERE {w}
        ORDER BY p.profit DESC LIMIT 10""", a)
    worst = rows(f"""SELECT p.article, p.name, p.brand, p.marketplace, p.realisation, p.profit,
        p.advertising, p.stock_balance, {g} AS grp FROM ts_products p {j} WHERE {w}
        ORDER BY p.profit ASC LIMIT 10""", a)
    nogroup = rows(f"""SELECT COUNT(*) AS articles, COALESCE(SUM(p.profit),0) AS profit
        FROM ts_products p {j} WHERE {w} AND {g} IS NULL""", a)[0]
    loss = rows(f"""SELECT COUNT(*) AS articles, COALESCE(SUM(p.profit),0) AS profit
        FROM ts_products p WHERE {w} AND p.profit < 0""", a)[0]
    prof = [r[0] or 0 for r in conn.execute(
        f"SELECT p.profit FROM ts_products p WHERE {w} ORDER BY p.profit DESC", a)]
    abc = M.abc(prof)
    abc_counts = {c: abc.count(c) for c in ("A", "B", "C")} if abc else {}
    structure = [{"title": t, "amount": detail[f], "share": (detail[f] / detail["realisation"] * 100)
                  if detail["realisation"] else None}
                 for t, f in [("Себестоимость", "cost_of_sales"), ("Комиссия площадки", "commission"),
                              ("Логистика", "logistics"), ("Хранение", "storage"),
                              ("Реклама", "advertising"), ("Возвраты", "returns"), ("Удержания", "refunds")]]
    return {
        "marketplace": m or "Все площадки", "known": known,
        "period": {"from": md.get("period_from"), "to": md.get("period_to")},
        "basis": "Σ по артикулам таблицы main/products — одна база на все площадки",
        "detail": detail, "overview": overview, "total": total,
        "kpi_cabinet": {"realisation": k.get("realisation"), "profit": k.get("profit")},
        "delta_kpi": {"realisation": round((total["realisation"] or 0) - (k.get("realisation") or 0), 2),
                      "profit": round((total["profit"] or 0) - (k.get("profit") or 0), 2),
                      "why": "в KPI кабинета есть начисления без привязки к артикулу; "
                             "это не ошибка разбора, а разные базы"},
        "accounts": accounts, "brands": brands, "groups": groups, "categories": cats,
        "top": top, "worst": worst, "nogroup": nogroup, "loss": loss,
        "abc": abc_counts, "structure": structure,
        "coverage": {"loaded": total["articles"], "cabinet": int(md.get("articles_total") or 0)},
    }


def api_widgets(conn, q=None):
    out = {}
    for r in conn.execute("SELECT kind,payload FROM ts_widgets ORDER BY kind,rank"):
        out.setdefault(r["kind"], []).append(json.loads(r["payload"]))
    return {"widgets": out, "kinds": sorted(out)}


def api_dict(conn, q=None):
    return {"metrics": _jall(conn, "SELECT * FROM ts_metric_dict ORDER BY slug"),
            "stock": sorted(M.STOCK_METRICS) if hasattr(M, "STOCK_METRICS") else sorted(_db.STOCK_METRICS),
            "percent": sorted(_db.PERCENT_METRICS)}


def api_state(conn, q=None):
    md = _meta(conn)
    pv = ST.public_view()
    return {
        "mode": md.get("ingest_mode"), "ingested_at": md.get("ingested_at"),
        "tables": {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
                   ("ts_facts_daily", "ts_kpi", "ts_waterfall", "ts_products", "ts_widgets",
                    "ts_readiness", "ts_metric_dict", "ts_accounts", "src_call")},
        "watermark": _jall(conn, "SELECT * FROM ts_sync_watermark"),
        "calls": _jall(conn, "SELECT * FROM src_call ORDER BY id DESC"),
        "token": pv["token"], "settings": pv["settings"],
        "raw_dir": md.get("raw_dir"), "sync": _sync_status()
    }


def api_dashboard(conn, q=None):
    _auto_daily(conn, _flt(q))
    """Свод/дашборд: срез по строкам артикулов + суточный ряд TS за выбранный период."""
    return V.dashboard(conn, _flt(q))


def api_cards(conn, q=None):
    flt = _flt(q)
    flt["account_id"] = _cab_of(conn, flt.get("account_id")) or None
    return CD.cards_view(conn, flt, int((q.get("days") or ["14"])[0]) if q else 14,
                         frm=(q.get("from") or [None])[0] if q else None,
                         to=(q.get("to") or [None])[0] if q else None)


_PORT = 8788          # текущий порт: нужен, чтобы /api/health показывал LAN-адреса
_LAN = None


def api_drill(conn, q=None):
    _auto_daily(conn, _flt(q))
    """cab_name — кабинет ВИТРИНЫ (отображаемое имя из by_cabinet); cab остаётся глобальным
    фильтром по account_id. путать их нельзя: иначе дрилл честно возвращает пусто."""
    flt = _flt(q)
    return V.drill(conn, flt, (q.get("model") or [""])[0], (q.get("cab_name") or [None])[0])


def _period(q):
    """Период для хаба данных: по умолчанию последние 7 дней (вчера включительно)."""
    q = q or {}
    to = (q.get("to") or [""])[0] or (date.today() - timedelta(days=1)).isoformat()
    frm = (q.get("from") or [""])[0] or (date.fromisoformat(to) - timedelta(days=6)).isoformat()
    return frm, to


ROUTES = {
    "/api/hub": lambda c, q=None: HUB.summary(c, *_period(q)),
    "/api/hub/registry": lambda c, q=None: HUB.registry(),
    "/api/hub/readiness": lambda c, q=None: HUB.readiness(c, live=(q.get("live") or ["0"])[0] == "1"),
    "/api/hub/series": lambda c, q=None: HUB.series(c, (q.get("source") or ["agg_day"])[0],
                                                    *_period(q), metric=(q.get("metric") or [""])[0],
                                                    account_id=(q.get("cab") or [""])[0]),
    "/api/hub/metrics": lambda c, q=None: {"metrics": HUB.metrics_of(c, (q.get("source") or ["agg_day"])[0])},
    "/api/hub/raw": lambda c, q=None: {"rows": HUB.raw_of(c, (q.get("source") or [""])[0],
                                                        int((q.get("limit") or ["5"])[0]))},
    "/api/hub/raw/data": lambda c, q=None: {"data": HUB.raw_payload(c, int((q.get("id") or ["0"])[0]))},
    "/api/hub/edits": lambda c, q=None: {"rows": HUB.overrides(c, *_period(q)),
                                       "metrics": HUB.METRICS},
    "/api/hub/value": lambda c, q=None: HUB.current_value(c, (q.get("day") or [""])[0],
                                                        (q.get("metric") or [""])[0],
                                                        article=(q.get("article") or [""])[0],
                                                        account_id=(q.get("account_id") or [""])[0]),
    "/api/hub/ozon-perf": lambda c, q=None: OP.status(c),
    "/api/health": lambda c, q=None: {"ok": True, "service": "MVD", "mode": _meta(c).get("ingest_mode"),
                                     "db": str(_db.DB_PATH), "snapshot_at": _meta(c).get("ingested_at"),
                                     "endpoints": sorted(set(ROUTES) | {
                                         "/api/fbo/xlsx", "/api/fbo/csv", "/api/kb/csv",
                                         "/api/log/download"}),
                                     "lan": _lan_cache()},
    "/api/summary": api_summary,
    "/api/products": api_products,
    "/api/widgets": api_widgets,
    "/api/dict": api_dict,
    "/api/state": api_state,
    "/api/settings": lambda c, q=None: ST.public_view(),
    "/api/sync/status": lambda c, q=None: _sync_status(),
    "/api/sync/panel": lambda c, q=None: SYNC.panel(c, *_period(q)),
    "/api/sync/plan": lambda c, q=None: SYNC.plan(
        c, *_period(q), parts=[x for x in ((q or {}).get("parts") or [""])[0].split(",") if x] or None,
        mode=((q or {}).get("mode") or ["gaps"])[0]),
    "/api/sync/progress": lambda c, q=None: SYNC.progress(),
    "/api/sync/history": lambda c, q=None: {"rows": SYNC.history(c, int(((q or {}).get("n") or ["12"])[0]))},
    "/api/sync/auto": lambda c, q=None: SYNC.auto(c),
    "/api/mapping": lambda c, q=None: api_mapping(c),
    "/api/market": lambda c, q=None: api_market(c, q),
    "/api/filters": lambda c, q=None: V.filters_view(c),
    "/api/cabinets": lambda c, q=None: {"rows": V.cabinets(c)},
    "/api/kb": lambda c, q=None: KB.search(c, (q.get("q") or [""])[0],
                                           (q.get("mp") or [""])[0], (q.get("cab") or [""])[0],
                                           int((q.get("limit") or ["400"])[0])),
    "/api/kb/stats": lambda c, q=None: KB.stats(c),
    "/api/kb/tree": lambda c, q=None: KB.model_tree(c, (q.get("model") or [""])[0]),
    "/api/dashboard": api_dashboard,
    "/api/stocks": lambda c, q=None: V.stocks(c, _flt(q), (q.get("sort") or ["stock_all"])[0],
                                              int((q.get("limit") or ["200"])[0])),
    "/api/models": lambda c, q=None: V.models(c, _flt(q), (q.get("q") or [""])[0],
                                              float((q.get("min_orders") or ["0"])[0] or 0)),
    "/api/unit": lambda c, q=None: V.unit_economics(c, _flt(q), (q.get("q") or [""])[0]),
    "/api/cards": api_cards,
    "/api/cards/status": lambda c, q=None: CD.cards_status(c),
    "/api/daily": lambda c, q=None: V.daily(c, _flt(q), (q.get("from") or [None])[0],
                                            (q.get("to") or [None])[0]),
    "/api/drill": api_drill,
    "/api/keys": lambda c, q=None: KY.public(c, rescan=str((q or {}).get("rescan", [""]))[0] in ("1", "true")),   # rescan=1 — перескать dop/.env
    "/api/registry": lambda c, q=None: dict(CD.ensure_registry(c),
                                            unverified=CD.unverified_markets(c)),
}


def _sync_status():
    try:
        import live
        return live.status()
    except Exception as e:
        return {"running": False, "error": str(e)[:200], "log": []}


# ── отгрузка ФБО / Картина / журнал ──────────────────────────────────────
def _b(q, k, default=True):
    """Булев параметр из query: «0»/«false» = выключено, остальное — как задано."""
    v = (q.get(k) or [None])[0]
    if v is None:
        return default
    return str(v).lower() in ("1", "true", "on", "yes", "да")


def _i(q, k, default=0):
    v = (q.get(k) or [None])[0]
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def api_fbo(conn, q=None):
    _q = q or {}
    _auto_sizes(conn, (_q.get("mp") or ["Ozon"])[0], (_q.get("from") or [""])[0],
                (_q.get("to") or [""])[0])
    q = q or {}
    g = lambda k, d="": (q.get(k) or [d])[0]                                        # noqa: E731
    out = FBO.plan(conn, mp=g("mp", "Ozon") or "Ozon", cab=g("cab"),
                   frm=g("from") or None, to=g("to") or None, horizon=_i(q, "horizon") or None,
                   basis="sales" if g("basis") == "sales" else "orders",
                   div5=_b(q, "div5"), step=_i(q, "step", 5) or 5,
                   keep_fbs=_b(q, "keep_fbs"), keep_min=_i(q, "keep_min", 5),
                   search=g("q"), limit=_i(q, "limit", 2000) or 2000,
                   only_deficit=_b(q, "only_deficit", True), cover_current=_b(q, "cover", True))
    out["jobs"] = JB.state()
    out["windows"] = SZ.window_used(conn)
    return out


def api_fbo_meta(conn, q=None):
    """Чем наполнять селекторы: кабинеты площадки + окна размеров + свежесть кабинета."""
    q = q or {}
    mp = (q.get("mp") or ["Ozon"])[0] or "Ozon"
    cabs = [dict(r) for r in conn.execute(
        "SELECT label, ts_name, brand, account_id FROM cab_registry WHERE marketplace=? "
        "ORDER BY label", ("Ozon" if mp == "Ozon" else mp,)).fetchall()]
    try:
        import keys as KY
        ks = [{"id": r.get("id"), "label": r.get("label"), "client_id": r.get("client_id")}
              for r in KY.public(conn)["rows"] if r.get("marketplace") in (mp, "Ozon")]
    except Exception:
        ks = []
    return {"mp": mp, "cabs": cabs, "keys": ks,
            "sizes_windows": SZ.window_used(conn), "summary": FBO.summary(conn, mp),
            "jobs": JB.state()}


def api_picture(conn, q=None):
    q = q or {}
    try:                       # недели Картины строятся из своих дней — докачиваем недостающие
        import daily as DL
        n = int((q.get("n") or ["8"])[0] or 8)
        anchor = (q.get("anchor") or [""])[0]
        if not anchor:
            r = conn.execute("SELECT MAX(day) d FROM ts_products_daily").fetchone()
            anchor = (r["d"] if r and r["d"] else None)
        if anchor:
            from datetime import date as _d, timedelta as _td
            frm = (_d.fromisoformat(anchor) - _td(days=7 * n - 1)).isoformat()
            _auto_daily(conn, {"frm": frm, "to": anchor})
    except Exception:                                              # noqa: BLE001
        pass
    g = lambda k, d="": (q.get(k) or [d])[0]                                        # noqa: E731
    out = PIC.matrix(conn, mp=g("mp", "Ozon") or "Ozon", cab=g("cab"),
                     n=max(2, min(26, _i(q, "n", 8))), anchor=g("anchor"),
                     search=g("q"), sort=g("sort", "orders"))
    out["jobs"] = JB.state()
    out["notes"] = [dict(r) for r in conn.execute(
        "SELECT * FROM article_note WHERE mp=?", (out["mp"],)).fetchall()]
    return out


def api_log(conn, q=None):
    q = q or {}
    return {"files": LOG.files(), "summary": LOG.summarize(hours=_i(q, "hours", 24)),
            "events": LOG.tail(_i(q, "n", 200), (q.get("lvl") or [""])[0],
                               (q.get("area") or [""])[0])["events"]}


class Handler(BaseHTTPRequestHandler):
    server_version = "MVD/0.1"

    def log_message(self, fmt, *a):            # коротко и всегда обрезано (правило №2)
        sys.stderr.write("%s %s\n" % (self.path.split("?")[0], fmt % a))

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/log":
            return self._send(200, LOG.tail(int((q.get("n") or ["300"])[0]),
                                            (q.get("lvl") or [""])[0],
                                            (q.get("area") or [""])[0],
                                            (q.get("day") or [""])[0]) | {"summary": LOG.summarize()})
        if u.path == "/api/log/download":
            day = (q.get("day") or [""])[0]
            txt = LOG.as_text(day).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Disposition",
                             f'attachment; filename="mvd-log-{day or "today"}.txt"')
            self.send_header("Content-Length", str(len(txt)))
            self.end_headers()
            return self.wfile.write(txt)
        if u.path == "/api/sync/log":
            conn = connect()
            try:
                txt = SYNC.log_text(conn, hours=int((q.get("hours") or ["48"])[0]),
                                    runs=int((q.get("runs") or ["15"])[0])).encode("utf-8")
            finally:
                conn.close()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Disposition",
                             'attachment; filename="mvd-sync-log-' + xlsx.stamp() + '.txt"')
            self.send_header("Content-Length", str(len(txt)))
            self.end_headers()
            return self.wfile.write(txt)
        if u.path == "/api/kb/csv":
            g = lambda k, d="": (q.get(k) or [d])[0]                                # noqa: E731
            conn = connect()
            data = KB.csv_bytes(KB.search(conn, g("q"), g("mp"), g("cab"), 5000)["rows"])
            conn.close()
            LOG.info("kb", f"CSV базы знаний: {len(data)} байт")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="MVD-baza-znanij-GTIN-'
                           + xlsx.stamp() + '.csv"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if u.path == "/api/fbo/csv":
            try:
                g = lambda k, d="": (q.get(k) or [d])[0]                            # noqa: E731
                conn = connect()
                data = FBO.export_csv(conn, {
                    "mp": g("mp", "Ozon") or "Ozon", "cab": g("cab"), "frm": g("from") or None,
                    "to": g("to") or None, "horizon": _i(q, "horizon") or None,
                    "basis": "sales" if g("basis") == "sales" else "orders",
                    "div5": _b(q, "div5"), "step": _i(q, "step", 5) or 5,
                    "keep_fbs": _b(q, "keep_fbs"), "keep_min": _i(q, "keep_min", 5),
                    "search": g("q"), "limit": _i(q, "limit", 2000) or 2000,
                    "only_deficit": _b(q, "only_deficit", True), "cover_current": _b(q, "cover", True)})
                conn.close()
                LOG.info("fbo", f"CSV выгружен: {len(data)} байт", mp=g("mp", "Ozon"), cab=g("cab"))
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="MVD-otgruzka-FBO-'
                               + xlsx.stamp() + '.csv"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            except Exception as e:                                              # noqa: BLE001
                LOG.error("fbo", "CSV не собрался", exc=e)
                return self._err(e)
        if u.path == "/api/fbo/xlsx":
            try:
                g = lambda k, d="": (q.get(k) or [d])[0]                            # noqa: E731
                conn = connect()
                data = FBO.export_xlsx(conn, {
                    "mp": g("mp", "Ozon") or "Ozon", "cab": g("cab"), "frm": g("from") or None,
                    "to": g("to") or None, "horizon": _i(q, "horizon") or None,
                    "basis": "sales" if g("basis") == "sales" else "orders",
                    "div5": _b(q, "div5"), "step": _i(q, "step", 5) or 5,
                    "keep_fbs": _b(q, "keep_fbs"), "keep_min": _i(q, "keep_min", 5),
                    "search": g("q"), "limit": _i(q, "limit", 2000) or 2000,
                    "only_deficit": _b(q, "only_deficit", True), "cover_current": _b(q, "cover", True)})
                conn.close()
                LOG.info("fbo", f"Excel выгружен: {len(data)} байт", mp=g("mp", "Ozon"), cab=g("cab"))
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument."
                               "spreadsheetml.sheet")
                self.send_header("Content-Disposition", 'attachment; filename="MVD-otgruzka-FBO-'
                               + xlsx.stamp() + '.xlsx"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            except Exception as e:
                LOG.error("fbo", "не собрал Excel", exc=e)
                return self._send(500, {"error": type(e).__name__, "detail": str(e)[:300]})
        if u.path == "/oauth/ozon/callback":
            try:
                conn = connect()
                try:
                    out = oauth_callback(conn, q)
                finally:
                    conn.close()
                return self._send(200, out["html"].encode(), "text/html; charset=utf-8")
            except Exception as e:                                  # noqa: BLE001
                LOG.error("oauth", "callback упал", exc=e)
                return self._send(500, "<h1>MVD: ошибка приёма OAuth</h1>".encode("utf-8"),
                                  "text/html; charset=utf-8")
        if u.path in ROUTES:
            t0 = time.time()
            try:
                conn = connect()
                try:
                    self._send(200, ROUTES[u.path](conn, q))
                finally:
                    conn.close()
            except Exception as e:                                  # показываем ошибку, а не пустой экран
                LOG.error("api", f"{u.path} упал", exc=e, query={k: v[0] for k, v in q.items() if v})
                self._send(500, {"error": type(e).__name__, "detail": str(e)[:400]})
                return
            ms = round((time.time() - t0) * 1000)
            if ms > 1500:
                LOG.warn("api", f"{u.path} отвечал {ms} мс", query={k: v[0] for k, v in q.items() if v})
            return
        if u.path == "/":
            return self._static("index.html")
        rel = u.path.lstrip("/")
        if rel.startswith("static/"):            # /static/x → app/static/x (префикс не удваиваем)
            rel = rel[len("static/"):]
        return self._static(rel)

    def _client_log(self):
        """Фронт присылает сюда свои ошибки и важные действия — иначе «страница упала»
        выглядит как «ничего не произошло»."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            return self._send(400, {"error": "ожидался JSON"})
        LOG.log(str(b.get("level") or "warn").lower() if str(b.get("level")).lower() in
                ("info", "warn", "error") else "warn",
                "browser", b.get("msg") or "событие фронта",
                page=b.get("page") or "", where=b.get("where") or "", detail=str(b.get("detail") or "")[:800])
        return self._send(200, {"ok": True})

    def do_POST(self):
        u = urlparse(self.path)
        t0 = time.time()
        if u.path == "/api/log":
            return self._client_log()
        try:
            self._do_post(u)
        except Exception as e:
            LOG.error("api", f"POST {u.path} упал", exc=e)
            try:
                self._send(500, {"error": type(e).__name__, "detail": str(e)[:400]})
            except OSError:
                pass
        else:
            LOG.info("api", f"POST {u.path} · {round((time.time() - t0) * 1000)} мс")

    def _do_post(self, u):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            patch = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except json.JSONDecodeError:
            return self._send(400, {"error": "ожидался JSON в теле запроса"})
        if u.path == "/api/settings":
            try:
                ST.save(patch)
                return self._send(200, ST.public_view())
            except Exception as e:
                return self._send(400, {"error": type(e).__name__, "detail": str(e)[:300]})
        if u.path == "/api/mapping":
            conn = connect()
            try:
                return self._send(200, set_mapping(conn, patch))
            except Exception as e:
                return self._send(400, {"error": type(e).__name__, "detail": str(e)[:300]})
            finally:
                conn.close()
        if u.path == "/api/hub/pull":
            src = str(patch.get("source") or "")
            frm, to = patch.get("from") or _period({})[0], patch.get("to") or _period({})[1]
            if src not in HUB.BY_KEY:
                return self._send(400, {"error": f"неизвестный источник {src}"})
            return self._send(200, JB.start("hub:" + src, HUB.pull, src, frm, to,
                                            label=f"докачка «{HUB.BY_KEY[src]['title']}» {frm}…{to}"))
        if u.path == "/api/hub/pull-all":
            frm, to = _period({"from": [patch.get("from") or ""], "to": [patch.get("to") or ""]})
            srcs = patch.get("sources") or None
            return self._send(200, JB.start("hub:all", HUB.pull_all, frm, to, srcs,
                                            label=f"докачка всего за {frm}…{to}"))
        if u.path == "/api/hub/override":
            conn = connect()
            try:
                return self._send(200, HUB.set_override(conn, str(patch.get("day") or ""),
                                                        str(patch.get("metric") or ""),
                                                        patch.get("value"),
                                                        article=str(patch.get("article") or ""),
                                                        account_id=str(patch.get("account_id") or ""),
                                                        note=str(patch.get("note") or "")))
            finally:
                conn.close()
        if u.path == "/api/hub/override/delete":
            conn = connect()
            try:
                return self._send(200, HUB.clear_override(conn, str(patch.get("day") or ""),
                                                          str(patch.get("metric") or ""),
                                                          article=str(patch.get("article") or ""),
                                                          account_id=str(patch.get("account_id") or "")))
            finally:
                conn.close()
        if u.path == "/api/hub/ozon-perf":
            conn = connect()
            try:
                return self._send(200, OP.set_perf_client_id(conn, int(patch.get("id") or 0),
                                                             str(patch.get("perf_client_id") or ""),
                                                             secret=str(patch.get("perf_secret") or "")))
            finally:
                conn.close()
        if u.path == "/api/hub/ozon-perf/check":
            conn = connect()
            try:
                out = []
                for rec in OP.cabinets(conn):
                    if patch.get("id") and int(patch["id"]) != rec["id"]:
                        continue
                    full = dict(conn.execute("SELECT * FROM cab_keys WHERE id=?", (rec["id"],)).fetchone())
                    tk, err = OP.token(conn, full)
                    out.append({"id": rec["id"], "cab": rec["label"], "ok": bool(tk),
                                "error": err, "campaigns": len(OP.campaigns(conn, full)[0]) if tk else 0})
                return self._send(200, {"ok": all(x["ok"] for x in out) if out else False, "rows": out})
            finally:
                conn.close()
        if u.path == "/api/cards/sync":
            return self._send(200, CD.start_sync(days=int(patch.get("days") or 14),
                                                 frm=patch.get("from"), to=patch.get("to"),
                                                 mps=patch.get("mps")))
        if u.path == "/api/keys/save":
            conn = connect()
            try:
                return self._send(200, KY.save(conn, patch))
            finally:
                conn.close()
        if u.path == "/api/keys/check":
            conn = connect()
            try:
                return self._send(200, KY.check(conn, patch.get("id")))
            finally:
                conn.close()
        if u.path == "/api/keys/delete":
            conn = connect()
            try:
                if patch.get("id") in (None, ""):
                    return self._send(200, {"ok": False, "error": "нужен id записи"})
                return self._send(200, {"ok": KY.remove(conn, patch.get("id")), "id": int(patch["id"])})
            finally:
                conn.close()
        if u.path.startswith("/api/ozon-oauth"):
            # своё соединение на каждую ветку: раньше conn здесь не создавался вовсе
            # и первый же клик отдавал UnboundLocalError
            conn = connect()
            try:
                if u.path == "/api/ozon-oauth":
                    return self._send(200, {"ok": True, "data": api_oauth_set(conn, patch)})
                if u.path == "/api/ozon-oauth/link":
                    return self._send(200, {"ok": True, "data": api_oauth_link(conn, patch)})
                if u.path == "/api/ozon-oauth/check":
                    return self._send(200, {"ok": True, "data": api_oauth_check(conn, patch)})
                if u.path == "/api/ozon-oauth/exchange":
                    import oauth as OV
                    return self._send(200, {"ok": True, "data": OV.exchange(
                        conn, str(patch.get("code") or ""), str(patch.get("state") or ""),
                        str(patch.get("label") or ""))})
                if u.path == "/api/ozon-oauth/forget":
                    return self._send(200, {"ok": True, "data": api_oauth_forget(conn, patch)})
            finally:
                conn.close()
        if u.path == "/api/daily/load":
            import live
            return self._send(200, live.pull_daily(patch.get("from"), patch.get("to")))
        if u.path == "/api/period/load":
            import live
            frm, to = patch.get("from"), patch.get("to")
            r = live.sync(cfg={"frm": frm, "to": to} if frm and to else None, force=True,
                          keep_window=bool(frm and to), pages=patch.get("pages"),
                          only=(patch.get("only") or None))
            r["window"] = [frm, to]
            return self._send(200, r)
        if u.path == "/api/daily/ensure":
            import daily as DL
            frm = patch.get("from") or ""
            to = patch.get("to") or ""
            return self._send(200, JB.start("daily", DL.pull_range, frm=frm, to=to,
                                            force=bool(patch.get("force")),
                                            label=f"подневная база {frm}…{to}"))
        if u.path == "/api/fbo/sizes":
            def job_sizes(conn, mp=patch.get("mp") or "Ozon", frm=patch.get("from") or "",
                          to=patch.get("to") or "", limit=int(patch.get("limit") or 0)):
                out = SZ.pull(conn, frm=frm, to=to, mp=mp, limit=limit)
                try:          # свои склады — украшение, отказ не ломает выгрузку размеров
                    out["warehouses"] = SZ.pull_warehouses(conn, frm=frm, to=to)
                except Exception:                                             # noqa: BLE001
                    pass
                return out
            return self._send(200, JB.start("sizes", job_sizes, label="размеры из TrueStats"))

        if u.path == "/api/kb/harvest":
            return self._send(200, JB.start("kb", KB.auto, label="база знаний по штрихкодам"))
        if u.path == "/api/kb/pull":
            def job_kb(conn):
                out = KB.pull_wb(conn)
                conn.close()
                return out
            return self._send(200, JB.start("kb", job_kb, label="штрихкоды WB из кабинета"))
        if u.path == "/api/fbo/cabinet":
            def job_cab(conn, mp=patch.get("mp") or "Ozon", cab=patch.get("cab") or "",
                        with_products=bool(patch.get("products", True))):
                out = FBO.pull_cabinet(conn, mp=mp, cab=cab, with_products=with_products)
                try:
                    KB.harvest(conn)          # база знаний обновляется сама, без кнопки
                except Exception:                                              # noqa: BLE001
                    pass
                conn.close()
                return out
            return self._send(200, JB.start("cabinet", job_cab, label="штрихкоды и склады из кабинета"))
        if u.path == "/api/picture/build":
            return self._send(200, JB.start("picture", PIC.build, mp=patch.get("mp") or "Ozon",
                                            cab=patch.get("cab") or "", n=int(patch.get("n") or 8),
                                            anchor=patch.get("anchor") or "",
                                            label=f"недели Картины ({patch.get('n') or 8})"))
        if u.path == "/api/picture/note":
            mp = patch.get("mp") or "Ozon"
            model = (patch.get("model") or "").strip()
            if not model:
                return self._send(200, {"ok": False, "error": "нужен артикул (модель/цвет)"})
            conn = connect()
            try:
                conn.execute("""INSERT INTO article_note(mp,model,note,launch_date,updated_at)
                                VALUES(?,?,?,?,?) ON CONFLICT(mp,model) DO UPDATE SET
                                note=excluded.note, launch_date=excluded.launch_date,
                                updated_at=excluded.updated_at""",
                             (mp, model.lower(), str(patch.get("note") or "")[:120],
                              str(patch.get("launch") or "")[:10],
                              datetime.now(timezone.utc).isoformat(timespec="seconds")))
                conn.commit()
            finally:
                conn.close()
            LOG.info("picture", f"пометка сохранена: {mp} · {model}", note=patch.get("note") or "")
            return self._send(200, {"ok": True, "model": model})
        if u.path == "/api/jobs":
            return self._send(200, JB.state(patch.get("key") or ""))
        if u.path == "/api/registry/verify":
            conn = connect()
            try:
                return self._send(200, {"wb": CD.verify_wb(conn=conn), "registry": CD.registry(conn)})
            finally:
                conn.close()
        if u.path == "/api/sync/run":
            frm, to = _period({"from": [patch.get("from") or ""], "to": [patch.get("to") or ""]})
            parts = patch.get("parts") or SYNC.DEFAULT_PARTS
            mode = str(patch.get("mode") or "gaps")
            return self._send(200, JB.start("sync", SYNC.run, frm, to, parts, mode,
                                            label=f"загрузка {frm}…{to}",
                                            trigger=str(patch.get("trigger") or "кнопка")))
        if u.path == "/api/sync/auto":
            conn = connect()
            try:
                return self._send(200, SYNC.set_auto(conn, patch))
            finally:
                conn.close()
        if u.path == "/api/sync":
            import live
            return self._send(200, live.sync(force=bool(patch.get("force"))))
        if u.path == "/api/sync/status":
            import live
            return self._send(200, live.status())
        LOG.warn("api", "неизвестный POST", path=u.path)
        return self._send(404, {"error": "неизвестный POST", "path": u.path})

    def _static(self, rel):
        p = (STATIC / rel).resolve()
        if not str(p).startswith(str(STATIC.resolve())) or not p.is_file():
            return self._send(404, b'<h1>404</h1>', "text/html; charset=utf-8")
        self._send(200, p.read_bytes(), MIME.get(p.suffix, "application/octet-stream"))


def _flt(q):
    """Фильтры срезов: площадка / кабинет / бренд / поиск / период. Пустое = не фильтровать."""
    q = q or {}
    return {"marketplace": (q.get("mp") or [""])[0] or None,
            "account_id": (q.get("cab") or [""])[0] or None,
            "brand": (q.get("brand") or [""])[0] or None,
            "q": (q.get("q") or [""])[0] or "",
            "frm": (q.get("from") or [""])[0] or None,
            "to": (q.get("to") or [""])[0] or None}


def _cab_of(conn, ts_account):
    """TS-аккаунт → account_id в cab_funnel (для Ozon это client_id). Без магии: по реестру
    и по известным парам, иначе фильтр не применяется."""
    if not ts_account:
        return None
    for slug, cid, acc, _b in CD.OZON_CABINETS:          # Ozon: TS-аккаунт ↔ client_id кабинета
        if str(acc) == str(ts_account):
            return cid
    return str(ts_account)





# ══ ПОДНЕВНАЯ БАЗА ════════════════════════════════════════════════════════════
_AUTO_TRIED = {}          # (frm,to) → время последней автодокачки: не дёргаем TS по кругу


def _auto_daily(conn, flt):
    """Автодокачка периода: выбрал даты — недостающие дни качаются сами, без кнопок."""
    try:
        import daily as DL
        frm, to = flt.get("frm"), flt.get("to")
        if not frm or not to:
            return None
        cov = DL.coverage(conn, frm, to)
        if cov["full"] or JB.state("daily").get("running"):
            return cov
        key = (frm, to)
        last = _AUTO_TRIED.get(key, 0)
        if time.time() - last < 600:            # уже пробовали это окно недавно — не спамим
            return cov
        _AUTO_TRIED[key] = time.time()
        JB.start("daily", DL.pull_range, frm=frm, to=to,
                 label=f"подневная докачка {frm}…{to}")
        return cov
    except Exception:                                              # noqa: BLE001
        return None



def _auto_sizes(conn, mp, frm, to):
    """ФБО считает по размерным строкам: если точного окна нет — качаем его сами."""
    try:
        if not frm or not to:
            return
        pw = SZ.pick_window(conn, mp, frm, to)
        if pw.get("exact") or JB.state("sizes").get("running"):
            return
        key = ("sizes", mp, frm, to)
        if time.time() - _AUTO_TRIED.get(key, 0) < 900:
            return
        _AUTO_TRIED[key] = time.time()
        JB.start("sizes", SZ.pull, mp=mp, frm=frm, to=to, label=f"размеры TS {frm}…{to}")
    except Exception:                                              # noqa: BLE001
        pass


def api_oauth_status(conn, q=None):
    import oauth as OV
    return OV.status(conn)


def api_oauth_set(conn, body):
    import oauth as OV
    return OV.set_cfg(conn, **{k: v for k, v in (body or {}).items()
                               if k in OV.CFG_KEYS})


def api_oauth_link(conn, body):
    import oauth as OV
    url, err = OV.authorize_url(conn, str((body or {}).get("label") or ""))
    return {"ok": not err, "url": url, "error": err,
            "redirect": OV.cfg(conn)["redirect_uri"]}


def api_oauth_check(conn, body):
    """Тест доступа: просим у Seller API самое дешёвое — данные о компании."""
    import oauth as OV
    st, b = OV.seller_call(conn, "/v1/seller-info", {})
    name = ""
    if isinstance(b, dict):
        name = str((b.get("result") or {}).get("company") or b.get("name") or "")[:80]
    return {"ok": st == 200, "status": st, "company": name,
            "error": "" if st == 200 else str(b)[:220]}


def api_oauth_forget(conn, body):
    import oauth as OV
    OV.forget(conn, str((body or {}).get("cid") or ""))
    return {"ok": True}


OAUTH_PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"><title>MVD / Ozon OAuth</title><style>'
    'body{font:16px/1.6 system-ui,sans-serif;background:#0f1115;color:#e8ecf3;display:flex;'
    'align-items:center;justify-content:center;height:100vh;margin:0;padding:20px}'
    '.b{max-width:660px;padding:28px 32px;border-radius:14px;background:#171b22;border:1px solid %s}'
    'h1{font-size:20px;margin:0 0 10px}p{margin:8px 0;color:#aab4c4}'
    'b{color:#e8ecf3}</style></head><body><div class="b"><h1>%s %s</h1>'
    '<p>%s</p><p>Вкладку можно закрыть. Статус доступа — на странице «Данные».</p>'
    '</div></body></html>')


def oauth_callback(conn, q=None):
    """Куда Ozon возвращает продавца с code=. Меняем код на токен и показываем результат."""
    import oauth as OV
    q = q or {}
    code = (q.get("code") or [""])[0]
    state = (q.get("state") or [""])[0]
    err = (q.get("error") or [""])[0]
    if err:
        res = {"ok": False, "error": f"Ozon отказал: {err} {state}".strip()}
    else:
        res = OV.exchange(conn, code, state)
    ok = bool(res.get("ok"))
    if ok:
        what = ("Доступ получен. Кабинет: <b>%s</b> · права: <b>%s</b> · refresh-токен: <b>%s</b>"
                % (res.get("company") or res.get("cid") or "—", res.get("scope") or "—",
                   "есть" if res.get("has_refresh") else "нет"))
    else:
        what = "Не получилось: <b>%s</b>" % (res.get("error") or "Ozon не вернул код")
    html = OAUTH_PAGE % ("#2f7d5b" if ok else "#8a3b3b",
                         "✅" if ok else "⚠️", "MVD и Ozon", what)
    return {"html": html, "ok": ok}


_COV_CACHE: dict = {}


def api_coverage_grid(conn, q=None):
    """Данные для календаря периода: по каждому дню — загружено ли, сколько строк, были ли ошибки.

    Отвечает на вопрос «что у меня уже есть»: зелёный = лежат подневные строки TS,
    жёлтый = день качался с ошибкой/пустой, серый = дня нет вовсе, тусклый = будущее.
    """
    from datetime import date as _dt, timedelta as _td
    import daily as DL
    today = _dt.today()
    to = ((q or {}).get("to") or [today.isoformat()])[0]
    frm = ((q or {}).get("from") or [(today - _td(days=119)).isoformat()])[0]
    have = DL.have_days(conn)
    st = {}
    try:
        for r in conn.execute("SELECT day, rows, calls, ok, note, pulled_at FROM ts_daily_state"):
            st[r["day"]] = dict(r)
    except Exception:                                              # noqa: BLE001
        pass
    days = []
    d = _dt.fromisoformat(frm)
    z = _dt.fromisoformat(to)
    while d <= z and len(days) < 400:
        k = d.isoformat()
        s = st.get(k) or {}
        rows = int(s.get("rows") or have.get(k) or 0)
        days.append({"d": k, "rows": rows,
                     "ok": bool(s.get("ok", 1)) if s else rows > 0,
                     "note": str(s.get("note") or "")[:120],
                     "pulled": str(s.get("pulled_at") or "")[11:16],
                     "future": d > today - _td(days=1)})
        d += _td(days=1)
    span = [min(have), max(have)] if have else [None, None]
    src = []
    if (q or {}).get("sources"):
        # 12 запросов по матрице — на слабом ПК это секунды, поэтому помним минуту
        key = (frm, to)
        hit = _COV_CACHE.get(key)
        if hit and time.time() - hit[0] < 60:
            return dict(hit[1])
        try:
            import hub as H
            for s in H.coverage(conn, frm, to)["sources"]:
                src.append({"key": s["key"], "title": s["title"], "kind": s["kind"],
                            "rows": s.get("rows", 0), "have": s.get("have", 0),
                            "missing": (s.get("missing") or [])[:120],
                            "pulled_at": str(s.get("pulled_at") or "")[:16],
                            "state": (s.get("state") or {}).get("ok") if s.get("state") else None})
        except Exception as e:                                     # noqa: BLE001
            src = [{"key": "error", "title": f"покрытие не посчиталось: {type(e).__name__}",
                    "kind": "daily", "rows": 0, "have": 0, "missing": [], "pulled_at": "", "state": 0}]

    got = [x for x in days if x["rows"] and not x["future"]]
    bad = [x for x in days if x["rows"] and x["ok"] is False]
    out = {"frm": frm, "to": to, "days": days, "span": span, "sources": src,
           "summary": {"asked": len(days), "have": len(got),
                       "empty": len([x for x in days if not x["future"]]) - len(got),
                       "errors": len(bad), "rows": sum(x["rows"] for x in days)}}
    if (q or {}).get("sources"):
        _COV_CACHE[key] = (time.time(), out)
    return out


def api_daily_coverage(conn, q=None):
    import daily as DL
    flt = _flt(q)
    frm = flt.get("frm") or (date.today() - timedelta(days=30)).isoformat()
    to = flt.get("to") or (date.today() - timedelta(days=1)).isoformat()
    cov = DL.coverage(conn, frm, to)
    cov["job"] = JB.state("daily")
    cov["state"] = DL.status()
    return cov


def api_daily_series(conn, q=None):
    import daily as DL
    flt = _flt(q)
    rows = DL.day_series(conn, flt)
    return {"rows": rows, "window": [flt.get("frm"), flt.get("to")],
            "coverage": DL.coverage(conn, flt.get("frm") or "", flt.get("to") or "")}


def api_daily_month(conn, q=None):
    import daily as DL
    month = ((q or {}).get("month") or [date.today().strftime("%Y-%m")])[0]
    return DL.month_closing(conn, month)


ROUTES.update({
    "/api/ozon-oauth": api_oauth_status,
    "/api/coverage": api_coverage_grid,
    "/api/daily/coverage": api_daily_coverage,
    "/api/daily/series": api_daily_series,
    "/api/daily/month": api_daily_month,
})

ROUTES.update({
    "/api/fbo": api_fbo,
    "/api/fbo/meta": api_fbo_meta,
    "/api/picture": api_picture,
    "/api/log": api_log,
    "/api/jobs": lambda c, q=None: JB.state((q or {}).get("key", [""])[0]),
})


def api_mapping(conn, q=None):
    groups = [r[0] for r in conn.execute(
        "SELECT DISTINCT group_name FROM ts_products WHERE TRIM(COALESCE(group_name,'')) <> '' "
        "UNION SELECT DISTINCT group_name FROM map_article_group ORDER BY 1")]
    return {"groups": groups, "rows": _jall(conn, "SELECT * FROM map_article_group ORDER BY updated_at DESC")}


def set_mapping(conn, body):
    art = str(body.get("article") or "").strip()
    if not art:
        return {"ok": False, "error": "нужен article"}
    acc = int(body.get("account_id") or 0)
    grp = str(body.get("group_name") or "").strip()
    if grp:
        conn.execute("INSERT INTO map_article_group(article,account_id,group_name,note,updated_at) "
                     "VALUES(?,?,?,?,?) ON CONFLICT(article,account_id) DO UPDATE SET "
                     "group_name=excluded.group_name, note=excluded.note, updated_at=excluded.updated_at",
                     (art, acc, grp, body.get("note"), _now()))
    else:
        conn.execute("DELETE FROM map_article_group WHERE article=? AND account_id=?", (art, acc))
    conn.commit()
    return {"ok": True, "article": art, "group_name": grp or None, "rows": conn.execute(
        "SELECT COUNT(*) FROM map_article_group").fetchone()[0]}


def pick_source():
    """Если есть живой снап — работаем на нём, иначе на архиве из поставки (но не на пустоте)."""
    live_dir = _db.ROOT / "data" / "raw" / "live"
    if (live_dir / "05_main_stats.json").exists():
        try:
            import ingest
            ingest.set_source(live_dir)
            return str(live_dir)
        except Exception:
            pass
    return None



def lan_urls(port: int) -> list:
    """Ссылки для локальной сети: сервер и так слушает 0.0.0.0, пользователю надо просто
    знать адрес своего ПК. 127.0.0.1 первым — «точно откроется здесь»."""
    out = [f"http://localhost:{port}"]
    ips = set()
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception as e:
        LOG.warn("server", f"не удалось определить адрес сети: {e}")
    for ip in sorted(ips):
        u = f"http://{ip}:{port}"
        if u not in out:
            out.append(u)
    return out


def _lan_cache() -> list:
    """LAN-адреса для /api/health (считаем один раз — dns/сокет в обработчике ни к чему)."""
    global _LAN
    if _LAN is None:
        try:
            _LAN = lan_urls(_PORT)
        except Exception:                                        # noqa: BLE001
            _LAN = [f"http://localhost:{_PORT}"]
    return _LAN


def main(port: int = 8788, sync: bool = True):
    global _PORT
    _PORT = port
    conn = connect()          # раньше conn брался ниже по коду → UnboundLocalError,
    src = pick_source()       # и стартовая сборка базы знаний молча не запускалась
    if src:
        print(f"источник данных: {src}")
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    if sync:                   # ежедневная подкачка: вчера + два дня до него (начисления с лагом)
        try:
            import daily as DL
            from datetime import date as _d, timedelta as _td
            _to = (_d.today() - _td(days=1)).isoformat()
            _frm = (_d.today() - _td(days=3)).isoformat()
            JB.start("daily", DL.pull_range, frm=_frm, to=_to, label="ежедневная подкачка")
        except Exception as e:                                      # noqa: BLE001
            LOG.warn("daily", "стартовая подкачка не запустилась", error=str(e)[:120])
    else:
        LOG.info("daily", "стартовые выгрузки отключены флагом --no-sync")
    try:                       # автодокачка по таймеру: дыры не копятся, пока страница закрыта
        SYNC.ensure(conn)
        a = SYNC.auto(conn)
        if sync:
            SYNC.start_scheduler()
        else:
            LOG.info("sync", "планировщик автодокачки отключён флагом --no-sync")
        print(f"   автодокачка: {'вкл' if a['on'] and sync else 'выкл'} · каждые {a['every_h']} ч · "
              f"последние {a['days_back']} дн", flush=True)
    except Exception as e:                                          # noqa: BLE001
        LOG.warn("sync", "планировщик автодокачки не стартовал", error=str(e)[:120])
    try:
        # база знаний по GTIN: если её ещё нет — собираем из того, что уже лежит локально
        if not conn.execute("SELECT COUNT(*) n FROM kb_gtin").fetchone()["n"]:
            JB.start("kb", KB.auto, label="база знаний по штрихкодам")
    except Exception as e:                                          # noqa: BLE001
        LOG.warn("kb", "база знаний не стартовала", error=str(e)[:120])
    md = _meta(conn)
    mode = {"live": "живой API TrueStats", "raw_probe": "архивный снап TrueStats"}.get(
        md.get("ingest_mode"), md.get("ingest_mode") or "нет данных")
    n = conn.execute("SELECT COUNT(*) FROM ts_products").fetchone()[0]
    conn.close()
    LOG.rotate()
    addrs = lan_urls(port)
    LOG.info("server", f"MVD поднят на порту {port}", mode=mode, articles=n, urls=addrs)
    print(f"MVD готов · режим: {mode} · артикулов в БД: {n} из {md.get('articles_total', '?')}", flush=True)
    print("   открой на этом ПК:      " + (addrs[0] if addrs else f"http://localhost:{port}"), flush=True)
    for a in addrs[1:]:
        print("   с телефона/другого:   " + a + "   ( firewall: разрешить порт " + str(port) + " )", flush=True)
    print("   журнал: data/logs/mvd-<дата>.jsonl (страница «Журнал» → «скачать журнал»)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        LOG.info("server", f"остановка на порту {port}")
        raise


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8788)
