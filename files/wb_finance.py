# -*- coding: utf-8 -*-
"""NEXORA v3.0 — ФИНАНСЫ WILDBERRIES (новый контур, аналог Ozon ETL).

Источники (все read-only):
  1. finance-api /api/finance/v1/sales-reports/list      — реестр еженедельных отчётов
  2. finance-api /api/finance/v1/sales-reports/detailed/{reportId} — построчный отчёт
  3. advert-api  /adv/v1/upd                             — фактические списания на рекламу
  4. seller-analytics /api/v1/warehouse_remains          — остатки, ВКЛЮЧАЯ статусы
     («В пути до получателей», «В пути возвраты на склад WB», «Всего находится на складах»)

Принцип проекта (правило №1): ничего не калибруем под эталон. Считаем по документам
площадки и показываем контрольное тождество, чтобы расхождение было видно, а не спрятано.

Контроль WB (официальная формула выплаты):
  bankPaymentSum = forPaySum − deliveryServiceSum − paidStorageSum − paidAcceptanceSum
                   − penaltySum − deductionSum − additionalPaymentSum − paymentSchedule
                   − (cashbackAmount + cashbackCommissionChange)

Важно про рекламу: списания /adv/v1/upd могут УЖЕ сидеть в deductionSum отчёта.
Поэтому реклама НЕ вычитается из выплаты повторно: модуль считает пересечение
и отдаёт флаг ads_inside_deduction, а в прибыль реклама попадает ровно один раз.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

FIN = "https://finance-api.wildberries.ru"
ADV = "https://advert-api.wildberries.ru"
AN = "https://seller-analytics-api.wildberries.ru"

# Поля построчного отчёта, которые реально нужны для экономики.
# Полный отчёт без fields весит сотни мегабайт — так делать нельзя.
DETAIL_FIELDS = [
    "reportId", "rrdId", "nmId", "sku", "vendorCode", "techSize", "subjectName",
    "brandName", "title", "quantity", "retailAmount", "retailPrice", "retailPriceWithDisc",
    "commissionPercent", "ppvzSalesCommission", "forPay", "acquiringFee",
    "deliveryAmount", "returnAmount", "deliveryService", "rebillLogisticCost",
    "paidStorage", "paidAcceptance", "penalty", "deduction", "additionalPayment",
    "sellerOperName", "docTypeName", "orderDt", "saleDt", "rrDate", "spp",
    "cashbackAmount", "cashbackDiscount", "cashbackCommissionChange", "paymentSchedule",
    "officeName", "currency", "reportType",
]

# Строковые денежные поля WB → Decimal-совместимый float
MONEY_FIELDS = {
    "retailAmount", "retailPrice", "retailPriceWithDisc", "ppvzSalesCommission",
    "forPay", "acquiringFee", "deliveryService", "rebillLogisticCost", "paidStorage",
    "paidAcceptance", "penalty", "deduction", "additionalPayment",
    "cashbackAmount", "cashbackDiscount", "cashbackCommissionChange", "paymentSchedule",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS wb_fin_reports(
    cabinet_id INTEGER, report_id INTEGER, date_from TEXT, date_to TEXT,
    report_type INTEGER, currency TEXT,
    retail_amount REAL, for_pay REAL, delivery REAL, storage REAL, acceptance REAL,
    penalty REAL, deduction REAL, additional REAL, bank_payment REAL,
    cashback_amount REAL, cashback_commission REAL, payment_schedule REAL,
    control_delta REAL, rows_loaded INTEGER, loaded_at TEXT,
    PRIMARY KEY(cabinet_id, report_id));

CREATE TABLE IF NOT EXISTS wb_fin_rows(
    cabinet_id INTEGER, report_id INTEGER, rrd_id INTEGER,
    nm_id INTEGER, barcode TEXT, vendor_code TEXT, size TEXT, model TEXT, color TEXT,
    oper TEXT, doc_type TEXT, sale_dt TEXT, order_dt TEXT, rr_date TEXT,
    qty INTEGER, retail_amount REAL, commission REAL, acquiring REAL,
    for_pay REAL, delivery REAL, storage REAL, acceptance REAL,
    penalty REAL, deduction REAL, additional REAL, spp REAL,
    warehouse TEXT, report_type INTEGER,
    PRIMARY KEY(cabinet_id, rrd_id));
CREATE INDEX IF NOT EXISTS idx_wbfin_model ON wb_fin_rows(cabinet_id, model, rr_date);
CREATE INDEX IF NOT EXISTS idx_wbfin_date ON wb_fin_rows(cabinet_id, rr_date);

CREATE TABLE IF NOT EXISTS wb_ads_daily(
    cabinet_id INTEGER, date TEXT, advert_id INTEGER, camp_name TEXT,
    payment_type TEXT, amount REAL, PRIMARY KEY(cabinet_id, date, advert_id));

CREATE TABLE IF NOT EXISTS wb_stock_status(
    cabinet_id INTEGER, barcode TEXT, nm_id INTEGER, vendor_code TEXT, size TEXT,
    model TEXT, color TEXT, bucket TEXT, warehouse TEXT, qty INTEGER,
    updated_at TEXT, PRIMARY KEY(cabinet_id, barcode, bucket, warehouse));
CREATE INDEX IF NOT EXISTS idx_wbst_model ON wb_stock_status(cabinet_id, model);

CREATE TABLE IF NOT EXISTS wb_fin_state(
    cabinet_id INTEGER PRIMARY KEY, last_from TEXT, last_to TEXT,
    last_run TEXT, status TEXT, message TEXT);
"""

