# -*- coding: utf-8 -*-
"""MVD · L2 — наши формулы поверх фактов TrueStats.

Правило №13 (ПРАВИЛА_АГЕНТА): не калибровать, не подгонять. Каждая цифра — либо факт
из источника, либо явно помеченный расчёт с формулой. Расхождение ≠ ошибка, а сигнал.

Здесь живут ответы на «TS показывает не так, как надо»:
  · TS считает ДРР от `realisation` (цена ДО СПП) — методология NEXORA требует «ПОСЛЕ СПП»;
  · остатки и капитализация — запас, а не поток: за период берём конец периода, не сумму;
  · проценты за период — только взвешенный пересчёт из базовых величин.
"""
from __future__ import annotations

from db import PERCENT_METRICS, STOCK_METRICS, to_num

TOLERANCE = 0.01          # ловушка №6: agg и KPI расходятся только округлением

# Все четыре ДРР, которые отдаёт TS, + наш вариант. База указана явно — «один ярлык
# не может считаться от двух разных баз» (правило №13).
DRR_VARIANTS = [
    ("drr",       "advertisingExpense",         "realisation", "TS: Реклама без бонусов ÷ Реализация (до СПП)"),
    ("drrSum",    "advertisingExpenseSum",      "realisation", "TS: Реклама с бонусами ÷ Реализация (до СПП)"),
    ("drrz",      "advertisingExpense",         "orders",      "TS: Реклама ÷ Сумма заказов (цены каталога)"),
    ("drrBonus",  "advertisingExpenseBonus",    "realisation", "TS: Только бонусы ÷ Реализация"),
    ("drr_after_spp", "advertisingExpense",     "sales",       "MVD: Реклама ÷ Продажи после СПП (методология NEXORA, правило №2 МЕТОДОЛОГИЯ)"),
]


# Проценты, которые ЧЕСТНО пересчитываются из базовых величин периода.
DERIVABLE_PERCENT = {"drr", "drrSum", "drrz", "drrBonus", "drr_after_spp", "profitability", "marginality",
                     "roi", "averagePriceAfterSPP", "averagePriceBeforeSPP", "averageProfitPerPiece",
                     "averageLogisticsCost", "orderPrice", "cost"}
# А эти — НЕ воспроизводятся ни одной парой полей ответа (проверено перебором на живых данных).
# Для них единственно верный источник — KPI-ручка за нужный период. Выдумывать формулу = нарушить №13.
NON_DERIVABLE = {"averageRedemption", "salesTurnover", "ordersTurnover", "gmroi", "gmroiYear",
                 "loyaltyDiscount", "feeBenefitDiscount", "marginalityWithoutExpense"}


def weighted(kpi: dict, metric: str):
    """Пересчёт относительной метрики за период из базовых величин.

    TS в summary по дням либо даёт "-", либо округляет. Мы пересчитываем сами,
    а не переиспользуем среднее арифметическое дневных значений (ловушка №2).
    Метрики из NON_DERIVABLE возвращают None: пересчитать нельзя, просим KPI за период.
    """
    g = lambda k: to_num(kpi.get(k))
    if metric in NON_DERIVABLE:
        return None
    if metric == "drr":
        return _ratio(g("advertisingExpense"), g("realisation"))
    if metric == "drrSum":
        return _ratio(g("advertisingExpenseSum"), g("realisation"))
    if metric == "drrz":
        return _ratio(g("advertisingExpense"), g("orders"))
    if metric == "drrBonus":
        return _ratio(g("advertisingExpenseBonus"), g("realisation"))
    if metric == "drr_after_spp":
        return _ratio(g("advertisingExpense"), g("sales"))
    if metric in ("profitability", "marginality"):
        return _ratio(g("profit"), g("realisation"), scale=100)
    if metric == "roi":
        return _ratio(g("profit"), g("costOfSales"), scale=100)
    if metric == "averageRedemption":
        return _ratio(g("salesCount"), g("totalSales"), scale=100)
    if metric == "averagePriceAfterSPP":
        return _ratio(g("sales"), g("salesCount"))
    if metric == "averagePriceBeforeSPP":
        return _ratio(g("realisation"), g("salesCount"))
    if metric == "averageProfitPerPiece":
        return _ratio(g("profit"), g("salesCount"))
    if metric == "averageLogisticsCost":
        return _ratio(g("logistics"), g("salesCount"))
    if metric == "orderPrice":
        return _ratio(g("orders"), g("ordersCount"))
    if metric == "cost":
        return _ratio(g("costOfSales"), g("salesCount"))
    return None


def _ratio(num, den, scale=100.0):
    if num is None or den in (None, 0):
        return None
    return num / den * scale


