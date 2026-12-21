# -*- coding: utf-8 -*-
"""MVD · живая синхронизация с TrueStats.

Схема нарочито простая: live запрашивает ручки и КЛАДЁТ ответы в data/raw/live/ под теми же
именами, что и снап из поставки (01…07). После этого `ingest` работает ровно как раньше —
тот же код, та же БД, тот же UI. Никаких двух параллельных путей разбора.

data/raw/probe не трогаем никогда (правило №12): это доказательная база первого зонда.
Статус прогона хранится в памяти и отдаётся в UI, чтобы кнопка «Синхронизировать» не была
чёрным ящиком: видно, какая ручка идёт, сколько запросов потрачено, где ошибка.
"""
from __future__ import annotations

import json
import sys
import threading
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ingest                              # noqa: E402
import settings as ST                      # noqa: E402

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ts_client import ROOT, TrueStatsClient   # noqa: E402

LIVE = ROOT / "data" / "raw" / "live"
EXTRA = ROOT / "data" / "raw" / "live" / "extra"

_status = {
    "running": False, "started": None, "finished": None, "step": "", "done": 0, "total": 0,
    "calls": 0, "error": None, "log": [], "mode": "raw_probe",
}
_guard = threading.Lock()


def status() -> dict:
    with _guard:
        s = dict(_status)
        s["log"] = list(_status["log"][-40:])
        return s


def _say(msg: str):
    line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
    with _guard:
        _status["log"].append(line)
        _status["step"] = msg
    print("  " + line, flush=True)


def _put(name: str, data, folder: Path = LIVE):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _steps(cfg):
    """Что тянем. (шаг, имя канонического файла, method, path, body) или ("raw", подпапка, …)."""
    frm, to = cfg["frm"], cfg["to"]
    per = {"dateFrom": frm, "dateTo": to}
    return [
        ("Готовность данных",      "01_data_readiness.json",  "GET",  "/v1/data-readiness", None, None),
        ("Справочники (фасеты)",   "02_facets.json",          "POST", "/reporting/facets",
         {"_dimensions": ["accounts", "accountTypes", "brands", "categories", "groups",
                          "legalEntities", "deliveryMethods"]}, None),
        ("Каталог метрик",         "03_product_metrics.json", "GET",  "/product-metrics", None, None),
        ("Агрегаты по дням",       "04_aggregated_day.json",  "POST", "/reporting/aggregated-view/day",
         {**per, "financialMod": False}, None),
        ("KPI-виджеты",            "05_main_stats.json",      "POST", "/reporting/main/stats", per, None),
        ("Таблица товаров",        "06_main_products.json",   "POST", "/reporting/main/products",
         {**per, "groupBy": "nm_id", "orderBy": {"field": "realisation", "direction": "desc"}}, "paginate"),
        ("TOP-виджеты",            "07_widgets.json",         "POST", "/reporting/main/widgets", per, None),
        ("— резерв —", None, "POST", "/warehouse/history", {**per, "limit": 100}, "extra"),
        ("— резерв —", None, "POST", "/adv/campaigns/report", {**per, "limit": 50}, "extra"),
        ("— резерв —", None, "POST", "/report/pnl/v2", {**per, "financialMod": False}, "extra"),
        ("— резерв —", None, "POST", "/rnp-report/v2/summary", per, "extra"),
        ("— резерв —", None, "POST", "/plan-fact/list", {"limit": 50}, "extra"),
        ("— резерв —", None, "POST", "/income/list", {}, "extra"),
        ("— резерв —", None, "POST", "/v1/self-buyout/records/list", {**per, "limit": 50}, "extra"),
    ]


def plan():
    """Окно выгрузки: конец — maxDate из фасетов (или сегодня-2), начало — на period_days назад.
    Плюс 'reload_days' последних дней перезаписываются: начисления доливаются с лагом."""
    cfg = {"to": (date.today() - timedelta(days=2)).isoformat(),
           "frm": (date.today() - timedelta(days=2 + int(ST.load()["period_days"]) - 1)).isoformat()}
    return cfg


def sync(cfg=None, force=False, keep_window=False, only=None, pages=None):
    """Синхронизация в фоне: один прогон за раз.

    keep_window=True — НЕ подменять окно значением из фасетов (нужно для загрузки
    произвольного периода из календаря). only=[названия шагов] — тянем только их.
    pages — сколько страниц таблицы товаров качать (по умолчанию из настроек)."""
    with _guard:
        if _status["running"] and not force:
            return {"started": False, "reason": "уже идёт прогон"}
        _status.update(running=True, started=datetime.now().isoformat(timespec="seconds"),
                       finished=None, error=None, done=0, calls=0,
                       total=len(_steps(cfg or plan())))
    t = threading.Thread(target=_run, args=(cfg, keep_window, only, pages), daemon=True)
    t.start()
    return {"started": True}