# Категории остатков WB. Это то, чего раньше не хватало: товар «в пути» —
# тоже актив бизнеса, но продавать его нельзя, поэтому он идёт отдельной строкой.
BUCKET_SELLABLE = "на складе (доступно)"
BUCKET_TO_CLIENT = "в пути до клиента"
BUCKET_RETURN = "возвращается на склад"
BUCKET_TOTAL = "всего на складах WB"
BUCKET_OTHER = "прочее"


def classify_bucket(warehouse_name: str) -> str:
    """Раскладывает имя «склада» WB по экономическим корзинам."""
    w = (warehouse_name or "").strip().lower()
    if "в пути до получ" in w or "в пути к клиент" in w:
        return BUCKET_TO_CLIENT
    if "возврат" in w and "в пути" in w:
        return BUCKET_RETURN
    if "всего находится на складах" in w or "всего на складах" in w:
        return BUCKET_TOTAL
    if not w:
        return BUCKET_OTHER
    return BUCKET_SELLABLE


def _num(v) -> float:
    if v is None or v == "":
        return 0.0
    try:
        return float(str(v).replace(",", ".").replace("\u00a0", "").replace(" ", ""))
    except (TypeError, ValueError):
        return 0.0


class WBFinanceClient:
    """Тонкий HTTP-клиент финансовых методов WB с уважением к лимитам."""

    def __init__(self, token: str, timeout: int = 120, retries: int = 4):
        self.token = token
        self.timeout = timeout
        self.retries = retries
        self._last = {}

    def _call(self, url: str, body=None, min_interval: float = 1.0, key: str = None):
        key = key or urllib.parse.urlsplit(url).path
        wait = min_interval - (time.monotonic() - self._last.get(key, 0.0))
        if wait > 0:
            time.sleep(wait)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": self.token, "Accept": "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        last = None
        for attempt in range(self.retries):
            self._last[key] = time.monotonic()
            req = urllib.request.Request(url, data=data, headers=headers,
                                         method="POST" if data else "GET")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    if r.status == 204:
                        return []
                    raw = r.read()
                    return json.loads(raw.decode("utf-8")) if raw else []
            except urllib.error.HTTPError as e:
                body_txt = e.read().decode("utf-8", "replace")[:300]
                if e.code in (429, 500, 502, 503, 504) and attempt < self.retries - 1:
                    hdr = e.headers.get("X-Ratelimit-Retry") or e.headers.get("Retry-After")
                    delay = _num(hdr) or min(60, 2 ** attempt * 3)
                    time.sleep(max(1.0, delay))
                    last = RuntimeError(f"WB HTTP {e.code}: {body_txt}")
                    continue
                raise RuntimeError(f"WB HTTP {e.code}: {body_txt}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < self.retries - 1:
                    time.sleep(min(30, 2 ** attempt * 2))
                    last = e
                    continue
                raise
        raise last or RuntimeError("WB: неизвестная ошибка запроса")

    # --- отчёты реализации ---
    def reports_list(self, date_from: str, date_to: str, period: str = "weekly") -> list:
        out, offset = [], 0
        while True:
            page = self._call(FIN + "/api/finance/v1/sales-reports/list",
                              {"dateFrom": date_from, "dateTo": date_to,
                               "limit": 100, "offset": offset, "period": period},
                              min_interval=61.0, key="fin_list")
            if not page:
                break
            out.extend(page)
            if len(page) < 100:
                break
            offset += 100
            if offset > 5000:
                break
        return out

    def detailed(self, report_id: int, max_pages: int = 4000):
        """Генератор страниц построчного отчёта. Пагинация по rrdId до HTTP 204."""
        rrd = 0
        for _ in range(max_pages):
            page = self._call(FIN + f"/api/finance/v1/sales-reports/detailed/{report_id}",
                              {"rrdId": rrd, "limit": 100000, "fields": DETAIL_FIELDS},
                              min_interval=61.0, key="fin_detail")
            if not page:
                return
            yield page
            rrd = max(int(r.get("rrdId") or 0) for r in page)
            if len(page) < 1:
                return

    # --- реклама ---
    def ads_upd(self, date_from: str, date_to: str) -> list:
        q = urllib.parse.urlencode({"from": date_from, "to": date_to})
        return self._call(ADV + "/adv/v1/upd?" + q, min_interval=1.0, key="adv_upd") or []

    # --- остатки со статусами ---
    def warehouse_remains(self, poll_seconds: int = 180) -> list:
        # groupBySize/Brand/Subject дают размер и бренд в ответе (без них — только
        # штрихкод, и остатки невозможно разложить по моделям).
        r = self._call(AN + "/api/v1/warehouse_remains?groupByBarcode=true"
                            "&groupBySize=true&groupByBrand=true&groupBySubject=true",
                       min_interval=1.0, key="wh_remains")
        task = (r or {}).get("data", {}).get("taskId")
        if not task:
            return []
        deadline = time.monotonic() + poll_seconds
        while time.monotonic() < deadline:
            st = self._call(AN + f"/api/v1/warehouse_remains/tasks/{task}/status",
                            min_interval=1.0, key="wh_status")
            status = (st or {}).get("data", {}).get("status")
            if status == "done":
                return self._call(
                    AN + f"/api/v1/warehouse_remains/tasks/{task}/download",
                    min_interval=1.0, key="wh_download") or []
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"WB отчёт остатков: {status}")
            time.sleep(5)
        raise RuntimeError("WB отчёт остатков не успел сформироваться")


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