def stock_for_period(days: list[dict], metric: str, mode: str = "last"):
    """Запас за период: 'last' — на конец, 'avg' — средняя (для GMROI).

    НИКОГДА sum — ловушка №1. Но учтите находку 06.12.2026: в aggregated-view/day запасы
    приходят ОДНИМ И ТЕМ ЖЕ числом во всех строках, поэтому 'last' здесь = «снимок периода»,
    а не «на этот день». Настоящий дневной ряд остатков дадут только /warehouse/history и
    /stock-history (ещё не зондированы) — см. ts_metric_shape.is_constant.
    """
    vals = [(d.get("date"), to_num(d.get(metric))) for d in days]
    vals = [(dt, v) for dt, v in vals if v is not None]
    if not vals:
        return None
    if mode == "avg":
        return sum(v for _, v in vals) / len(vals)
    vals.sort(key=lambda x: x[0] or "")
    return vals[-1][1]


# Что с метрикой можно делать при агрегации за период. Явно, чтобы ни один экран
# не «суммировал проценты» по незнанию.
AGGREGATION_RULES = {
    "flow": "sum",                       # realisation, sales, commission, logistics…
    "count": "sum",                       # ordersCount, salesCount, returnsCount
    "stock": "snapshot",                  # НЕ суммировать: конец периода или среднее
    "percent": "weighted_or_kpi",        # только взвешенный пересчёт; база неизвестна → из KPI за период
    "text": "none", "json": "none",
}


def identity_checks(kpi: dict, waterfall: list[dict], agg_summary: dict) -> list[dict]:
    """Контрольные тождества. Каждое показываем в UI — экран доверия (архитектура §5.7)."""
    out = []
    ws = sum(to_num(w["amount"]) or 0.0 for w in waterfall)
    prof = to_num(kpi.get("profit"))
    out.append({
        "name": "Σ водопада profitDetalization = profit",
        "a": round(ws, 2), "b": prof, "delta": round(ws - (prof or 0), 4),
        "tol": 0.01,
        "formula": "20 строк main/stats.profitDetalization, включая «Разница расчёта»",
        "src": "TS main/stats",
    })
    # revenueStructure НЕ водопад: grossMargin считается от sales, а не от realisation
    ds = agg_summary.get("directExpensesSum") if isinstance(agg_summary, dict) else None
    out.append({
        "name": "revenueStructure.grossMargin ≠ realisation − расходы (почему это не водопад)",
        "a": None, "b": None, "delta": None, "tol": None,
        "formula": "grossMargin = sales − directExpensesSum (база «выкуп»), поэтому profit к нему не приводится",
        "src": "TS main/products.revenueStructure",
    })
    for m in ("realisation", "sales", "commission", "advertisingExpenseSum", "ordersCount", "totalSales"):
        a, b = to_num(agg_summary.get(m)), to_num(kpi.get(m))
        if a is None or b is None:
            continue
        out.append({
            "name": f"agg.summary.{m} = KPI.{m}", "a": a, "b": b,
            "delta": round(a - b, 4), "tol": TOLERANCE,
            "formula": "две разные ручки, одно число (расхождение только в округлении)",
            "src": "TS agg/day + main/stats",
        })
    for row in out:
        if row["delta"] is None or row["tol"] is None:
            row["verdict"] = "note"
        else:
            row["verdict"] = "ok" if abs(row["delta"]) <= row["tol"] else "DIFF"
    return out


def drr_table(kpi: dict) -> list[dict]:
    """Все варианты ДРР рядом, с числителем/знаменателем — чтобы выбор был осознанным."""
    rows = []
    for slug, num_m, den_m, how in DRR_VARIANTS:
        num, den = to_num(kpi.get(num_m)), to_num(kpi.get(den_m))
        rows.append({
            "slug": slug, "how": how,
            "numerator": num_m, "numerator_value": num,
            "denominator": den_m, "denominator_value": den,
            "value": weighted(kpi, slug),
            "ts_value": to_num(kpi.get(slug)),
            "computed": slug.startswith("drr_after"),
        })
    return rows


def abc(values: list[float], cuts=(0.8, 0.95)) -> list[str]:
    """ABC по убыванию вклада: A — первые 80% суммы, B — до 95%, C — остальное.
    Совпадает с определением TS (profitAbc: А=80%, В=15%, С=5%), чтобы ярлыки не врали.
    """
    total = sum(v for v in values if v)
    if not total:
        return ["—"] * len(values)
    order = sorted(range(len(values)), key=lambda i: -(values[i] or 0))
    res = [""] * len(values)
    acc = 0.0
    for rank, i in enumerate(order):
        acc += (values[i] or 0) / total
        res[i] = "A" if acc <= cuts[0] or rank == 0 else ("B" if acc <= cuts[1] else "C")
    return res
