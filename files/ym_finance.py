# -*- coding: utf-8 -*-
"""NEXORA v3.0 — ФИНАНСЫ ЯНДЕКС МАРКЕТА.

Что реально отдаёт API (проверено живыми запросами на ключе проекта):
  * /v2/reports/goods-realization/generate   — реализация по заказам: артикул,
    доставлено шт, цена без скидок, скидки, сумма продажи. Это база выручки.
  * /v2/reports/united-marketplace-services/generate — стоимость услуг площадки
    (размещение, буст продаж, доставка, приём/перевод платежа, обработка).
  * /v2/reports/united-netting/generate      — платежи: поступило, удержано,
    переведено продавцу, осталось перевести.

Схема работы отчётов ЯМ: generate → info (ждём DONE) → скачать file (XLSX).
Файл — многолистовой XLSX, читаем без сторонних библиотек.

Правило №1: суммы не подгоняются. Если отчёт нулевой — показываем ноль и причину,
а не рисуем оценку. Выручка считается по доставленным товарам, услуги — отдельно,
прибыль = (выручка − услуги − буст) − себестоимость, с явной пометкой контура.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

BASE = "https://api.partner.market.yandex.ru"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ym_realization(
    cabinet_id INTEGER, month TEXT, order_id TEXT, offer_id TEXT, model TEXT,
    color TEXT, size TEXT, title TEXT, qty_delivered INTEGER, qty_sent INTEGER,
    price_gross REAL, discount_market REAL, discount_bonus REAL, sale_amount REAL,
    delivery_date TEXT, order_date TEXT, shop_id TEXT,
    doc_type TEXT DEFAULT 'Доставлено',
    PRIMARY KEY(cabinet_id, month, order_id, offer_id, doc_type));
CREATE INDEX IF NOT EXISTS idx_ymreal_model ON ym_realization(cabinet_id, model, month);

CREATE TABLE IF NOT EXISTS ym_services(
    cabinet_id INTEGER, date_from TEXT, date_to TEXT,
    placement REAL, boost REAL, delivery REAL, middle_mile REAL,
    payment_accept REAL, payment_transfer REAL, processing REAL, total REAL,
    loaded_at TEXT, PRIMARY KEY(cabinet_id, date_from, date_to));

CREATE TABLE IF NOT EXISTS ym_payments(
    cabinet_id INTEGER, date_from TEXT, date_to TEXT,
    received REAL, returns REAL, bad_quality REAL, services REAL,
    transferred REAL, remains REAL, loaded_at TEXT,
    PRIMARY KEY(cabinet_id, date_from, date_to));

CREATE TABLE IF NOT EXISTS ym_summary(
    cabinet_id INTEGER, month TEXT, sent_gross REAL, sent_net REAL,
    delivered_gross REAL, delivered_net REAL, unredeemed_net REAL,
    returned_net REAL, vat REAL, loaded_at TEXT,
    PRIMARY KEY(cabinet_id, month));

CREATE TABLE IF NOT EXISTS ym_fin_state(
    cabinet_id INTEGER PRIMARY KEY, last_run TEXT, status TEXT, message TEXT,
    months_loaded TEXT);
"""


def _num(v):
    if v is None or v == "":
        return 0.0
    try:
        return float(str(v).replace(",", ".").replace("\u00a0", "").replace(" ", ""))
    except (TypeError, ValueError):
        return 0.0


def _date_iso(v) -> str:
    """ЯМ отдаёт даты как ДД.ММ.ГГГГ — приводим к ISO, иначе фильтр периода не работает."""
    t = str(v or "").strip()
    if not t:
        return ""
    if len(t) >= 10 and t[2] == "." and t[5] == ".":
        return f"{t[6:10]}-{t[3:5]}-{t[0:2]}"
    return t[:10]


def _id_str(v) -> str:
    """Excel хранит длинные номера как float: 6.2274500355E10 → 62274500355."""
    t = str(v or "").strip()
    if not t:
        return ""
    if "E" in t.upper() or t.endswith(".0"):
        try:
            return str(int(float(t)))
        except (TypeError, ValueError):
            return t
    return t