def _split(vendor_code: str, parsers=None):
    """Модель/цвет из артикула WB — тем же парсером, что и остальной проект."""
    if parsers is None:
        try:
            import parsers as parsers  # noqa
        except Exception:
            return (vendor_code or "", "")
    try:
        m, c = parsers.split_model_color(vendor_code or "")
        return (parsers.display_model(m or vendor_code or ""), c or "")
    except Exception:
        return (vendor_code or "", "")


def ingest_ads(conn, cabinet_id: int, client: WBFinanceClient,
               date_from: str, date_to: str) -> dict:
    rows = client.ads_upd(date_from, date_to)
    agg = defaultdict(lambda: {"amount": 0.0, "name": "", "pay": ""})
    for r in rows:
        day = str(r.get("updTime") or "")[:10]
        if not day or day < date_from or day > date_to:
            continue
        k = (day, int(r.get("advertId") or 0))
        agg[k]["amount"] += _num(r.get("updSum"))
        agg[k]["name"] = r.get("campName") or ""
        agg[k]["pay"] = r.get("paymentType") or ""
    conn.execute("DELETE FROM wb_ads_daily WHERE cabinet_id=? AND date BETWEEN ? AND ?",
                 (cabinet_id, date_from, date_to))
    conn.executemany(
        "INSERT OR REPLACE INTO wb_ads_daily(cabinet_id,date,advert_id,camp_name,payment_type,amount)"
        " VALUES(?,?,?,?,?,?)",
        [(cabinet_id, d, a, v["name"], v["pay"], round(v["amount"], 2))
         for (d, a), v in agg.items()])
    conn.commit()
    return {"rows": len(agg), "amount": round(sum(v["amount"] for v in agg.values()), 2)}


