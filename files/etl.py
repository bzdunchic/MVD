# -*- coding: utf-8 -*-
"""ETL: Ozon Seller API + Performance API -> SQLite.


Запуск (Windows 11 / любой Python 3.9+, зависимости не нужны):
    python etl.py --cabinet monill --date-from 2026-10-30 --date-to 2026-10-30
    python etl.py --cabinet all    --date-from 2026-10-01 --date-to 2026-10-30
    python etl.py --cabinet monill --date-from 2026-10-30 --date-to 2026-10-30 --force
    python etl.py --verify

Шаги: products -> sales+funnel (/v1/analytics/data) -> finance+payout
(/v1/finance/accrual/by-day) -> ads (Performance API).
Повторный запуск того же диапазона пропускается (sync_logs), если не --force.
Все ответы API сохраняются в data/raw/<cabinet>/. Логи — в data/logs/etl.log.
"""
import sys as _sys
for _s in (_sys.stdout, _sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import logging
import time
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import config
import database as db
from ozon_api import OzonPerformanceAPI, OzonSellerAPI, OzonAPIError
from parsers import parse_offer_id, parse_accrual, parse_perf_report

# Метрики /v1/analytics/data (проверено живым API 2026-10-30;
# невалидные метрики API молча отбрасывает, поэтому список жёстко фиксирован)
ANALYTICS_METRICS = ["revenue", "ordered_units", "returns", "session_view_pdp",
                     "hits_view", "hits_tocart", "session_view"]

ALL_SOURCES = ["products", "sales", "funnel", "finance", "postings",
             "ads", "stocks", "stocks_wh", "wh_an", "prices"]

log = logging.getLogger("etl")


# ------------------------------------------------------------
def setup_logging():
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(config.LOG_DIR / "etl.log", encoding="utf-8")],
    )


def daterange(d_from: str, d_to: str):
    a = date.fromisoformat(d_from)
    b = date.fromisoformat(d_to)
    while a <= b:
        yield a.isoformat()
        a += timedelta(days=1)


# ------------------------------------------------------------
# ШАГ 1. Товары: /v3/product/list + /v3/product/info/list -> products
# ------------------------------------------------------------
def sync_products(api: OzonSellerAPI, conn, cabinet) -> int:
    cid = int(cabinet["client_id"])
    # 1) список: sku + offer_id + product_id
    base = {}
    for items in api.product_list_all():
        for it in items:
            base[it["product_id"]] = {"sku": it["sku"], "offer_id": it["offer_id"]}
    log.info("[%s] product/list: %s товаров", cabinet["slug"], len(base))

    # 2) детали: баркоды, названия (батчи по 100)
    infos = api.product_info_list(list(base.keys()))

    rows = []
    now = db.utc_now()
    for info in infos:
        pid = info.get("id")
        item = base.get(pid)
        if not item:
            continue
        offer_id = info.get("offer_id") or item["offer_id"]
        parsed = parse_offer_id(offer_id)
        rows.append({
            "cabinet_id": cid,
            "sku": int(item["sku"]),
            "offer_id": offer_id,
            "model": parsed["model"],
            "color": parsed["color"],
            "size": parsed["size"],
            "barcode": ";".join(info.get("barcodes") or []),
            "product_id": pid,
            "name": (info.get("name") or "")[:500],
            "is_archived": 1 if info.get("is_archived") else 0,
            "is_archived_ozon": 1 if info.get("is_archived") else 0,
            "updated_at": now,
        })
    n = db.upsert_rows(conn, "products", ["cabinet_id", "sku"], rows)
    log.info("[%s] products: upsert %s строк", cabinet["slug"], n)
    return n


