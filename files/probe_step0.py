# -*- coding: utf-8 -*-
"""MVD · ШАГ 0 — зонд TrueStats: фиксируем фактуру, а не догадки из спеки.

Спека объявляет строки отчётов как нетипизированный object, поэтому реальный
состав колонок и список метрик узнаём только живым запросом.
Результат: mvd/data/probe/*.json + сводка в stdout.
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ts_client import TrueStatsClient, ROOT

OUT = ROOT / "data" / "probe"
OUT.mkdir(parents=True, exist_ok=True)


def dump(name, obj):
    (OUT / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    c = TrueStatsClient()
    report = {}

    # 1. готовность данных -------------------------------------------------
    rd = c.get("/v1/data-readiness", tag="probe_readiness")
    dump("01_data_readiness", rd)
    items = rd.get("items", [])
    accs = sorted({i["accountId"] for i in items})
    types = sorted({i["dataType"] for i in items})
    report["readiness"] = {"accounts": accs, "dataTypes": types, "rows": len(items)}
    print("=== 1. ГОТОВНОСТЬ ДАННЫХ ===")
    print("аккаунты:", accs)
    print("типы данных:", types)
    for i in items[:40]:
        print(f"  acc={i['accountId']:<6} {i['dataType']:<18} {i['status']:<10} last={i.get('lastDataDate')}")

    # 2. фасеты: справочники (без тяжёлых articles/barcodes) ----------------
    dims = ["accounts", "accountTypes", "brands", "categories", "groups", "legalEntities", "deliveryMethods"]
    fc = c.post("/reporting/facets", {"_dimensions": dims}, tag="probe_facets")
    dump("02_facets", fc)
    print("\n=== 2. ФАСЕТЫ ===")
    print("диапазон дат:", fc.get("date"))
    print("latestReportDetailedDate:", fc.get("latestReportDetailedDate"),
          "| earliestPreliminaryDate:", fc.get("earliestPreliminaryDate"))
    print("accountTypes:", fc.get("accountTypes"))
    print("accounts:")
    for a in fc.get("accounts", []):
        print("   ", a)
    print("legalEntities:", fc.get("legalEntities"))
    print("deliveryMethods:", fc.get("deliveryMethods"))
    print("brands:", len(fc.get("brands", [])), "| categories:", len(fc.get("categories", [])),
          "| groups:", len(fc.get("groups", [])))
    print("brands sample:", [b.get("name") for b in fc.get("brands", [])[:15]])
    print("groups sample:", [(g.get("id"), g.get("name"), g.get("type")) for g in fc.get("groups", [])[:10]])
    report["facets"] = {"date": fc.get("date"), "accounts": fc.get("accounts"),
                        "accountTypes": fc.get("accountTypes"),
                        "brands_n": len(fc.get("brands", [])), "categories_n": len(fc.get("categories", [])),
                        "groups_n": len(fc.get("groups", [])), "legalEntities": fc.get("legalEntities")}

    # 3. каталог метрик ----------------------------------------------------
    pm = c.get("/product-metrics", tag="probe_product_metrics")
    dump("03_product_metrics", pm)
    print("\n=== 3. КАТАЛОГ МЕТИК (GET /product-metrics) ===")
    print("всего метрик:", len(pm))
    for m in pm:
        meta = m.get("meta") or {}
        print(f"  {m.get('slug','?'):<34} {str(m.get('header',''))[:38]:<40} "
              f"{str(meta.get('suffix','')):<5} {str(meta.get('filterType','')):<8} "
              f"diff={meta.get('displayDiff')}")
    report["metrics_n"] = len(pm)
    report["metrics"] = [{"slug": m.get("slug"), "header": m.get("header"),
                          "suffix": (m.get("meta") or {}).get("suffix"),
                          "hint": (m.get("meta") or {}).get("hint")} for m in pm]

    # 4. живой срез: агрегированный вид по дням ---------------------------
    to = date.today() - timedelta(days=2)
    frm = to - timedelta(days=6)
    body = {"dateFrom": frm.isoformat(), "dateTo": to.isoformat(), "financialMod": False}
    av = c.post("/reporting/aggregated-view/day", body, tag="probe_agg_day")
    dump("04_aggregated_day", av)
    print("\n=== 4. AGGREGATED-VIEW/DAY", frm, "→", to, "===")
    print("ключи ответа:", list(av.keys()))
    res = av.get("result") or []
    print("строк:", len(res))
    if res:
        print("КОЛОНКИ строки:", list(res[0].keys()))
        print("пример строки:", json.dumps(res[0], ensure_ascii=False)[:1200])
    print("summary keys:", list((av.get("summary") or {}).keys()))
    report["agg_columns"] = list(res[0].keys()) if res else []
    report["agg_summary"] = av.get("summary")

    # 5. KPI-виджеты ------------------------------------------------------
    st = c.post("/reporting/main/stats", {"dateFrom": frm.isoformat(), "dateTo": to.isoformat()},
                tag="probe_main_stats")
    dump("05_main_stats", st)
    print("\n=== 5. KPI-ВИДЖЕТЫ /reporting/main/stats ===")
    print(json.dumps(st, ensure_ascii=False)[:1800])

    report["calls"] = c.calls
    report["budget_used"] = c.budget.used
    dump("00_step0_report", report)
    print(f"\n>>> запросов сделано: {c.calls} (бюджет суток 10 000)")


if __name__ == "__main__":
    main()