def ingest_stocks(conn, cabinet_id: int, client: WBFinanceClient) -> dict:
    """Остатки WB по корзинам, включая «в пути» и «возвращается»."""
    data = client.warehouse_remains()
    now = dt.datetime.now().isoformat(timespec="seconds")
    # Метод остатков не отдаёт артикул продавца — модель/цвет берём из каталога
    # (products) по штрихкоду. Без этого остатки не группируются по моделям.
    catalog = {}
    try:
        for r in conn.execute(
                "SELECT barcode, offer_id, model, color, size FROM products WHERE cabinet_id=?",
                (cabinet_id,)):
            for bc in str(r["barcode"] or "").split(";"):
                bc = bc.strip()
                if bc:
                    catalog[bc] = (r["model"] or "", r["color"] or "", r["size"] or "")
    except Exception:
        catalog = {}
    # Второй источник — сквозной каталог карточек (content-api). Он полнее:
    # products наполняется синхронизацией Ozon-контура и для части кабинетов WB
    # пуст, из-за чего десятки тысяч штук остатков оставались «без модели».
    try:
        for r in conn.execute(
                "SELECT barcode, model, color, size FROM catalog_barcodes "
                "WHERE cabinet_id=? AND marketplace='wb'", (cabinet_id,)):
            bc = str(r["barcode"] or "").strip()
            if bc and bc not in catalog:
                catalog[bc] = (r["model"] or "", r["color"] or "", r["size"] or "")
    except Exception:
        pass
    rows = []
    for item in data:
        bc = str(item.get("barcode") or "")
        model, color = _split(item.get("vendorCode") or "")
        cat = catalog.get(bc)
        if cat:
            model = model or cat[0]
            color = color or cat[1]
        size = str(item.get("techSize") or (cat[2] if cat else "") or "")
        for wh in item.get("warehouses") or []:
            qty = int(wh.get("quantity") or 0)
            if not qty:
                continue
            name = wh.get("warehouseName") or ""
            rows.append((cabinet_id, bc, int(item.get("nmId") or 0),
                         item.get("vendorCode") or "", size,
                         model, color, classify_bucket(name), name, qty, now))
    conn.execute("DELETE FROM wb_stock_status WHERE cabinet_id=?", (cabinet_id,))
    conn.executemany(
        "INSERT OR REPLACE INTO wb_stock_status(cabinet_id,barcode,nm_id,vendor_code,size,"
        "model,color,bucket,warehouse,qty,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    buckets = defaultdict(int)
    for r in rows:
        buckets[r[7]] += r[9]
    # Контроль WB: именованные склады + «Склад WB РФ» = «Всего находится на складах».
    # Проверено на полном срезе кабинета (2887 ШК, расхождений 0). Товары «в пути»
    # в этот итог НЕ входят — поэтому они идут отдельными корзинами.
    sellable = buckets.get(BUCKET_SELLABLE, 0)
    total = buckets.get(BUCKET_TOTAL, 0)
    return {"rows": len(rows), "buckets": dict(buckets),
            "control_delta": sellable - total,
            "control_ok": sellable == total,
            "updated_at": now if rows else None}


def ingest_finance(conn, cabinet_id: int, client: WBFinanceClient,
                   date_from: str, date_to: str, max_reports: int = 60,
                   on_progress=None) -> dict:
    """Реестр отчётов + построчная загрузка + контрольное тождество выплаты.

    on_progress нужен обязательно: WB разрешает 1 запрос в минуту, и без
    внятного статуса загрузка выглядит зависшей.
    """
    say = on_progress or (lambda m: None)
    say("реестр отчётов (лимит WB — 1 запрос/мин)")
    reports = client.reports_list(date_from, date_to)
    say(f"отчётов в периоде: {len(reports)}")
    now = dt.datetime.now().isoformat(timespec="seconds")
    total_rows, deltas, loaded = 0, [], []
    for rep in reports[:max_reports]:
        rid = int(rep.get("reportId") or 0)
        if not rid:
            continue
        for_pay = _num(rep.get("forPaySum"))
        delivery = _num(rep.get("deliveryServiceSum"))
        storage = _num(rep.get("paidStorageSum"))
        accept = _num(rep.get("paidAcceptanceSum"))
        penalty = _num(rep.get("penaltySum"))
        deduction = _num(rep.get("deductionSum"))
        additional = _num(rep.get("additionalPaymentSum"))
        bank = _num(rep.get("bankPaymentSum"))
        # В реестре поля идут с суффиксом Sum (cashbackAmountSum),
        # а paymentSchedule — без него. Проверено на отчёте 882702818.
        cb_amount = _num(rep.get("cashbackAmountSum", rep.get("cashbackAmount")))
        cb_comm = _num(rep.get("cashbackCommissionChangeSum",
                               rep.get("cashbackCommissionChange")))
        cb_discount = _num(rep.get("cashbackDiscountSum", rep.get("cashbackDiscount")))
        schedule = _num(rep.get("paymentSchedule", rep.get("paymentScheduleSum")))
        expect = (for_pay - delivery - storage - accept - penalty - deduction
                  - additional - schedule - (cb_amount + cb_comm))
        delta = round(bank - expect, 2)
        deltas.append({"report_id": rid, "delta": delta,
                       "date_from": rep.get("dateFrom"), "date_to": rep.get("dateTo")})
        n = 0
        conn.execute("DELETE FROM wb_fin_rows WHERE cabinet_id=? AND report_id=?",
                     (cabinet_id, rid))
        for page in client.detailed(rid):
            say(f"отчёт {rid}: строк {n + len(page)}")
            batch = []
            for r in page:
                model, color = _split(r.get("vendorCode") or "")
                # ВАЖНО: WB отдаёт строки «Возврат» положительными суммами.
                # Итог отчёта = Продажи − Возвраты (проверено на 882702818:
                # 8 084 310,53 − 758 684,69 = 7 325 625,84 = retailAmountSum).
                # Поэтому знак проставляем при загрузке, иначе выручка завышается.
                sg = -1 if (r.get("docTypeName") or "").strip().lower().startswith("возврат") else 1
                batch.append((
                    cabinet_id, rid, int(r.get("rrdId") or 0), int(r.get("nmId") or 0),
                    str(r.get("sku") or ""), r.get("vendorCode") or "",
                    str(r.get("techSize") or ""), model, color,
                    r.get("sellerOperName") or "", r.get("docTypeName") or "",
                    str(r.get("saleDt") or "")[:10], str(r.get("orderDt") or "")[:10],
                    str(r.get("rrDate") or "")[:10], sg * int(r.get("quantity") or 0),
                    sg * _num(r.get("retailAmount")), sg * _num(r.get("ppvzSalesCommission")),
                    sg * _num(r.get("acquiringFee")), sg * _num(r.get("forPay")),
                    _num(r.get("deliveryService")) + _num(r.get("rebillLogisticCost")),
                    _num(r.get("paidStorage")), _num(r.get("paidAcceptance")),
                    _num(r.get("penalty")), _num(r.get("deduction")),
                    _num(r.get("additionalPayment")), _num(r.get("spp")),
                    r.get("warehouseName") or r.get("officeName") or "",
                    int(r.get("reportType") or rep.get("reportType") or 1)))
            conn.executemany(
                "INSERT OR REPLACE INTO wb_fin_rows(cabinet_id,report_id,rrd_id,nm_id,barcode,"
                "vendor_code,size,model,color,oper,doc_type,sale_dt,order_dt,rr_date,qty,"
                "retail_amount,commission,acquiring,for_pay,delivery,storage,acceptance,"
                "penalty,deduction,additional,spp,warehouse,report_type)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            n += len(batch)
        conn.commit()
        total_rows += n
        loaded.append(rid)
        conn.execute(
            "INSERT OR REPLACE INTO wb_fin_reports(cabinet_id,report_id,date_from,date_to,"
            "report_type,currency,retail_amount,for_pay,delivery,storage,acceptance,penalty,"
            "deduction,additional,bank_payment,cashback_amount,cashback_commission,"
            "payment_schedule,control_delta,rows_loaded,loaded_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cabinet_id, rid, rep.get("dateFrom"), rep.get("dateTo"),
             int(rep.get("reportType") or 0), rep.get("currency") or "RUB",
             _num(rep.get("retailAmountSum")), for_pay, delivery, storage, accept,
             penalty, deduction, additional, bank, cb_amount, cb_comm, schedule,
             delta, n, now))
        conn.commit()
    conn.execute("INSERT OR REPLACE INTO wb_fin_state(cabinet_id,last_from,last_to,last_run,"
                 "status,message) VALUES(?,?,?,?,?,?)",
                 (cabinet_id, date_from, date_to, now, "OK",
                  f"отчётов {len(loaded)}, строк {total_rows}"))
    conn.commit()
    return {"reports": len(loaded), "rows": total_rows,
            "control": deltas,
            "control_ok": all(abs(d["delta"]) < 0.02 for d in deltas)}


def economics(conn, cabinet_ids: list, date_from: str, date_to: str,
              level: str = "model", costs: dict = None) -> dict:
    """Юнит-экономика WB по фактическим начислениям отчёта реализации.

    База выручки — retailAmount (розница с учётом скидок продавца, до СПП WB).
    Выплата — forPay по строкам; удержания показаны отдельно.
    Реклама берётся из /adv/v1/upd и распределяется по моделям пропорционально
    retailAmount, но НЕ вычитается повторно, если уже сидит в deduction.
    """
    costs = costs or {}
    if not cabinet_ids:
        return {"rows": [], "totals": {}, "ads": {}, "control": []}
    marks = ",".join("?" * len(cabinet_ids))
    key = {"model": "model", "color": "model || ' / ' || COALESCE(NULLIF(color,''),'—')",
           "size": "model || ' / ' || COALESCE(NULLIF(size,''),'—')",
           "barcode": "barcode"}.get(level, "model")
    rows = [dict(r) for r in conn.execute(
        f"SELECT {key} AS k, model,"
        # Штучность считаем только по товарным документам: у транспортных
        # возмещений quantity=2 — это не проданные единицы.
        f" SUM(CASE WHEN doc_type IN ('Продажа','Возврат') THEN qty ELSE 0 END) qty,"
        f" SUM(CASE WHEN doc_type='Продажа' THEN qty ELSE 0 END) qty_sold,"
        f" SUM(CASE WHEN doc_type='Возврат' THEN -qty ELSE 0 END) qty_returned,"
        f" SUM(retail_amount) retail,"
        f" SUM(commission) commission, SUM(acquiring) acquiring, SUM(for_pay) for_pay,"
        f" SUM(delivery) delivery, SUM(storage) storage, SUM(acceptance) acceptance,"
        f" SUM(penalty) penalty, SUM(deduction) deduction, SUM(additional) additional"
        f" FROM wb_fin_rows WHERE cabinet_id IN ({marks}) AND rr_date BETWEEN ? AND ?"
        f" GROUP BY k ORDER BY retail DESC", cabinet_ids + [date_from, date_to])]
    ads_total = conn.execute(
        f"SELECT COALESCE(SUM(amount),0) FROM wb_ads_daily WHERE cabinet_id IN ({marks})"
        f" AND date BETWEEN ? AND ?", cabinet_ids + [date_from, date_to]).fetchone()[0]
    deduction_total = sum(r["deduction"] or 0 for r in rows)
    retail_total = sum(r["retail"] or 0 for r in rows) or 0.0
    # Реклама и удержания: НЕ эвристика «похоже по сумме», а признак источника оплаты.
    # WB /adv/v1/upd отдаёт paymentType: «Баланс» — списано с баланса кабинета,
    # то есть уже удержано в отчёте реализации (строки sellerOperName = «Удержание»,
    # поле deduction). Такая реклама второй раз из прибыли не вычитается.
    # Оплата «Счёт»/«Карта» — деньги вне баланса WB, в deduction их нет → вычитаем.
    ads_balance = conn.execute(
        f"SELECT COALESCE(SUM(amount),0) FROM wb_ads_daily WHERE cabinet_id IN ({marks})"
        f" AND date BETWEEN ? AND ? AND payment_type='Баланс'",
        cabinet_ids + [date_from, date_to]).fetchone()[0]
    ads_external = round(max(ads_total - ads_balance, 0.0), 2)
    ads_inside = bool(ads_balance)
    out = []
    for r in rows:
        share = (r["retail"] / retail_total) if retail_total else 0.0
        ads = round(ads_total * share, 2)
        cogs = round((costs.get(r["model"]) or 0.0) * (r["qty"] or 0), 2)
        # Выплата «на руки» = forPay минус все удержания отчёта (тождество WB).
        payout_gross = r["for_pay"] or 0.0
        holds = ((r["delivery"] or 0) + (r["storage"] or 0) + (r["acceptance"] or 0)
                 + (r["penalty"] or 0) + (r["deduction"] or 0) + (r["additional"] or 0))
        payout = payout_gross - holds
        ads_ext = round(ads_external * share, 2)
        profit = payout - cogs - ads_ext
        out.append({
            "key": r["k"], "model": r["model"], "qty": int(r["qty"] or 0),
            "qty_sold": int(r["qty_sold"] or 0), "qty_returned": int(r["qty_returned"] or 0),
            "buyout_pct": (round((1 - (r["qty_returned"] or 0) / r["qty_sold"]) * 100, 2)
                           if r["qty_sold"] else None),
            "retail": round(r["retail"] or 0, 2),
            "commission": round(r["commission"] or 0, 2),
            "acquiring": round(r["acquiring"] or 0, 2),
            "delivery": round(r["delivery"] or 0, 2),
            "storage": round(r["storage"] or 0, 2),
            "acceptance": round(r["acceptance"] or 0, 2),
            "penalty": round(r["penalty"] or 0, 2),
            "deduction": round(r["deduction"] or 0, 2),
            "payout": round(payout, 2), "payout_gross": round(payout_gross, 2),
            "ads": ads, "ads_external": ads_ext, "cogs": cogs,
            "profit": round(profit, 2),
            "margin_pct": round(profit / payout * 100, 2) if payout else None,
            "drr_pct": round(ads / r["retail"] * 100, 2) if r["retail"] else None,
            "profit_per_unit": round(profit / r["qty"], 2) if r["qty"] else None,
        })
    totals = {f: round(sum(x[f] or 0 for x in out), 2) for f in
              ("qty", "retail", "commission", "acquiring", "delivery", "storage",
               "acceptance", "penalty", "deduction", "payout", "payout_gross",
               "ads", "ads_external", "cogs", "profit")}
    sold = sum(x["qty_sold"] for x in out)
    returned = sum(x["qty_returned"] for x in out)
    totals["qty_sold"], totals["qty_returned"] = sold, returned
    totals["buyout_pct"] = round((1 - returned / sold) * 100, 2) if sold else None
    totals["drr_pct"] = round(ads_total / retail_total * 100, 2) if retail_total else None
    totals["ads_inside_deduction"] = ads_inside
    totals["ads_balance"] = round(ads_balance, 2)
    totals["ads_external_total"] = ads_external
    control = [dict(r) for r in conn.execute(
        f"SELECT report_id, date_from, date_to, bank_payment, control_delta, rows_loaded"
        f" FROM wb_fin_reports WHERE cabinet_id IN ({marks}) AND date_to BETWEEN ? AND ?"
        f" ORDER BY date_from", cabinet_ids + [date_from, date_to])]
    return {"rows": out, "totals": totals, "control": control,
            "ads_total": round(ads_total, 2), "level": level}


def stocks_summary(conn, cabinet_ids: list) -> dict:
    if not cabinet_ids:
        return {"buckets": {}, "by_model": [], "updated_at": None}
    marks = ",".join("?" * len(cabinet_ids))
    buckets = {r[0]: int(r[1]) for r in conn.execute(
        f"SELECT bucket, SUM(qty) FROM wb_stock_status WHERE cabinet_id IN ({marks})"
        f" GROUP BY bucket", cabinet_ids)}
    by_model = [dict(r) for r in conn.execute(
        f"SELECT model, SUM(CASE WHEN bucket=? THEN qty ELSE 0 END) sellable,"
        f" SUM(CASE WHEN bucket=? THEN qty ELSE 0 END) to_client,"
        f" SUM(CASE WHEN bucket=? THEN qty ELSE 0 END) AS [returning],"
        f" SUM(CASE WHEN bucket NOT IN (?,?,?,?) THEN qty ELSE 0 END) other"
        f" FROM wb_stock_status WHERE cabinet_id IN ({marks})"
        f" GROUP BY model ORDER BY sellable DESC",
        [BUCKET_SELLABLE, BUCKET_TO_CLIENT, BUCKET_RETURN,
         BUCKET_SELLABLE, BUCKET_TO_CLIENT, BUCKET_RETURN, BUCKET_TOTAL] + cabinet_ids)]
    upd = conn.execute(f"SELECT MAX(updated_at) FROM wb_stock_status WHERE cabinet_id IN ({marks})",
                       cabinet_ids).fetchone()[0]
    return {"buckets": buckets, "by_model": by_model, "updated_at": upd}