# ------------------------------------------------------------
# ШАГ 2. Продажи + воронка: /v1/analytics/data (sku + day)
# ------------------------------------------------------------
def sync_analytics(api: OzonSellerAPI, conn, cabinet, d_from: str, d_to: str):
    cid = int(cabinet["client_id"])
    data = api.analytics_data(d_from, d_to, ANALYTICS_METRICS, ["sku", "day"])
    log.info("[%s] analytics/data %s..%s: %s строк", cabinet["slug"], d_from, d_to, len(data))

    sales, funnel = [], []
    for row in data:
        dims = row.get("dimensions") or []
        if len(dims) < 2:
            continue
        try:
            sku = int(dims[0]["id"])
        except (ValueError, KeyError):
            continue
        day = str(dims[1].get("id", ""))[:10]
        if not day:
            continue
        m = row.get("metrics") or []
        vals = {name: (m[i] if i < len(m) else None) for i, name in enumerate(ANALYTICS_METRICS)}
        sales.append({
            "cabinet_id": cid, "sku": sku, "date": day,
            "revenue": vals["revenue"],
            "ordered_units": vals["ordered_units"],
            "returns_count": vals["returns"],
        })
        funnel.append({
            "cabinet_id": cid, "sku": sku, "date": day,
            "hits_view": vals["hits_view"],
            "hits_tocart": vals["hits_tocart"],
            "session_view": vals["session_view"],
            "session_view_pdp": vals["session_view_pdp"],
        })
    n1 = db.upsert_rows(conn, "sales", ["cabinet_id", "sku", "date"], sales)
    n2 = db.upsert_rows(conn, "funnel", ["cabinet_id", "sku", "date"], funnel)
    log.info("[%s] sales: %s, funnel: %s", cabinet["slug"], n1, n2)
    return n1 + n2


