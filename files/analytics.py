# -*- coding: utf-8 -*-
"""Аналитика Этап 2 (v2, методология TrueStats): отчёт по моделям/цветам/размерам.


ГЛОССАРИЙ (жёсткий, по ТЗ):
  Заказы (Order Value) — все оформленные заказы за день, цена ДО СПП.
        шт: posting_items (по дате заказа in_process_at);
        ₽ : sales.revenue из /v1/analytics/data (по дате заказа).
        ТОЛЬКО для оценки воронки. Это НЕ выручка!
  Выручка (Реализация) — фактически ВЫКУПЛЕННЫЕ товары по цене до СПП
        (sale_price + coinvestment). Источник: finance_events, событие 'sale',
        дата = ДАТА НАЧИСЛЕНИЯ (выкупа), не дата заказа.
  Отказы  — невыкупы: обратная логистика (услуги type 59), событие 'reject_flow'.
  Возвраты — возвраты после выкупа (sale_amount < 0), событие 'return'.
  % Выкупа = Выкуплено / (Выкуплено + Возвраты + Отказы) * 100.
        «В пути» в знаменатель НЕ входит.
  Payout (Итого к оплате) — ВСЕ начисления Ozon строго по ДАТЕ НАЧИСЛЕНИЯ:
        Σ amount по SKU группы (sale/return/reject_flow/posting_fee/item_fee)
        + доля группы × кабинетный пул (nonitem_fee + other_fee, sku=0).
        Доля группы = Σ Реализации группы / Σ Реализации кабинета за период
        (TrueStats: удержания без артикула распределяются пропорционально
        сумме продаж; Реализация = цена без СПП/соинвеста).
  Реклама — отдельная колонка; УЖЕ вычтена внутри Payout (не вычитать дважды):
        Σ item_fee рекламных типов по SKU (config.AD_TYPE_IDS: type 3 и пр.)
        + доля группы × Promotion type 54 кабинетного уровня.
        (ExternalPromotion type 19 в эталоне TrueStats в «Рекламу» не входит —
        проверено на эталоне Ивет 29.10: 175211.19*доля + 5669 = 43215.)
  Себестоимость — таблица costs (пока пуста -> 0); только по выкупленным.
  Чистая прибыль (ЧП) = Payout − Себестоимость.
  Рентабельность = ЧП / Payout * 100.

CLI:
  python analytics.py --cabinet monill --date-from 2026-10-29 --date-to 2026-10-29 --level model --top 5
  python analytics.py --cabinet monill --date-from 2026-10-29 --date-to 2026-10-29 --model Ивет
"""
import sys as _sys
for _s in (_sys.stdout, _sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
from collections import defaultdict

import config
import database as db

LEVELS = ("model", "color", "size")

# Рекламные типы кабинетного уровня (sku=0), которые TrueStats относит к «Рекламе»
NONITEM_AD_TYPE_IDS = {54}   # Promotion («Акция» в расшифровке TrueStats)

# Эталоны TrueStats для приёмочной сверки (Ивет, 29.10, кабинет Monill)
ETALON = {
    "cabinet_id": 2321984, "model": "Ивет",
    "date_from": "2026-10-29", "date_to": "2026-10-29",
    "orders_sum": 2_221_100.0, "revenue": 187_259.0, "payout": 160_669.0,
    "ads": 43_215.0, "buyout_pct": 35.71,
}

ORDER_FIELDS = ("orders_sum", "revenue", "payout", "ads", "net_profit",
                "buyout_pct", "orders_qty", "sale_qty")


def _key(model, color, size, level):
    model = model or "(без модели)"
    if level == "model":
        return (model,)
    if level == "color":
        return (model, color or "Без цвета")
    return (model, color or "Без цвета", size or "?")


# ------------------------------------------------------------
def build_report(conn, cabinet_id: int, date_from: str, date_to: str,
                 group_level: str = "model", model_filter: str = None,
                 top_n: int = None, order_by: str = "payout") -> dict:
    """Отчёт TrueStats-стиля. Возвращает {"rows", "totals", "pools", "etalon"}.

    Строка: key, orders_qty, orders_sum, sale_qty, revenue, reject_qty,
            return_qty, buyout_pct, payout, ads, cost, net_profit, rentability.
    """
    if group_level not in LEVELS:
        raise ValueError(f"group_level должен быть одним из {LEVELS}")
    if order_by not in ORDER_FIELDS:
        raise ValueError(f"order_by должен быть одним из {ORDER_FIELDS}")

    p = [cabinet_id, date_from, date_to]
    rows = defaultdict(lambda: defaultdict(float))

    def add(key, field, value):
        rows[key][field] += (value or 0.0)

    # ---- 0. Карта SKU -> группа (каталог) ----
    sku_key = {}
    for r in conn.execute(
            "SELECT sku, model, color, size FROM products WHERE cabinet_id=?",
            (cabinet_id,)):
        sku_key[r["sku"]] = _key(r["model"], r["color"], r["size"], group_level)

    # ---- 1. Заказы ₽: sales.revenue (analytics.data, по дате заказа) ----
    for r in conn.execute(
            "SELECT sku, SUM(revenue) AS rev FROM sales "
            "WHERE cabinet_id=? AND date BETWEEN ? AND ? GROUP BY sku", p):
        key = sku_key.get(r["sku"])
        if key is None:
            key = ("(не в каталоге)",) if group_level == "model" else ("(не в каталоге)",) * len(_key(None, None, None, group_level))
        add(key, "orders_sum", r["rev"])

    # ---- 2. Заказы шт: posting_items (по дате заказа, все статусы) ----
    has_postings = False
    for r in conn.execute("""
            SELECT i.model AS m, i.color AS c, i.size AS s, SUM(i.quantity) AS q
            FROM posting_items i
            JOIN postings po ON po.cabinet_id=i.cabinet_id
                            AND po.posting_number=i.posting_number
            WHERE po.cabinet_id=? AND po.order_date BETWEEN ? AND ?
            GROUP BY 1,2,3""", p):
        has_postings = True
        add(_key(r["m"], r["c"], r["s"], group_level), "orders_qty", r["q"])

    # ---- 2b. WB/ЯМ: постингов нет: заказы шт берём из sales.ordered_units ----
    # (WB — orders API, ЯМ — stats/orders count). Не выдумываем: если и там пусто — 0.
    if not has_postings:
        for r in conn.execute(
                "SELECT sku, SUM(ordered_units) AS q FROM sales "
                "WHERE cabinet_id=? AND date BETWEEN ? AND ? GROUP BY sku", p):
            key = sku_key.get(r["sku"])
            if key is None:
                key = ("(не в каталоге)",) * len(_key(None, None, None, group_level))
            add(key, "orders_qty", r["q"])

    # ---- 3. Начисления по SKU (finance_events) ----
    for r in conn.execute("""
            SELECT sku, event, type_id, SUM(qty) AS q, SUM(realiz) AS realiz,
                   SUM(amount) AS amount
            FROM finance_events
            WHERE cabinet_id=? AND date BETWEEN ? AND ? AND sku != 0
            GROUP BY sku, event, type_id""", p):
        key = sku_key.get(r["sku"], ("(не в каталоге)",))
        ev = r["event"]
        # все SKU-начисления входят в Payout
        add(key, "payout_sku", r["amount"])
        if ev == "sale":
            add(key, "sale_qty", r["q"])
            add(key, "revenue", r["realiz"])
        elif ev == "reject_flow":
            add(key, "reject_qty", r["q"])
        elif ev == "return":
            add(key, "return_qty", r["q"])
        if ev == "item_fee" and r["type_id"] in config.AD_TYPE_IDS:
            add(key, "ads_item", r["amount"])

    # ---- 4. Кабинетные пулы (sku = 0): распределяются по доле Реализации ----
    pool_total, pool_ads, realiz_total = 0.0, 0.0, 0.0
    for r in conn.execute("""
            SELECT event, type_id, SUM(amount) AS amount, SUM(realiz) AS realiz
            FROM finance_events
            WHERE cabinet_id=? AND date BETWEEN ? AND ?
            GROUP BY event, type_id""", p):
        if r["event"] in ("nonitem_fee", "other_fee"):
            pool_total += r["amount"] or 0.0
            if r["event"] == "nonitem_fee" and r["type_id"] in NONITEM_AD_TYPE_IDS:
                pool_ads += r["amount"] or 0.0
        if r["event"] == "sale":
            realiz_total += r["realiz"] or 0.0

    # ---- 5. Себестоимость (costs; пока пусто -> 0) ----
    for r in conn.execute(
            "SELECT sku, cost FROM costs WHERE cabinet_id=?", (cabinet_id,)):
        key = sku_key.get(r["sku"])
        if key:
            add(key, "cost", r["cost"])

    # ---- Сборка строк ----
    if model_filter:
        rows = {k: v for k, v in rows.items() if k[0] == model_filter}

    out = []
    for key, f in rows.items():
        decided = f["sale_qty"] + f["return_qty"] + f["reject_qty"]
        share = (f["revenue"] / realiz_total) if realiz_total else 0.0
        payout = f["payout_sku"] + share * pool_total
        ads = f["ads_item"] + share * pool_ads
        cost = f["cost"]
        net = payout - cost
        out.append({
            "key": " / ".join(key),
            "orders_qty": int(f["orders_qty"]),
            "orders_sum": round(f["orders_sum"], 2),
            "sale_qty": int(f["sale_qty"]),
            "revenue": round(f["revenue"], 2),
            "reject_qty": int(f["reject_qty"]),
            "return_qty": int(f["return_qty"]),
            "buyout_pct": round(f["sale_qty"] / decided * 100.0, 2) if decided else None,
            "share": round(share, 4),
            "payout": round(payout, 2),
            "ads": round(abs(ads), 2),          # показываем положительным
            "cost": round(cost, 2),
            "net_profit": round(net, 2),
            "rentability": round(net / payout * 100.0, 2) if payout else None,
        })
    out.sort(key=lambda x: (x.get(order_by) if x.get(order_by) is not None else -1e18),
             reverse=True)
    if top_n:
        out = out[:top_n]

    # ---- ИТОГО (по группам после фильтра, до top_n) ----
    t = defaultdict(float)
    for key, f in rows.items():
        for k2, v2 in f.items():
            t[k2] += v2
    decided = t["sale_qty"] + t["return_qty"] + t["reject_qty"]
    share_t = (t["revenue"] / realiz_total) if realiz_total else 0.0
    payout_t = t["payout_sku"] + share_t * pool_total
    net_t = payout_t - t["cost"]
    totals = {
        "orders_qty": int(t["orders_qty"]), "orders_sum": round(t["orders_sum"], 2),
        "sale_qty": int(t["sale_qty"]), "revenue": round(t["revenue"], 2),
        "reject_qty": int(t["reject_qty"]), "return_qty": int(t["return_qty"]),
        "buyout_pct": round(t["sale_qty"] / decided * 100.0, 2) if decided else None,
        "payout": round(payout_t, 2),
        "ads": round(abs(t["ads_item"] + share_t * pool_ads), 2),
        "cost": round(t["cost"], 2),
        "net_profit": round(net_t, 2),
    }
    totals["rentability"] = (round(net_t / payout_t * 100.0, 2) if payout_t else None)

    pools = {"realiz_total": round(realiz_total, 2),
             "pool_total": round(pool_total, 2), "pool_ads": round(pool_ads, 2)}

    # ---- Сверка с эталоном TrueStats (если запрос совпадает) ----
    etalon = None
    e = ETALON
    if (cabinet_id == e["cabinet_id"] and model_filter == e["model"]
            and date_from == e["date_from"] and date_to == e["date_to"]
            and group_level == "model" and len(out) == 1):
        r0 = out[0]
        etalon = [
            ("Заказы ₽", r0["orders_sum"], e["orders_sum"]),
            ("Выручка (Реализация) ₽", r0["revenue"], e["revenue"]),
            ("% Выкупа", r0["buyout_pct"], e["buyout_pct"]),
            ("Payout ₽", r0["payout"], e["payout"]),
            ("Реклама ₽", r0["ads"], e["ads"]),
        ]
    return {"rows": out, "totals": totals, "pools": pools, "etalon": etalon,
            "truncated": bool(top_n) and len(rows) > top_n}


# ------------------------------------------------------------
COLUMNS = [
    ("key",         "Группа",           "s", 26),
    ("orders_qty",  "Зак.шт",           "d",  7),
    ("orders_sum",  "Заказы ₽",         "m", 12),
    ("sale_qty",    "Вык.шт",           "d",  7),
    ("revenue",     "Выручка ₽",        "m", 12),
    ("reject_qty",  "Отказы",           "d",  7),
    ("return_qty",  "Возвр.",           "d",  7),
    ("buyout_pct",  "%Выкупа",          "p",  8),
    ("payout",      "Payout ₽",         "m", 12),
    ("ads",         "Реклама ₽",        "m", 11),
    ("cost",        "Себест. ₽",        "m", 10),
    ("net_profit",  "ЧП ₽",             "m", 12),
    ("rentability", "Рентаб.%",         "p",  9),
]


def _fmt(v, kind, w):
    if v is None:
        return "—".rjust(w)
    if kind == "s":
        return str(v)[:w].ljust(w)
    if kind == "d":
        return f"{int(v):,}".replace(",", " ").rjust(w)
    if kind == "m":
        return f"{v:,.2f}".replace(",", " ").rjust(w)
    if kind == "p":
        return f"{v:.2f}%".rjust(w)
    return str(v).rjust(w)


def format_table(report: dict, title: str = "") -> str:
    lines = []
    if title:
        lines += [title, "=" * len(title)]
    header = "|".join(h.center(w) for _, h, _, w in COLUMNS)
    lines.append(header)
    lines.append("-" * len(header))
    for r in report["rows"]:
        lines.append("|".join(_fmt(r.get(f), k, w) for f, _, k, w in COLUMNS))
    t = dict(report["totals"], key="ИТОГО")
    lines.append("-" * len(header))
    lines.append("|".join(_fmt(t.get(f), k, w) for f, _, k, w in COLUMNS))
    pl = report["pools"]
    lines.append("")
    lines.append(f"Реализация кабинета за период: {pl['realiz_total']:,.2f} ₽; "
                 f"кабинетный пул (sku=0): {pl['pool_total']:,.2f} ₽, "
                 f"из него Реклама (t54): {pl['pool_ads']:,.2f} ₽")
    lines.append("Примечания: Payout/Реклама — строго по ДАТЕ НАЧИСЛЕНИЯ; реклама уже "
                 "внутри payout (отдельная колонка, повторно не вычитается); "
                 "заказы ₽ — только воронка, не выручка; себестоимость пока 0 (costs пуста).")
    if report.get("etalon"):
        lines.append("")
        lines.append("СВЕРКА С ЭТАЛОНОМ TrueStats (Ивет, 29.10):")
        lines.append(f"{'Показатель':<26}{'Наш расчёт':>16}{'Эталон':>14}{'Δ':>14}")
        for name, ours, ref in report["etalon"]:
            d = ours - ref
            dp = (d / ref * 100.0) if ref else 0.0
            lines.append(f"{name:<26}{ours:>16,.2f}{ref:>14,.2f}"
                         f"{d:>+10,.2f} ({dp:+.2f}%)".replace(",", " "))
    return "\n".join(lines)


# ------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Отчёт аналитики Ozon (TrueStats v2)")
    ap.add_argument("--cabinet", required=True)
    ap.add_argument("--date-from", required=True)
    ap.add_argument("--date-to", required=True)
    ap.add_argument("--level", default="model", choices=LEVELS)
    ap.add_argument("--model", default=None, help="фильтр по модели (напр. Ивет)")
    ap.add_argument("--top", type=int, default=None)
    ap.add_argument("--order-by", default="payout", choices=ORDER_FIELDS)
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()

    cab = config.get_cabinet(args.cabinet)
    conn = db.get_conn()
    db.init_db(conn)
    report = build_report(conn, int(cab["client_id"]), args.date_from, args.date_to,
                          group_level=args.level, model_filter=args.model,
                          top_n=args.top, order_by=args.order_by)
    title = (f"Отчёт {cab['name']} | {args.date_from}..{args.date_to} | "
             f"уровень: {args.level}" + (f" | модель: {args.model}" if args.model else ""))
    text = format_table(report, title)
    print(text)
    if not args.no_save:
        suffix = f"_{args.model}" if args.model else ""
        fname = f"report_{cab['slug']}_{args.date_from}_{args.date_to}_{args.level}{suffix}.txt"
        path = config.BASE_DIR / "data" / "reports" / fname
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"\nСохранено: {path}")


if __name__ == "__main__":
    main()