# Лимиты ЯМ на генерацию отчётов. Проверено живым ответом площадки:
#   "Hit rate limit of 1 points per 2 minutes for resource
#    /reports/goods-realization/generate for businessId 216947210"  (HTTP 420)
# Раньше клиент ждал 30/60 с и падал — отсюда «синхронизация ЯМ не работает».
# Теперь интервал берётся из самого текста ошибки, а между генерациями
# выдерживается пауза, общая для всех кабинетов одного businessId.
REPORT_MIN_INTERVAL = {
    "goods-realization": 125.0,          # 1 запрос / 2 минуты (+запас)
    "united-marketplace-services": 65.0,
    "united-netting": 65.0,
    "united-orders": 65.0,
    "shows-sales": 65.0,
}
# Пауза общая на процесс: несколько кабинетов одного бизнеса делят квоту.
_LAST_GENERATE = {}
_GENERATE_LOCK = threading.Lock()


def _limit_from_message(txt: str) -> float:
    """«1 points per 2 minutes» → 125 секунд. Если не разобрали — общий запас."""
    m = re.search(r"(\d+)\s*points?\s*per\s*(\d+)\s*(second|minute|hour|day)", txt or "", re.I)
    if not m:
        return 0.0
    n, per, unit = int(m.group(1)), int(m.group(2)), m.group(3).lower()
    sec = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}[unit] * per
    return sec / max(1, n) + 5.0