# ------------------------------------------------------------
# ШАГ 3. Финансы: /v1/finance/accrual/by-day -> finance + sales.payout
# ------------------------------------------------------------
def sync_finance_day(api: OzonSellerAPI, conn, cabinet, day: str) -> int:
    from parsers import accrual_events
    cid = int(cabinet["client_id"])
    agg = {}    # sku -> [commission, logistics, storage, ads, other, payout]
    events = []

    for accruals in api.finance_accrual_by_day(day):
        for acc in accruals:
            parsed = parse_accrual(acc, config.STORAGE_TYPE_IDS,
                                   config.LOGISTICS_TYPE_IDS,
                                   config.COMMISSION_TYPE_IDS,
                                   config.AD_TYPE_IDS)
            for sku, comm, logi, stor, ads, other, payout, _cab in parsed:
                a = agg.setdefault(sku, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
                a[0] += comm
                a[1] += logi
                a[2] += stor
                a[3] += ads
                a[4] += other
                a[5] += payout
            for ev in accrual_events(acc):
                ev["cabinet_id"] = cid
                events.append(ev)

    fin_rows, payout_rows = [], []
    for sku, (comm, logi, stor, ads, other, payout) in agg.items():
        fin_rows.append({"cabinet_id": cid, "sku": sku, "date": day,
                         "commission": round(comm, 2), "logistics": round(logi, 2),
                         "storage": round(stor, 2), "ads_cost": round(ads, 2),
                         "other_fees": round(other, 2)})
        if sku != 0:
            payout_rows.append({"cabinet_id": cid, "sku": sku, "date": day,
                                "payout": round(payout, 2)})
    n1 = db.upsert_rows(conn, "finance", ["cabinet_id", "sku", "date"], fin_rows)
    n2 = db.upsert_rows(conn, "sales", ["cabinet_id", "sku", "date"], payout_rows)

    # событийная таблица: пересоздаём день целиком (идемпотентно)
    conn.execute("DELETE FROM finance_events WHERE cabinet_id=? AND date=?", (cid, day))
    for ev in events:
        for k in ("sale_amount", "realiz", "commission", "logistics", "amount"):
            ev[k] = round(ev.get(k, 0.0), 4)
    db.upsert_rows(conn, "finance_events",
                   ["cabinet_id", "accrual_id", "sku", "event", "type_id"], events)
    log.info("[%s] finance %s: finance=%s, payout=%s, events=%s",
             cabinet["slug"], day, n1, n2, len(events))
    return n1


# ------------------------------------------------------------
# ШАГ 3b. Отправления со статусами: /v3/posting/fbo/list + /v4/posting/fbs/list
# ------------------------------------------------------------
def sync_postings_day(api: OzonSellerAPI, conn, cabinet, day: str) -> int:
    from parsers import status_group
    cid = int(cabinet["client_id"])
    p_rows, i_rows = [], []

    def collect(postings, scheme):
        for p in postings:
            num = p["posting_number"]
            in_proc = p.get("in_process_at") or p.get("created_at") or ""
            p_rows.append({
                "cabinet_id": cid, "posting_number": num, "scheme": scheme,
                "status": p.get("status", ""), "status_group": status_group(p.get("status", "")),
                "in_process_at": in_proc, "order_date": in_proc[:10],
                "shipment_date": (p.get("shipment_date") or "")[:10] or None,
            })
            for pr in p.get("products") or []:
                offer_id = pr.get("offer_id") or ""
                parsed = parse_offer_id(offer_id)
                price = pr.get("price") or {}
                i_rows.append({
                    "cabinet_id": cid, "posting_number": num,
                    "sku": int(pr.get("sku") or 0), "offer_id": offer_id,
                    "model": parsed["model"], "color": parsed["color"], "size": parsed["size"],
                    "quantity": int(pr.get("quantity") or 1),
                    "price": float(price.get("amount") or 0) if isinstance(price, dict) else float(price or 0),
                })

    for postings in api.postings_fbo(day):
        collect(postings, "fbo")
    for postings in api.postings_fbs(day):
        collect(postings, "fbs")

    n1 = db.upsert_rows(conn, "postings", ["cabinet_id", "posting_number"], p_rows)
    n2 = db.upsert_rows(conn, "posting_items", ["cabinet_id", "posting_number", "sku"], i_rows)
    groups = {}
    for r in p_rows:
        groups[r["status_group"]] = groups.get(r["status_group"], 0) + 1
    log.info("[%s] postings %s: %s отправлений %s, %s позиций",
             cabinet["slug"], day, n1, groups, n2)
    return n1


# ------------------------------------------------------------
# ШАГ 4. Реклама: Performance API -> ads
# ------------------------------------------------------------
def active_skus(conn, cabinet) -> list:
    """SKU, не исключённые архивацией (экономия лимитов API)."""
    return [r[0] for r in conn.execute(
        "SELECT sku FROM products WHERE cabinet_id=? "
        "AND COALESCE(is_archived_ozon,0)=0 AND COALESCE(is_archived_local,0)=0",
        (int(cabinet["client_id"]),))]


def sync_stocks(api: OzonSellerAPI, conn, cabinet) -> int:
    cid = int(cabinet["client_id"])
    skus = active_skus(conn, cabinet)
    if not skus:
        return 0
    now = db.utc_now()
    pid2sku = {r[0]: r[1] for r in conn.execute(
        "SELECT product_id, sku FROM products WHERE cabinet_id=?", (cid,))}
    rows = []
    for it in api.product_stocks(skus):
        for st in it.get("stocks") or []:
            sku = int(st.get("sku") or pid2sku.get(it.get("product_id")) or 0)
            if not sku:
                continue
            rows.append({"cabinet_id": cid, "sku": sku,
                         "wh_type": (st.get("type") or "fbo").lower(),
                         "quantity": int(st.get("present") or st.get("quantity") or 0),
                         "reserved": int(st.get("reserved") or 0),
                         "updated_at": now})
    n = db.upsert_rows(conn, "stocks", ["cabinet_id", "sku", "wh_type"], rows)
    log.info("[%s] stocks: upsert %s строк", cabinet["slug"], n)
    return n


def sync_wh_an(api: OzonSellerAPI, conn, cabinet) -> int:
    """Остатки ФБО по именам складов (analytics stock_on_warehouses). Только чтение Ozon."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cid = cabinet["client_id"]
    db.init_db(conn)
    rows = []
    for r in api.stock_on_warehouses():
        rows.append({"cabinet_id": cid, "sku": r.get("sku"),
                     "warehouse_name": r.get("warehouse_name") or "?",
                     "qty": r.get("free_to_sell_amount") or 0,
                     "reserved": r.get("reserved_amount") or 0,
                     "promised": r.get("promised_amount") or 0,
                     "item_code": r.get("item_code") or "",
                     "item_name": r.get("item_name") or "", "updated_at": now})
    conn.execute("DELETE FROM stocks_wh_an WHERE cabinet_id=?", (cid,))
    db.upsert_rows(conn, "stocks_wh_an",
                   ["cabinet_id", "sku", "warehouse_name"], rows)
    conn.commit()
    log.info("[%s] wh_an: строк %s", cabinet["slug"], len(rows))
    return len(rows)


def sync_stocks_wh(api: OzonSellerAPI, conn, cabinet) -> int:
    """Остатки по складам (ФБО чанками + ФБС) и справочник складов. Только чтение Ozon."""
    import json as _json
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cid = cabinet["client_id"]
    db.init_db(conn)
    whs = api.warehouse_list() or []
    wrows = []
    for w in whs:
        addr = ((w.get("address_info") or {}).get("address") or "")
        parts = [p.strip() for p in addr.split(",")]
        city = parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 else "")
        wrows.append({"warehouse_id": w["warehouse_id"], "name": w.get("name") or "",
                      "city": city, "wh_type": "fbs", "updated_at": now})
    mpath = Path(__file__).resolve().parent / "wh_names.json"
    mp = {}
    if mpath.exists():
        try:
            mp = {int(k): v for k, v in _json.loads(
                mpath.read_text(encoding="utf-8")).items() if not k.startswith("_")}
        except Exception as e:                                     # noqa: BLE001
            log.warning("wh_names.json не читается: %s", e)
    rows = []
    wh_names_from_api = {}
    skus = [r[0] for r in conn.execute(
        "SELECT sku FROM stocks WHERE cabinet_id=? AND wh_type='fbo' AND quantity>0", (cid,))]
    fbo_ids = set()
    for it in api.stocks_fbo_by_warehouse(skus):
        wid = it.get("warehouse_id") or 0
        if not wid:
            continue
        fbo_ids.add(wid)
        rows.append({"cabinet_id": cid, "sku": it.get("sku"), "wh_type": "fbo",
                     "warehouse_id": wid, "quantity": it.get("present") or 0,
                     "reserved": it.get("reserved") or 0, "updated_at": now})
    if len(whs) == 1:
        wid = whs[0]["warehouse_id"]
        for r in conn.execute("SELECT sku, quantity, reserved FROM stocks "
                              "WHERE cabinet_id=? AND wh_type='fbs' AND quantity>0", (cid,)):
            rows.append({"cabinet_id": cid, "sku": r["sku"], "wh_type": "fbs",
                         "warehouse_id": wid, "quantity": r["quantity"],
                         "reserved": r["reserved"], "updated_at": now})
    else:
        fbs_skus = [r[0] for r in conn.execute(
            "SELECT sku FROM stocks WHERE cabinet_id=? AND wh_type='fbs' AND quantity>0", (cid,))]
        for it in api.stocks_fbs_by_warehouse(fbs_skus):
            wid = it.get("warehouse_id") or 0
            if not wid:
                continue
            nm = it.get("warehouse_name")
            if nm:
                wh_names_from_api[wid] = nm
            rows.append({"cabinet_id": cid, "sku": it.get("sku"), "wh_type": "fbs",
                         "warehouse_id": wid, "quantity": it.get("present") or 0,
                         "reserved": it.get("reserved") or 0, "updated_at": now})
    for wid, nm in wh_names_from_api.items():
        if wid not in {w["warehouse_id"] for w in wrows}:
            wrows.append({"warehouse_id": wid, "name": nm, "city": "",
                          "wh_type": "fbs", "updated_at": now})
    have = {w["warehouse_id"] for w in wrows}
    for wid in sorted(fbo_ids - have):
        nm = mp.get(wid)
        wrows.append({"warehouse_id": wid,
                      "name": (nm[0] if nm else "FBO " + str(wid)[-6:]),
                      "city": (nm[1] if nm else ""), "wh_type": "fbo", "updated_at": now})
    conn.execute("DELETE FROM stocks_wh WHERE cabinet_id=?", (cid,))
    db.upsert_rows(conn, "stocks_wh",
                   ["cabinet_id", "sku", "wh_type", "warehouse_id"], rows)
    db.upsert_rows(conn, "warehouses", ["warehouse_id"], wrows)
    conn.commit()
    log.info("[%s] stocks_wh: строк %s, складов %s", cabinet["slug"], len(rows), len(wrows))
    return len(rows)


def sync_prices(api: OzonSellerAPI, conn, cabinet) -> int:
    cid = int(cabinet["client_id"])
    skus = active_skus(conn, cabinet)
    if not skus:
        return 0
    now = db.utc_now()
    pid2sku = {r[0]: r[1] for r in conn.execute(
        "SELECT product_id, sku FROM products WHERE cabinet_id=?", (cid,))}
    rows = []
    for it in api.product_prices(skus):
        pr = it.get("price") or {}
        sku = int(it.get("sku") or pid2sku.get(it.get("product_id")) or 0)
        if not sku:
            continue
        pidx = it.get("price_indexes") or {}
        pi_ext = pidx.get("external_index_data") or {}
        pi_ozon = pidx.get("ozon_index_data") or {}
        pi_self = pidx.get("self_marketplaces_index_data") or {}
        price = float(pr.get("price") or pr.get("marketing_price") or 0)
        rows.append({"cabinet_id": cid, "sku": sku,
                     "price": price,
                     "promo_price": float(pr.get("min_price") or 0),
                     "rrp_price": float(pr.get("old_price") or 0),
                     "net_price": float(pr.get("net_price") or 0),
                     "comp_min": float(pi_ext.get("min_price") or 0),
                     "vat": float(pr.get("vat") or 0),
                     "idx_ozon": float(pi_ozon.get("price_index_value") or 0),
                     "idx_ext": float(pi_ext.get("price_index_value") or 0),
                     "idx_self": float(pi_self.get("price_index_value") or 0),
                     "comp_ozon": float(pi_ozon.get("min_price") or 0),
                     "comp_self": float(pi_self.get("min_price") or 0),
                     "updated_at": now})
    n = db.upsert_rows(conn, "prices", ["cabinet_id", "sku"], rows)
    # v2.3.0: история индекса цен (append-only, для тренда)
    hist = [{"cabinet_id": cid, "sku": r["sku"], "ts": now,
             "idx_ozon": r["idx_ozon"], "idx_ext": r["idx_ext"], "idx_self": r["idx_self"],
             "comp_ozon": r["comp_ozon"], "comp_ext": r["comp_min"],
             "comp_self": r["comp_self"], "price": r["price"]} for r in rows]
    if hist:
        conn.executemany(
            "INSERT INTO price_index_history (cabinet_id, sku, ts, idx_ozon, idx_ext, "
            "idx_self, comp_ozon, comp_ext, comp_self, price) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [tuple(h[c] for c in ("cabinet_id", "sku", "ts", "idx_ozon", "idx_ext",
                                  "idx_self", "comp_ozon", "comp_ext", "comp_self", "price"))
             for h in hist])
        conn.commit()
    log.info("[%s] prices: upsert %s строк (idx ext>0: %s)", cabinet["slug"], n,
             sum(1 for r in rows if r["idx_ext"] > 0))
    return n


def sync_ads(conn, cabinet, d_from: str, d_to: str, campaign_limit: int) -> int:
    """Performance API -> ads.

    Отбор кампаний (чтобы не дёргать сотни пустых отчётов):
      * REF_VK — исключаем (внешний трафик VK, не маркетплейс-расход);
      * SKU/BANNER/SEARCH_PROMO и пр. — берём в любом состоянии, включая архивные;
      * расход > 0 по CSV получает приоритет при лимите кампаний;
      * исторический расход остановленных кампаний больше не теряется.
    """
    cid = int(cabinet["client_id"])
    perf = OzonPerformanceAPI(cabinet, config.RAW_DIR)
    campaigns = perf.campaigns()

    spend_map = {}
    try:
        spend_map = perf.product_campaigns_spend()
    except Exception as e:                                   # noqa: BLE001
        log.warning("[%s] не удалось получить CSV-сводку кампаний: %s", cabinet["slug"], e)

    # v2.7.4: берём ВСЕ небренд-кампании кроме REF_VK, в ЛЮБОМ состоянии (running/archived/inactive),
    # т.к. исторический расход есть и у остановленных кампаний. Приоритет — тем, у кого расход>0 по CSV.
    # Старый гейт "state==RUNNING и SKU spend>0" обнулял историю (у Monill ads=0 за все месяцы).
    nonvk = [c for c in campaigns if c.get("advObjectType") != "REF_VK"]
    nonvk.sort(key=lambda c: (0 if spend_map.get(str(c["id"]), 0.0) > 0 else 1, str(c["id"])))
    selected = [str(c["id"]) for c in nonvk]
    if campaign_limit > 0:
        selected = selected[:campaign_limit]
    log.info("[%s] perf: всего кампаний %s, небренд-REF_VK %s, отобрано %s (расход>0 по CSV: %s)",
             cabinet["slug"], len(campaigns), len(nonvk), len(selected),
             sum(1 for v in spend_map.values() if v > 0))

    total = 0
    # Отчёты у Ozon асинхронные. Раньше каждый батч ждал своей готовности
    # последовательно: 25 батчей × до 240 с = «зависание» на шаг ads.
    # Теперь сначала отправляем ВСЕ батчи (площадка готовит их параллельно),
    # затем опрашиваем по кругу — общее время ≈ времени самого долгого отчёта.
    batches = [selected[i:i + 10] for i in range(0, len(selected), 10)]
    pending = []
    # Сама отправка отчёта у Ozon занимает ~20–30 с. Последовательно 25 батчей
    # давали 5–10 минут «тишины». Отправляем в 4 потока — площадка считает их
    # параллельно, лимит на число одновременных отчётов не нарушается.
    from concurrent.futures import ThreadPoolExecutor

    def _submit(item):
        i, batch = item
        try:
            return i, perf.submit_statistics(batch, d_from, d_to)
        except OzonAPIError as e:
            log.warning("[%s] perf батч %s не отправлен: %s", cabinet["slug"], i, e)
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        for res in pool.map(_submit, list(enumerate(batches))):
            if res:
                pending.append(res)
    pending.sort()
    log.info("[%s] perf: отправлено отчётов %s из %s", cabinet["slug"], len(pending), len(batches))
    deadline = time.monotonic() + 900              # общий потолок на шаг рекламы
    done_batches = set()
    while pending and time.monotonic() < deadline:
        still = []
        for i, uuid in pending:
            if i in done_batches:
                continue
            try:
                st = perf.report_state(uuid)
            except OzonAPIError as e:
                log.warning("[%s] perf состояние %s: %s", cabinet["slug"], uuid, e)
                continue
            if st in ("ERROR", "FAILED"):
                done_batches.add(i)
                continue
            if st != "OK":
                still.append((i, uuid))
                continue
            try:
                report = perf.get_report(uuid)
            except OzonAPIError as e:
                log.warning("[%s] perf отчёт %s ошибка: %s", cabinet["slug"], uuid, e)
                done_batches.add(i)
                continue
            done_batches.add(i)
            total += _ads_store(conn, perf, cabinet, report, d_from, d_to)
        pending = still
        if pending:
            log.info("[%s] perf: готово %s/%s отчётов", cabinet["slug"],
                     len(done_batches), len(batches))
            time.sleep(5)
    if pending:
        log.warning("[%s] perf: %s отчётов не успели за отведённое время",
                    cabinet["slug"], len(pending))
    log.info("[%s] ads: upsert %s строк", cabinet["slug"], total)
    return total


def _ads_store(conn, perf, cabinet, report, d_from, d_to) -> int:
    """Разбор и запись одного готового perf-отчёта."""
    cid = int(cabinet["client_id"])
    rows = parse_perf_report(report, d_from, d_to)
    ads_rows = [{"cabinet_id": cid, "campaign_id": c_id, "date": d, "sku": sku,
                 "views": views, "clicks": clicks, "ctr": ctr,
                 "cost": cost, "orders": orders, "orders_money": omoney}
                for (c_id, d, sku, views, clicks, ctr, cost, orders, omoney) in rows]
    return db.upsert_rows(conn, "ads",
                          ["cabinet_id", "campaign_id", "date", "sku"], ads_rows)


# ------------------------------------------------------------
# Колбэк прогресса: веб-приложение подставляет сюда свою функцию, чтобы
# в интерфейсе было видно ТЕКУЩИЙ ШАГ, а не только «кабинет 1 из 7».
PROGRESS = None


def _progress(text):
    log.info("%s", text)
    if PROGRESS:
        try:
            PROGRESS(text)
        except Exception:
            pass


def run_cabinet(cabinet, d_from, d_to, sources, force, ads_limit):
    if sources is None:
        sources = list(ALL_SOURCES)
    conn = db.get_conn()
    db.init_db(conn)
    api = OzonSellerAPI(cabinet, config.RAW_DIR, min_interval=config.RATE_LIMIT_DEFAULT)
    cid = int(cabinet["client_id"])
    results = {}

    def step(source, fn, df=d_from, dt=d_to):
        _progress(f"{cabinet['slug']}: {source} {df}..{dt}")
        if not force and db.already_synced(conn, cid, source, df, dt):
            log.info("[%s] %s %s..%s — уже синхронизировано, пропуск",
                     cabinet["slug"], source, df, dt)
            results[source] = "SKIPPED"
            return
        api.raw_files.clear()
        try:
            n = fn()
            db.log_sync(conn, cid, source, df, dt, n, "OK",
                        raw_files=list(api.raw_files))
            results[source] = n
        except Exception as e:                          # noqa: BLE001
            log.exception("[%s] %s ошибка", cabinet["slug"], source)
            try:
                db.log_sync(conn, cid, source, df, dt, 0, "ERROR", str(e),
                            raw_files=list(api.raw_files))
            except Exception:
                pass
            results[source] = f"ERROR: {e}"
            # Повреждение SQLite — не продолжаем писать в больную БД.
            if "malformed" in str(e).lower() or "disk i/o" in str(e).lower():
                raise RuntimeError(f"БД повреждена/недоступна на шаге {source}: {e}. "
                                   "Синк остановлен. Запустите tools/db_doctor.py.") from e

    if "products" in sources:
        step("products", lambda: sync_products(api, conn, cabinet))

    if {"sales", "funnel"} & set(sources):
        step("sales_funnel", lambda: sync_analytics(api, conn, cabinet, d_from, d_to))

    if "finance" in sources:
        for day in daterange(d_from, d_to):
            step(f"finance", lambda d=day: sync_finance_day(api, conn, cabinet, d),
                 df=day, dt=day)

    if "postings" in sources:
        for day in daterange(d_from, d_to):
            step("postings", lambda d=day: sync_postings_day(api, conn, cabinet, d),
                 df=day, dt=day)

    if "stocks" in sources:
        step("stocks", lambda: sync_stocks(api, conn, cabinet))
    if "stocks_wh" in sources:
        step("stocks_wh", lambda: sync_stocks_wh(api, conn, cabinet))
    if "wh_an" in sources:
        step("wh_an", lambda: sync_wh_an(api, conn, cabinet))
    if "prices" in sources:
        step("prices", lambda: sync_prices(api, conn, cabinet))
    if "ads" in sources:
        def _ads():
            api.raw_files.clear()
            n = sync_ads(conn, cabinet, d_from, d_to, ads_limit)
            return n
        step("ads", _ads)

    conn.close()
    return results


def verify():
    """Контроль целостности: дубли, парсинг моделей, итоги по таблицам."""
    conn = db.get_conn()
    lines = ["=== ПРОВЕРКА БД ===", f"Счётчики: {db.table_counts(conn)}"]

    for t, cols in (("sales", "cabinet_id, sku, date"),
                    ("funnel", "cabinet_id, sku, date"),
                    ("finance", "cabinet_id, sku, date"),
                    ("products", "cabinet_id, sku")):
        dup = conn.execute(
            f"SELECT {cols}, COUNT(*) c FROM {t} GROUP BY {cols} HAVING c > 1").fetchall()
        lines.append(f"Дубли в {t}: {len(dup)}")

    no_model = conn.execute(
        "SELECT COUNT(*) FROM products WHERE model IS NULL OR model=''").fetchone()[0]
    total_p = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    lines.append(f"products: {total_p} всего, без модели: {no_model}")

    sample = conn.execute(
        "SELECT offer_id, model, color, size FROM products "
        "ORDER BY RANDOM() LIMIT 8").fetchall()
    lines.append("Пример парсинга offer_id -> (модель | цвет | размер):")
    for r in sample:
        lines.append(f"  {r['offer_id']}  ->  {r['model']} | {r['color']} | {r['size']}")

    models = conn.execute(
        "SELECT cabinet_id, COUNT(DISTINCT model) FROM products GROUP BY cabinet_id").fetchall()
    lines.append(f"Уникальных моделей по кабинетам: {[tuple(m) for m in models]}")

    text = "\n".join(lines)
    (config.LOG_DIR / "verify.log").write_text(text + "\n", encoding="utf-8")
    print(text)


# ------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="ETL Ozon -> SQLite")
    ap.add_argument("--cabinet", help="slug кабинета (monill/detsky_boom/vioteks) или all")
    ap.add_argument("--date-from", help="YYYY-MM-DD")
    ap.add_argument("--date-to", help="YYYY-MM-DD")
    ap.add_argument("--sources", default=",".join(ALL_SOURCES),
                    help="products,sales,funnel,finance,ads")
    ap.add_argument("--force", action="store_true", help="игнорировать sync_logs")
    ap.add_argument("--ads-campaign-limit", type=int, default=100,
                    help="макс. число рекламных кампаний для выгрузки (0 = не грузить)")
    ap.add_argument("--verify", action="store_true", help="проверка БД и выход")
    args = ap.parse_args()

    setup_logging()

    if args.verify:
        verify()
        return

    if not (args.cabinet and args.date_from and args.date_to):
        ap.error("нужны --cabinet, --date-from, --date-to (или --verify)")

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    cabinets = config.CABINETS if args.cabinet.lower() == "all" \
        else [config.get_cabinet(args.cabinet)]

    started = datetime.now()
    summary = []
    for cab in cabinets:
        res = run_cabinet(cab, args.date_from, args.date_to, sources,
                          args.force, args.ads_campaign_limit)
        summary.append(f"{cab['slug']}: {res}")
        print(summary[-1])

    log.info("ETL завершён за %s", datetime.now() - started)
    print(f"Готово за {datetime.now() - started}. Лог: {config.LOG_DIR / 'etl.log'}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