def _run(cfg=None, keep_window=False, only=None, pages=None):
    c, err = None, None
    try:
        cfg = cfg or plan()
        st = ST.load()
        c = TrueStatsClient(min_interval=float(st.get("min_interval", 1.05)),
                            save_raw=bool(st.get("save_raw", True)),
                            budget=int(st.get("budget_daily", 10000)))
        _say(f"период {cfg['frm']} → {cfg['to']} · бюджет {c.budget.limit}/сутки")

        # окно уточняем по фасетам, если они живые
        f = c.post("/reporting/facets", {"_dimensions": ["accounts", "accountTypes", "brands", "categories",
                                                         "groups", "legalEntities", "deliveryMethods"]},
                   tag="live_facets")
        mx = ((f.get("date") or {}).get("maxDate"))
        if mx and not keep_window:
            cfg["to"] = mx
            cfg["frm"] = (date.fromisoformat(mx) - timedelta(days=int(ST.load()["period_days"]) - 1)).isoformat()
        _put("02_facets.json", f)
        _say(f"свежие данные до {mx or cfg['to']} · окно {cfg['frm']} → {cfg['to']}"
             + (" · окно зафиксировано календарём" if keep_window else ""))
        if mx and keep_window and date.fromisoformat(cfg["to"]) > date.fromisoformat(mx):
            _say(f"※ TS ещё не посчитал {cfg['to']}: свежие данные до {mx} — часть дней придёт нулями")

        steps = _steps(cfg)
        if only:
            steps = [x for x in steps if x[0] in only or x[3] in only]
        if pages:
            ST.save({"products_pages": int(pages)})
        for title, fname, method, path, body, how in steps:
            with _guard:
                _status["done"] += 1
                _status["calls"] = c.budget.peek()
            try:
                if how == "paginate":
                    pages = max(1, int(ST.load().get("products_pages", 1)))
                    items, total = c.paginate(path, body, "byProduct", page_field="page", size=50,
                                              max_pages=pages, tag="live_products")
                    # первую страницу сохраняем как есть: в ней topFiveProducts, revenueStructure, stats
                    first = {}
                    ff = sorted((ROOT / "data" / "raw" / "truestats" / "live_products_p1").glob("*.json"))
                    ff = [x for x in ff if not x.name.endswith(".request.json")]
                    if ff:
                        first = json.loads(ff[-1].read_text(encoding="utf-8"))
                    resp = dict(first)
                    resp["byProduct"] = items
                    resp["pagination"] = {"total": total, "page": pages, "limit": 50}
                    resp["total"] = total
                    _say(f"{title}: {len(items)} из {total} артикулов "
                         f"({pages} стр. × 50; полный кабинет = {-(-int(total or 0)//50)} стр.)")
                elif how == "extra":
                    data = c.request(method, path, body=body, tag="live_" + path.strip("/").replace("/", "_"))
                    _put((path.strip("/").replace("/", "_") + ".json").lstrip("_"), data, EXTRA)
                    _say(f"{path} → сохранено в raw/live/extra/ (загрузчик — следующий шаг)")
                    continue
                else:
                    data = c.request(method, path, body=body, tag="live_" + fname.replace(".json", ""))
                    _say(f"{title}: ok")
                if fname:
                    _put(fname, data if how != "paginate" else resp)
            except Exception as e:
                _say(f"✗ {title or path}: {str(e)[:160]}")
                with _guard:
                    _status["log"].append(traceback.format_exc()[-400:])

        # разбор снапа в БД тем же кодом
        ingest.set_source(LIVE)
        res = ingest.run()
        with _guard:
            _status.update(mode="live", calls=c.budget.peek(),
                           finished=datetime.now().isoformat(timespec="seconds"))
        _say(f"разбор: {res['daily']['facts']} фактов · {res['kpi']['kpi']} KPI · "
             f"{res['products']['rows']} товаров · потрачено {c.calls} запросов")
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        _say("✗ прогон упал: " + err[:200])
    finally:
        with _guard:
            _status["running"] = False
            _status["finished"] = datetime.now().isoformat(timespec="seconds")
            _status["error"] = err
            if c:
                _status["calls"] = c.budget.peek()


if __name__ == "__main__":
    sync()
    import time
    while status()["running"]:
        time.sleep(3)
    print(json.dumps(status()["log"][-8:], ensure_ascii=False, indent=1))


def pull_daily(frm: str, to: str):
    """Один запрос TS aggregated-view/day за произвольное окно → ts_facts_daily.
    Это суточная база дашбордов: realisation/profit/заказы/реклама по дням."""
    out = {"window": [frm, to]}
    try:
        st = ST.load()
        c = TrueStatsClient(min_interval=float(st.get("min_interval", 1.05)),
                            save_raw=bool(st.get("save_raw", True)),
                            budget=int(st.get("budget_daily", 10000)))
        data = c.post("/reporting/aggregated-view/day",
                      {"dateFrom": frm, "dateTo": to, "financialMod": False}, tag="live_daily")
        rows = (data or {}).get("result") or []
        _put("04_aggregated_day.json", data)
        ingest.set_source(LIVE)
        import db as _db
        conn = _db.connect()
        try:
            res = ingest.load_daily(conn)
            conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES('daily_from',?)", (frm,))
            conn.execute("INSERT OR REPLACE INTO ts_meta(key,value) VALUES('daily_to',?)", (to,))
            conn.commit()
            days = [r.get("date") for r in rows if r.get("date")]
            out.update(ok=True, days=res.get("days", len(days)), facts=res.get("facts"),
                       got=[min(days), max(days)] if days else None,
                       constant=res.get("constant_over_days") or [])
        finally:
            conn.close()
    except Exception as e:
        out.update(ok=False, error=f"{type(e).__name__}: {str(e)[:200]}")
    return out