class YMReportClient:
    def __init__(self, api_key: str, timeout: int = 90, retries: int = 4,
                 raw_dir=None, on_progress=None, use_cache: bool = True):
        self.key = api_key
        self.timeout = timeout
        self.retries = retries
        self.raw_dir = Path(raw_dir) if raw_dir else None
        self.on_progress = on_progress or (lambda msg: None)
        self.use_cache = use_cache
        if self.raw_dir:
            (self.raw_dir / "ym").mkdir(parents=True, exist_ok=True)

    def _say(self, msg):
        try:
            self.on_progress(msg)
        except Exception:
            pass

    def _sleep(self, seconds: float, why: str):
        """Пауза с обратным отсчётом в статусе — пользователь видит, что идёт работа."""
        left = int(math.ceil(seconds))
        while left > 0:
            self._say(f"{why}: жду {left} с")
            step = min(5, left)
            time.sleep(step)
            left -= step

    def _req(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        last = None
        for attempt in range(self.retries):
            req = urllib.request.Request(BASE + path, data=data, method="POST" if data else "GET",
                                         headers={"Api-Key": self.key,
                                                  "Content-Type": "application/json",
                                                  "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                txt = e.read().decode("utf-8", "replace")[:300]
                # 420 — лимит.points ЯМ: ждём и повторяем, но не бесконечно
                if e.code in (420, 429, 500, 502, 503) and attempt < self.retries - 1:
                    # 420/429 — квота. Ждём ровно столько, сколько сказала площадка.
                    wait = _limit_from_message(txt) or min(180, 30 * (attempt + 1))
                    hdr = e.headers.get("Retry-After") if e.headers else None
                    if hdr:
                        try:
                            wait = max(wait, float(hdr) + 2)
                        except ValueError:
                            pass
                    self._sleep(wait, "ЯМ ограничил частоту запросов")
                    last = RuntimeError(f"ЯМ HTTP {e.code}: {txt}")
                    continue
                raise RuntimeError(f"ЯМ HTTP {e.code}: {txt}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < self.retries - 1:
                    time.sleep(5 * (attempt + 1))
                    last = e
                    continue
                raise
        raise last or RuntimeError("ЯМ: ошибка запроса")

    def generate(self, kind: str, params: dict) -> str:
        # Квота считается на businessId, а не на кабинет: держим одну общую паузу.
        scope = str(params.get("businessId") or params.get("campaignId") or "")
        key = (kind, scope)
        interval = REPORT_MIN_INTERVAL.get(kind, 65.0)
        with _GENERATE_LOCK:
            prev = _LAST_GENERATE.get(key, 0.0)
            wait = interval - (time.monotonic() - prev)
            if wait > 0:
                self._sleep(wait, f"ЯМ {kind}: пауза по лимиту площадки")
            _LAST_GENERATE[key] = time.monotonic()
            d = self._req(f"/v2/reports/{kind}/generate", params)
        rid = (d.get("result") or {}).get("reportId")
        if not rid:
            raise RuntimeError(f"ЯМ {kind}: не получен reportId ({str(d)[:200]})")
        return rid

    # ---- кэш скачанных отчётов -------------------------------------------
    def _cache_path(self, kind: str, params: dict, ttl_hours: float):
        if not self.raw_dir or not self.use_cache:
            return None
        blob = json.dumps({"k": kind, "p": params}, sort_keys=True, ensure_ascii=False)
        name = kind + "_" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16] + ".xlsx"
        path = self.raw_dir / "ym" / name
        if path.exists() and ttl_hours >= 0:
            age_h = (time.time() - path.stat().st_mtime) / 3600.0
            if age_h <= ttl_hours:
                return path
        return None

    def fetch(self, kind: str, params: dict, ttl_hours: float = 12.0) -> bytes:
        """generate → wait → скачать, с кэшем на диске.

        Закрытый месяц не меняется — его отчёт можно держать сутки и не жечь
        квоту при каждом открытии вкладки. ttl_hours < 0 — кэш бессрочный.
        """
        cached = self._cache_path(kind, params, ttl_hours)
        if cached:
            self._say(f"ЯМ {kind}: беру сохранённый отчёт")
            return cached.read_bytes()
        self._say(f"ЯМ {kind}: запрашиваю отчёт у площадки")
        rid = self.generate(kind, params)
        data = self.wait(rid)
        if self.raw_dir and self.use_cache:
            blob = json.dumps({"k": kind, "p": params}, sort_keys=True, ensure_ascii=False)
            name = kind + "_" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16] + ".xlsx"
            try:
                (self.raw_dir / "ym" / name).write_bytes(data)
            except OSError:
                pass
        return data

    def wait(self, report_id: str, max_seconds: int = 600) -> bytes:
        deadline = time.monotonic() + max_seconds
        while time.monotonic() < deadline:
            d = self._req("/v2/reports/info/" + report_id)
            res = d.get("result") or {}
            st = res.get("status")
            if st == "DONE":
                url = res.get("file")
                if not url:
                    raise RuntimeError("ЯМ: отчёт готов, но ссылка на файл пустая")
                with urllib.request.urlopen(url, timeout=self.timeout) as r:
                    return r.read()
            self._say(f"ЯМ: отчёт формируется ({st or 'PROCESSING'})")
            if st in ("FAILED", "ERROR"):
                raise RuntimeError(f"ЯМ отчёт {report_id}: {res.get('subStatus') or st}")
            time.sleep(5)
        raise RuntimeError(f"ЯМ отчёт {report_id} не сформировался за {max_seconds}с")


# ---------------------------------------------------------------- XLSX
def xlsx_sheets(data: bytes) -> dict:
    """Все листы XLSX как {имя: [[ячейки]]}. Только стандартная библиотека."""
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        shared = ["".join(t.text or "" for t in si.iter(NS + "t")) for si in root]
    rels = {}
    if "xl/_rels/workbook.xml.rels" in z.namelist():
        for rel in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
            rels[rel.get("Id")] = rel.get("Target")
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    out = {}
    for sh in wb.iter(NS + "sheet"):
        rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        target = rels.get(rid, "")
        path = "xl/" + target.lstrip("/").replace("xl/", "", 1) if not target.startswith("xl/") else target
        if path not in z.namelist():
            continue
        root = ET.fromstring(z.read(path))
        rows = []
        for r in root.iter(NS + "row"):
            cells = {}
            for c in r.findall(NS + "c"):
                ref = c.get("r") or ""
                col = "".join(ch for ch in ref if ch.isalpha())
                idx = 0
                for ch in col:
                    idx = idx * 26 + (ord(ch.upper()) - 64)
                idx -= 1
                t = c.get("t")
                v = c.find(NS + "v")
                if t == "inlineStr":
                    is_el = c.find(NS + "is")
                    val = "".join(x.text or "" for x in is_el.iter(NS + "t")) if is_el is not None else None
                elif t == "s":
                    val = shared[int(v.text)] if v is not None and v.text else None
                else:
                    val = v.text if v is not None else None
                cells[idx] = val
            width = max(cells) + 1 if cells else 0
            rows.append([cells.get(i) for i in range(width)])
        out[sh.get("name")] = rows
    return out


def _find_header(rows, must_have: str):
    for i, row in enumerate(rows):
        joined = " ".join(str(c or "").lower() for c in row)
        if must_have in joined:
            return i
    return None


def _col(headers, *needles):
    for i, h in enumerate(headers):
        hl = str(h or "").lower()
        if all(n.lower() in hl for n in needles):
            return i
    return None


def _split_article(offer_id: str):
    """Артикул ЯМ «Модель/Цвет/Размер» → модель, цвет, размер (канон проекта)."""
    try:
        import parsers
        m, c = parsers.split_model_color(offer_id or "")
        parts = [p.strip() for p in (offer_id or "").split("/")]
        size = parts[-1] if len(parts) >= 3 else ""
        return (parsers.display_model(m or offer_id or ""), c or "", size)
    except Exception:
        parts = [p.strip() for p in (offer_id or "").split("/")]
        if len(parts) >= 3:
            return (parts[0], parts[1], parts[-1])
        return (offer_id or "", "", "")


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
    # Мягкая миграция для БД, созданных до v3.0 (CREATE IF NOT EXISTS не добавляет
    # колонки в уже существующую таблицу).
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ym_realization)")}
    if "doc_type" not in cols:
        # Старый первичный ключ не включал doc_type, из-за чего отгрузка
        # перезаписывала доставку того же заказа. Пересоздаём таблицу.
        conn.executescript("""
            ALTER TABLE ym_realization RENAME TO ym_realization_old;
        """)
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT OR REPLACE INTO ym_realization(cabinet_id,month,order_id,offer_id,model,"
            "color,size,title,qty_delivered,qty_sent,price_gross,discount_market,"
            "discount_bonus,sale_amount,delivery_date,order_date,shop_id,doc_type)"
            " SELECT cabinet_id,month,order_id,offer_id,model,color,size,title,qty_delivered,"
            "qty_sent,price_gross,discount_market,discount_bonus,sale_amount,delivery_date,"
            "order_date,shop_id,'Доставлено' FROM ym_realization_old")
        conn.execute("DROP TABLE ym_realization_old")
    conn.commit()


def parse_realization(data: bytes, cabinet_id: int, month: str) -> list:
    """Построчный разбор отчёта реализации ЯМ.

    Листы и их смысл (проверено на боевом отчёте за октябрь 2026):
      • «Доставленные товары»   — выручка (выкуп), знак +;
      • «Возвращенные товары»   — возврат после выкупа, знак −;
      • «Невыкупленные товары»  — отказ на ПВЗ: выручки нет, но есть логистика,
                                  штучность нужна для процента выкупа;
      • «Товары, переданные в доставку» — знаменатель выкупа (отгрузки).

    Сумму берём из готовой колонки «Стоимость всех … с учётом всех скидок» —
    это то же число, что в сводном листе; пересчёт «цена − скидки» даёт
    расхождения на копейки и не учитывает баллы Плюса.
    """
    sheets = xlsx_sheets(data)
    rows = []
    for name, sheet in sheets.items():
        low = name.lower()
        # sign — знак ДЕНЕГ (невыкуп и отгрузка выручки не дают),
        # qsign — знак ШТУК: невыкупы и отгрузки считаем положительными.
        if "доставлен" in low:
            sign, qsign, doc, qcol, dcol = 1, 1, "Доставлено", ("доставлено",), ("дата доставки",)
        elif "возвращ" in low:
            sign, qsign, doc, qcol, dcol = -1, -1, "Возврат", ("возвращено",), ("дата приёма возврата",)
        elif "невыкуплен" in low:
            sign, qsign, doc, qcol, dcol = 0, 1, "Невыкуп", ("не выкуплено",), ("дата приёма невыкупа",)
        elif "переданные в доставку" in low:
            sign, qsign, doc, qcol, dcol = 0, 1, "Отгрузка", ("переданных в доставку",), ("дата передачи",)
        else:
            continue
        hi = _find_header(sheet, "ваш sku")
        if hi is None:
            continue
        h = sheet[hi]
        c_offer = _col(h, "ваш sku")
        c_order = _col(h, "номер заказа")
        c_own = _col(h, "ваш номер заказа")
        c_title = _col(h, "название товара")
        c_qty = _col(h, *qcol)
        c_sent = _col(h, "переданных в доставку") if doc == "Отгрузка" else c_qty
        c_price = _col(h, "цена", "без учёта скидок")
        c_disc_m = _col(h, "скидка по акции")
        c_disc_b = _col(h, "скидка по баллам")
        c_amount = _col(h, "стоимость всех", "с учётом всех скидок")
        c_date = _col(h, *dcol) or _col(h, "дата доставки")
        c_odate = _col(h, "дата оформления")
        c_shop = _col(h, "id магазинов")
        get = lambda row, ci: row[ci] if ci is not None and ci < len(row) else None
        for row in sheet[hi + 1:]:
            if not row or c_offer is None or c_offer >= len(row):
                continue
            offer = str(row[c_offer] or "").strip()
            if not offer or str(row[0] or "").lower().startswith("итого"):
                continue
            qty = int(_num(get(row, c_qty)))
            price = _num(get(row, c_price))
            dm = _num(get(row, c_disc_m))
            db = _num(get(row, c_disc_b))
            amount = _num(get(row, c_amount))
            if not amount:
                amount = round((price - dm - db) * qty, 2)
            model, color, size = _split_article(offer)
            order = _id_str(get(row, c_own)) or _id_str(get(row, c_order))
            rows.append((
                cabinet_id, month, order, offer, model, color, size,
                str(get(row, c_title) or ""),
                qsign * qty,
                int(_num(get(row, c_sent))) if doc == "Отгрузка" else 0,
                price, dm, db, round(sign * amount, 2),
                _date_iso(get(row, c_date)), _date_iso(get(row, c_odate)),
                _id_str(get(row, c_shop)), doc))
    return rows


def parse_month_summary(data: bytes) -> dict:
    """Сводный лист: контрольные итоги месяца (то, с чем сверяет бухгалтер)."""
    sheets = xlsx_sheets(data)
    sheet = None
    for name, sh in sheets.items():
        if "свод" in name.lower():
            sheet = sh
            break
    if sheet is None:
        return {}
    out = {}
    keys = {"Всего передано в доставку товаров": "sent",
            "Всего доставлено товаров": "delivered",
            "Всего не выкуплено товаров": "unredeemed",
            "Всего возвращено товаров": "returned"}
    for row in sheet:
        # Первая колонка в сводном листе пустая — подпись стоит во второй.
        idx = next((i for i, v in enumerate(row[:3])
                    if str(v or "").strip() in keys), None)
        if idx is None:
            continue
        first = str(row[idx]).strip()
        if first in keys:
            vals = [_num(v) for v in row[idx + 1:idx + 4]]
            k = keys[first]
            out[k + "_gross"] = vals[0] if vals else 0.0
            out[k + "_net"] = vals[1] if len(vals) > 1 else 0.0
            if k == "delivered" and len(vals) > 2:
                out["vat"] = vals[2]
    return out


def parse_summary_sheet(data: bytes, marker: str) -> dict:
    """Сводный лист отчётов ЯМ (услуги/платежи): ищем строку «Итого»."""
    sheets = xlsx_sheets(data)
    for name, sheet in sheets.items():
        hi = None
        for i, row in enumerate(sheet):
            joined = " ".join(str(c or "").lower() for c in row)
            if marker in joined:
                hi = i
                break
        if hi is None:
            continue
        headers = sheet[hi]
        total_row = None
        for row in sheet[hi + 1:]:
            if row and str(row[0] or "").lower().startswith("итого"):
                total_row = row
                break
        if total_row is None:
            continue
        return {str(h or f"col{i}"): _num(v) for i, (h, v) in
                enumerate(zip(headers, total_row)) if h}
    return {}


def ingest_realization(conn, cabinet_id: int, client: YMReportClient,
                       campaign_id, year: int, month: int, force: bool = False) -> dict:
    month_key = f"{year:04d}-{month:02d}"
    # Закрытый месяц уже загружен и не изменится — не тратим квоту площадки.
    if not force:
        have = conn.execute("SELECT COUNT(*) FROM ym_realization WHERE cabinet_id=? AND month=?",
                            (cabinet_id, month_key)).fetchone()[0]
        today = dt.date.today()
        closed = (year, month) < (today.year, today.month)
        if have and closed:
            return {"month": month_key, "rows": have, "cached": True,
                    "note": "месяц уже загружен, повторный запрос не нужен"}
    today = dt.date.today()
    closed = (year, month) < (today.year, today.month)
    data = client.fetch("goods-realization",
                        {"campaignId": int(campaign_id), "year": year, "month": month},
                        ttl_hours=-1 if closed else 6.0)
    rows = parse_realization(data, cabinet_id, month_key)
    summ = parse_month_summary(data)
    if summ:
        conn.execute(
            "INSERT OR REPLACE INTO ym_summary(cabinet_id,month,sent_gross,sent_net,"
            "delivered_gross,delivered_net,unredeemed_net,returned_net,vat,loaded_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (cabinet_id, month_key, summ.get("sent_gross", 0), summ.get("sent_net", 0),
             summ.get("delivered_gross", 0), summ.get("delivered_net", 0),
             summ.get("unredeemed_net", 0), summ.get("returned_net", 0),
             summ.get("vat", 0), dt.datetime.now().isoformat(timespec="seconds")))
    conn.execute("DELETE FROM ym_realization WHERE cabinet_id=? AND month=?",
                 (cabinet_id, month_key))
    conn.executemany(
        "INSERT OR REPLACE INTO ym_realization(cabinet_id,month,order_id,offer_id,model,color,"
        "size,title,qty_delivered,qty_sent,price_gross,discount_market,discount_bonus,"
        "sale_amount,delivery_date,order_date,shop_id,doc_type)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows)
    conn.commit()
    delivered = round(sum(r[13] for r in rows if r[17] == "Доставлено"), 2)
    returned = round(-sum(r[13] for r in rows if r[17] == "Возврат"), 2)
    # Контроль: сумма строк должна совпасть со сводным листом отчёта.
    ctrl = None
    if summ:
        ctrl = {"delivered_delta": round(delivered - summ.get("delivered_net", 0), 2),
                "returned_delta": round(returned - summ.get("returned_net", 0), 2)}
    return {"month": month_key, "rows": len(rows),
            "qty": sum(r[8] for r in rows),
            "delivered": delivered, "returned": returned,
            "amount": round(sum(r[13] for r in rows), 2),
            "summary": summ, "control": ctrl,
            "control_ok": (not ctrl or (abs(ctrl["delivered_delta"]) < 0.02
                                        and abs(ctrl["returned_delta"]) < 0.02))}


def ingest_services(conn, cabinet_id: int, client: YMReportClient,
                    business_id, date_from: str, date_to: str) -> dict:
    data = client.fetch("united-marketplace-services",
                        {"businessId": int(business_id),
                         "dateFrom": date_from, "dateTo": date_to}, ttl_hours=6.0)
    t = parse_summary_sheet(data, "размещение товаров")
    now = dt.datetime.now().isoformat(timespec="seconds")
    vals = (cabinet_id, date_from, date_to,
            t.get("Размещение товаров и услуг, ₽", 0.0),
            t.get("Буст продаж, ₽", 0.0),
            t.get("Доставка покупателю, ₽", 0.0),
            t.get("Доставка (средняя миля), ₽", 0.0),
            t.get("Приём платежа покупателя, ₽", 0.0),
            t.get("Перевод платежа покупателя, ₽", 0.0),
            t.get("Обработка заказов в СЦ или ПВЗ, ₽", 0.0),
            t.get("Итого", 0.0), now)
    conn.execute("INSERT OR REPLACE INTO ym_services(cabinet_id,date_from,date_to,placement,"
                 "boost,delivery,middle_mile,payment_accept,payment_transfer,processing,total,"
                 "loaded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", vals)
    conn.commit()
    return {"total": vals[10], "boost": vals[4], "placement": vals[3],
            "delivery": vals[5], "raw": t}


def ingest_payments(conn, cabinet_id: int, client: YMReportClient,
                    business_id, date_from: str, date_to: str) -> dict:
    data = client.fetch("united-netting",
                        {"businessId": int(business_id),
                         "dateFrom": date_from, "dateTo": date_to}, ttl_hours=6.0)
    t = parse_summary_sheet(data, "поступило платежей")
    now = dt.datetime.now().isoformat(timespec="seconds")
    vals = (cabinet_id, date_from, date_to,
            t.get("Поступило платежей покупателей, ₽", 0.0),
            t.get("Удержано на возвраты платежей, ₽", 0.0),
            t.get("Удержано за пересылку товаров ненадлежащего качества, ₽", 0.0),
            t.get("Удержано за услуги Маркета платежей, ₽", 0.0),
            t.get("Сумма переведённых вам платежей (без учёта вознаграждения за скидки), ₽", 0.0),
            t.get("Осталось перевести платежей покупателей, ₽", 0.0), now)
    conn.execute("INSERT OR REPLACE INTO ym_payments(cabinet_id,date_from,date_to,received,"
                 "returns,bad_quality,services,transferred,remains,loaded_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)", vals)
    conn.commit()
    return {"received": vals[3], "transferred": vals[7], "services": vals[6], "raw": t}


def economics(conn, cabinet_ids: list, date_from: str, date_to: str,
              level: str = "model", costs: dict = None) -> dict:
    """Экономика ЯМ: выручка по доставленным − услуги площадки − буст − себес.

    Услуги в отчёте ЯМ даны сводно за период (не по SKU), поэтому распределяются
    пропорционально выручке модели. Это явно помечается в ответе (allocation).
    """
    costs = costs or {}
    if not cabinet_ids:
        return {"rows": [], "totals": {}, "allocation": "none"}
    marks = ",".join("?" * len(cabinet_ids))
    m_from, m_to = date_from[:7], date_to[:7]
    key = {"model": "model",
           "color": "model || ' / ' || COALESCE(NULLIF(color,''),'—')",
           "size": "model || ' / ' || COALESCE(NULLIF(size,''),'—')",
           "barcode": "offer_id"}.get(level, "model")
    # Выкуп = доставлено; отгрузки и невыкуп нужны для процента выкупа;
    # возврат уменьшает выручку. Даты у отгрузок/невыкупа свои, поэтому
    # фильтр периода применяется только к денежным документам.
    rows = [dict(r) for r in conn.execute(
        f"SELECT {key} k, model,"
        f" SUM(CASE WHEN doc_type='Доставлено' THEN qty_delivered ELSE 0 END) qty,"
        f" SUM(CASE WHEN doc_type='Отгрузка' THEN qty_sent ELSE 0 END) sent,"
        f" SUM(CASE WHEN doc_type='Невыкуп' THEN qty_delivered ELSE 0 END) unredeemed,"
        f" SUM(CASE WHEN doc_type='Возврат' THEN -qty_delivered ELSE 0 END) returned,"
        f" SUM(CASE WHEN doc_type IN ('Доставлено','Возврат') THEN sale_amount ELSE 0 END) amount,"
        f" SUM(CASE WHEN doc_type='Доставлено' THEN price_gross*qty_delivered ELSE 0 END) gross,"
        f" SUM(CASE WHEN doc_type='Доставлено' THEN (discount_market+discount_bonus)*qty_delivered ELSE 0 END) discounts"
        f" FROM ym_realization WHERE cabinet_id IN ({marks}) AND month BETWEEN ? AND ?"
        f" AND (doc_type IN ('Отгрузка','Невыкуп') OR delivery_date='' OR delivery_date BETWEEN ? AND ?)"
        f" GROUP BY k ORDER BY amount DESC",
        cabinet_ids + [m_from, m_to, date_from, date_to])]
    svc = conn.execute(
        f"SELECT COALESCE(SUM(total),0), COALESCE(SUM(boost),0) FROM ym_services"
        f" WHERE cabinet_id IN ({marks}) AND date_from>=? AND date_to<=?",
        cabinet_ids + [date_from, date_to]).fetchone()
    services_total, boost_total = float(svc[0] or 0), float(svc[1] or 0)
    amount_total = sum(r["amount"] or 0 for r in rows) or 0.0
    out = []
    for r in rows:
        share = (r["amount"] / amount_total) if amount_total else 0.0
        fees = round(services_total * share, 2)
        ads = round(boost_total * share, 2)
        cogs = round((costs.get(r["model"]) or 0.0) * (r["qty"] or 0), 2)
        net = (r["amount"] or 0) - fees
        profit = net - cogs
        out.append({"key": r["k"], "model": r["model"], "qty": int(r["qty"] or 0),
                    "sent": int(r["sent"] or 0),
                    "unredeemed": int(r["unredeemed"] or 0),
                    "returned": int(r["returned"] or 0),
                    # Выкуп считаем по когорте периода: доставлено / (доставлено +
                    # невыкуп). Делить на отгрузки месяца нельзя — часть доставок
                    # относится к отгрузкам прошлого месяца (выкуп >100%).
                    "buyout_pct": (round(r["qty"] / (r["qty"] + (r["unredeemed"] or 0)) * 100, 2)
                                   if (r["qty"] or 0) + (r["unredeemed"] or 0) else None),
                    "gross": round(r["gross"] or 0, 2),
                    "discounts": round(r["discounts"] or 0, 2),
                    "revenue": round(r["amount"] or 0, 2),
                    "fees": fees, "ads": ads, "cogs": cogs,
                    "payout": round(net, 2), "profit": round(profit, 2),
                    "margin_pct": round(profit / net * 100, 2) if net else None,
                    "drr_pct": round(ads / (r["amount"] or 1) * 100, 2) if r["amount"] else None,
                    "profit_per_unit": round(profit / r["qty"], 2) if r["qty"] else None})
    totals = {f: round(sum(x[f] or 0 for x in out), 2) for f in
              ("qty", "sent", "unredeemed", "returned", "gross", "discounts", "revenue",
               "fees", "ads", "cogs", "payout", "profit")}
    _den = totals["qty"] + totals["unredeemed"]
    totals["buyout_pct"] = round(totals["qty"] / _den * 100, 2) if _den else None
    totals["drr_pct"] = round(boost_total / amount_total * 100, 2) if amount_total else None
    payments = [dict(r) for r in conn.execute(
        f"SELECT date_from,date_to,received,transferred,services,remains FROM ym_payments"
        f" WHERE cabinet_id IN ({marks}) AND date_from>=? AND date_to<=?",
        cabinet_ids + [date_from, date_to])]
    summary = [dict(r) for r in conn.execute(
        f"SELECT month, sent_net, delivered_net, unredeemed_net, returned_net, vat"
        f" FROM ym_summary WHERE cabinet_id IN ({marks}) AND month BETWEEN ? AND ?"
        f" ORDER BY month", cabinet_ids + [m_from, m_to])]
    totals["control"] = summary
    return {"rows": out, "totals": totals, "payments": payments, "summary": summary,
            "allocation": "proportional_to_revenue", "level": level,
            "note": "Услуги ЯМ даны сводно за период и распределены по выручке моделей."}
