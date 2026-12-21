# -*- coding: utf-8 -*-
"""NEXORA v3.0 — УПРАВЛЕНЧЕСКИЙ КОНТУР.

Сводит все площадки в одну картину для собственника: выручка, удержания,
себестоимость, прибыль, остатки (включая «в пути»), покрытие данных.

Принципы:
  * Каждый источник помечен: ozon=начисления, wb=отчёт реализации, ym=реализация+услуги.
  * Если контур не загружен — не ноль, а null и статус «нет данных».
  * Опт/1С подключается отдельным блоком и НЕ смешивается с МП, пока нет
    разреза по контрагентам (решение пользователя: пока только маркетплейсы).
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

import wb_finance
import ym_finance

SCHEMA = """
CREATE TABLE IF NOT EXISTS mgmt_settings(
    id INTEGER PRIMARY KEY CHECK(id=1),
    tax_rate REAL DEFAULT 0.06,
    fixed_costs REAL DEFAULT 0.0,
    include_wholesale INTEGER DEFAULT 0,
    target_margin REAL DEFAULT 0.25,
    updated_at TEXT);
INSERT OR IGNORE INTO mgmt_settings(id,tax_rate,fixed_costs,include_wholesale,target_margin)
    VALUES(1,0.06,0.0,0,0.25);

CREATE TABLE IF NOT EXISTS mgmt_other_income(
    id INTEGER PRIMARY KEY AUTOINCREMENT, period TEXT, channel TEXT,
    title TEXT, amount REAL, note TEXT, created_at TEXT);
"""


_SCHEMA_DONE = set()


def ensure_schema(conn):
    """DDL выполняется один раз на файл БД, а не на каждый запрос.

    Раньше каждое открытие вкладки шло через CREATE TABLE и брало блокировку
    записи. Во время синхронизации это давало «database is locked» и пустые
    страницы. Схема идемпотентна — достаточно один раза за процесс.
    """
    key = _db_key(conn)
    if key is not None and key in _SCHEMA_DONE:
        return
    _ensure_schema_impl(conn)
    if key is not None:
        _SCHEMA_DONE.add(key)


def _db_key(conn):
    """Ключ кэша — путь к файлу БД. Для in-memory возвращаем None: такая БД
    живёт внутри одного соединения, кэшировать её нельзя (id соединения
    переиспользуется после сборки мусора, и новая БД получила бы чужую
    «готовую» схему). В памяти DDL дешёвый — выполняем каждый раз."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        return row[2] or None
    except Exception:
        return None


def _ensure_schema_impl(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def model_costs(conn) -> dict:
    """Единая себестоимость модели с учётом коммерческого коэффициента."""
    try:
        cs = conn.execute("SELECT workshop_cost, commercial_coef FROM cost_settings WHERE id=1").fetchone()
        base = float(cs[0] or 0) if cs else 0.0
        coef = float(cs[1] or 1.0) if cs else 1.0
    except Exception:
        base, coef = 0.0, 1.0
    out = {}
    try:
        for r in conn.execute("SELECT model, workshop_cost, coef FROM model_costs"):
            wc = float(r[1] or 0) or base
            k = float(r[2] or 0) or coef
            out[r[0]] = round(max(wc * k, 0.0), 2)
    except Exception:
        pass
    return out


def _ozon_block(conn, ids, date_from, date_to, costs):
    """Ozon: начисления finance_events по дате начисления (контур TrueStats)."""
    if not ids:
        return None
    marks = ",".join("?" * len(ids))
    row = conn.execute(
        f"SELECT COALESCE(SUM(CASE WHEN event='sale' THEN realiz ELSE 0 END),0) revenue,"
        f" COALESCE(SUM(CASE WHEN event='sale' THEN amount ELSE 0 END),0) sale_amount,"
        f" COALESCE(SUM(amount),0) payout,"
        f" COALESCE(SUM(CASE WHEN event='sale' THEN qty ELSE 0 END),0) qty"
        f" FROM finance_events WHERE cabinet_id IN ({marks}) AND date BETWEEN ? AND ?",
        ids + [date_from, date_to]).fetchone()
    revenue = float(row[0] or 0)
    payout = float(row[2] or 0)
    qty = int(row[3] or 0)
    if not revenue and not payout:
        return {"status": "no_data", "revenue": None, "payout": None, "qty": None,
                "cogs": None, "profit": None, "ads": None}
    cogs = 0.0
    for r in conn.execute(
            f"SELECT p.model, SUM(fe.qty) q FROM finance_events fe"
            f" JOIN products p ON p.cabinet_id=fe.cabinet_id AND p.sku=fe.sku"
            f" WHERE fe.cabinet_id IN ({marks}) AND fe.event='sale'"
            f" AND fe.date BETWEEN ? AND ? GROUP BY p.model", ids + [date_from, date_to]):
        cogs += (costs.get(r[0]) or 0.0) * float(r[1] or 0)
    ads = 0.0
    try:
        import config
        ad_ids = ",".join(str(i) for i in sorted(config.AD_TYPE_IDS))
        ads = float(conn.execute(
            f"SELECT COALESCE(SUM(amount),0) FROM finance_events WHERE cabinet_id IN ({marks})"
            f" AND date BETWEEN ? AND ? AND type_id IN ({ad_ids})",
            ids + [date_from, date_to]).fetchone()[0] or 0)
    except Exception:
        pass
    return {"status": "ok", "revenue": round(revenue, 2), "payout": round(payout, 2),
            "qty": qty, "cogs": round(cogs, 2), "ads": round(abs(ads), 2),
            "profit": round(payout - cogs, 2),
            "source": "finance_events (начисления Ozon)"}


def summary(conn, accounts: list, date_from: str, date_to: str) -> dict:
    """Главный управленческий свод по всем площадкам."""
    costs = model_costs(conn)
    by_mk = defaultdict(list)
    for a in accounts:
        by_mk[a.get("marketplace", "ozon")].append(int(a["client_id"]))
    blocks = {}

    oz = _ozon_block(conn, by_mk.get("ozon", []), date_from, date_to, costs)
    if oz:
        blocks["ozon"] = oz

    wb_ids = by_mk.get("wb", [])
    if wb_ids:
        try:
            wb_finance.ensure_schema(conn)
            e = wb_finance.economics(conn, wb_ids, date_from, date_to, "model", costs)
            t = e["totals"]
            blocks["wb"] = ({"status": "ok", "revenue": t.get("retail"), "payout": t.get("payout"),
                             "qty": t.get("qty"), "cogs": t.get("cogs"), "ads": t.get("ads"),
                             "profit": t.get("profit"), "fees": round(
                                 (t.get("commission") or 0) + (t.get("delivery") or 0)
                                 + (t.get("storage") or 0) + (t.get("penalty") or 0)
                                 + (t.get("deduction") or 0), 2),
                             "source": "sales-reports/detailed + adv/v1/upd"}
                            if t.get("retail") else
                            {"status": "no_data", "revenue": None, "payout": None, "qty": None,
                             "cogs": None, "profit": None, "ads": None,
                             "hint": "Запустите синхронизацию WB → Финансы"})
        except Exception as e:
            blocks["wb"] = {"status": "error", "error": str(e)[:200]}

    ym_ids = by_mk.get("ym", [])
    if ym_ids:
        try:
            ym_finance.ensure_schema(conn)
            e = ym_finance.economics(conn, ym_ids, date_from, date_to, "model", costs)
            t = e["totals"]
            blocks["ym"] = ({"status": "ok", "revenue": t.get("revenue"), "payout": t.get("payout"),
                             "qty": t.get("qty"), "cogs": t.get("cogs"), "ads": t.get("ads"),
                             "profit": t.get("profit"), "fees": t.get("fees"),
                             "source": "goods-realization + united-marketplace-services"}
                            if t.get("revenue") else
                            {"status": "no_data", "revenue": None, "payout": None, "qty": None,
                             "cogs": None, "profit": None, "ads": None,
                             "hint": "Загрузите реализацию ЯМ за нужные месяцы"})
        except Exception as e:
            blocks["ym"] = {"status": "error", "error": str(e)[:200]}

    st = conn.execute("SELECT tax_rate, fixed_costs, target_margin FROM mgmt_settings WHERE id=1").fetchone()
    tax_rate = float(st[0] or 0) if st else 0.0
    fixed = float(st[1] or 0) if st else 0.0
    target_margin = float(st[2] or 0) if st else 0.25

    ok_blocks = {k: v for k, v in blocks.items() if v.get("status") == "ok"}
    revenue = round(sum(v.get("revenue") or 0 for v in ok_blocks.values()), 2)
    payout = round(sum(v.get("payout") or 0 for v in ok_blocks.values()), 2)
    cogs = round(sum(v.get("cogs") or 0 for v in ok_blocks.values()), 2)
    ads = round(sum(v.get("ads") or 0 for v in ok_blocks.values()), 2)
    gross_profit = round(payout - cogs, 2)
    tax = round(revenue * tax_rate, 2)
    net_profit = round(gross_profit - tax - fixed, 2)

    # Топ/провалы по моделям сквозь все площадки
    models = defaultdict(lambda: {"revenue": 0.0, "profit": 0.0, "qty": 0, "platforms": set()})
    for mk, ids in (("wb", wb_ids), ("ym", ym_ids)):
        if not ids:
            continue
        try:
            e = (wb_finance.economics(conn, ids, date_from, date_to, "model", costs) if mk == "wb"
                 else ym_finance.economics(conn, ids, date_from, date_to, "model", costs))
            for r in e["rows"]:
                m = models[r["model"]]
                m["revenue"] += r.get("retail") or r.get("revenue") or 0
                m["profit"] += r.get("profit") or 0
                m["qty"] += r.get("qty") or 0
                m["platforms"].add(mk)
        except Exception:
            pass
    if by_mk.get("ozon"):
        ids = by_mk["ozon"]
        marks = ",".join("?" * len(ids))
        for r in conn.execute(
                f"SELECT p.model, SUM(fe.realiz) rev, SUM(fe.amount) pay, SUM(fe.qty) q"
                f" FROM finance_events fe JOIN products p"
                f" ON p.cabinet_id=fe.cabinet_id AND p.sku=fe.sku"
                f" WHERE fe.cabinet_id IN ({marks}) AND fe.event='sale'"
                f" AND fe.date BETWEEN ? AND ? GROUP BY p.model", ids + [date_from, date_to]):
            m = models[r[0]]
            m["revenue"] += float(r[1] or 0)
            m["profit"] += float(r[2] or 0) - (costs.get(r[0]) or 0) * float(r[3] or 0)
            m["qty"] += int(r[3] or 0)
            m["platforms"].add("ozon")
    ranked = sorted(({"model": k, "revenue": round(v["revenue"], 2),
                      "profit": round(v["profit"], 2), "qty": v["qty"],
                      "margin_pct": round(v["profit"] / v["revenue"] * 100, 2) if v["revenue"] else None,
                      "platforms": sorted(v["platforms"])}
                     for k, v in models.items() if k), key=lambda x: -x["revenue"])

    # Остатки: Ozon + WB по корзинам
    stocks = {}
    if by_mk.get("ozon"):
        ids = by_mk["ozon"]
        marks = ",".join("?" * len(ids))
        q = conn.execute(f"SELECT COALESCE(SUM(quantity),0) FROM stocks WHERE cabinet_id IN ({marks})",
                         ids).fetchone()[0]
        stocks["ozon"] = {"sellable": int(q or 0)}
    if wb_ids:
        try:
            s = wb_finance.stocks_summary(conn, wb_ids)
            stocks["wb"] = {"sellable": s["buckets"].get(wb_finance.BUCKET_SELLABLE, 0),
                            "to_client": s["buckets"].get(wb_finance.BUCKET_TO_CLIENT, 0),
                            "returning": s["buckets"].get(wb_finance.BUCKET_RETURN, 0),
                            "updated_at": s["updated_at"]}
        except Exception:
            pass

    coverage = [{"marketplace": mk, "status": b.get("status"),
                 "hint": b.get("hint") or b.get("error")} for mk, b in blocks.items()]
    return {
        "period": {"from": date_from, "to": date_to},
        "platforms": blocks,
        "totals": {"revenue": revenue, "payout": payout, "cogs": cogs, "ads": ads,
                   "gross_profit": gross_profit, "tax": tax, "fixed_costs": fixed,
                   "net_profit": net_profit,
                   "margin_pct": round(net_profit / revenue * 100, 2) if revenue else None,
                   "qty": sum(v.get("qty") or 0 for v in ok_blocks.values())},
        "settings": {"tax_rate": tax_rate, "fixed_costs": fixed, "target_margin": target_margin},
        "models_top": ranked[:20],
        "models_bottom": sorted([r for r in ranked if r["profit"] < 0],
                                key=lambda x: x["profit"])[:20],
        "stocks": stocks,
        "coverage": coverage,
        "wholesale": {"enabled": False,
                      "note": "Опт не подключён: в выгрузке 1С нет разреза по контрагентам. "
                              "Цифры свода — только маркетплейсы."},
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }


def decisions(conn, accounts, date_from, date_to) -> list:
    """Что делать управляющему: конкретные сигналы, а не общие слова."""
    s = summary(conn, accounts, date_from, date_to)
    out = []
    t = s["totals"]
    target = s["settings"]["target_margin"] * 100
    if t["margin_pct"] is not None and t["margin_pct"] < target:
        out.append({"level": "warn", "area": "profit",
                    "text": f"Рентабельность {t['margin_pct']}% ниже цели {target:.0f}% — "
                            f"разобрать себестоимость и удержания"})
    for m in s["models_bottom"][:5]:
        out.append({"level": "bad", "area": "models",
                    "text": f"{m['model']}: убыток {m['profit']:,.0f} ₽ при выручке "
                            f"{m['revenue']:,.0f} ₽ — проверить цену/ДРР/возвраты"})
    for c in s["coverage"]:
        if c["status"] != "ok":
            out.append({"level": "info", "area": "data",
                        "text": f"{c['marketplace'].upper()}: данных нет. {c['hint'] or ''}"})
    wb = s["stocks"].get("wb") or {}
    if wb.get("to_client") or wb.get("returning"):
        out.append({"level": "info", "area": "stocks",
                    "text": f"WB: в пути до клиента {wb.get('to_client',0)} шт, "
                            f"возвращается {wb.get('returning',0)} шт — это не свободный остаток"})
    return out
