"""Wildberries API (только чтение) + ингест v2.7.1.

Ключевые принципы:
* Ozon-контур не трогаем; WB живёт в общих таблицах, но со своим курсором/кулдауном.
* Тип токена важен: Personal/Service/Base-with-secret ~1 запрос/мин,
  Base — продажи ~1/2ч, заказы ~1/3ч, отчёт остатков ~1/15мин.
  Поэтому Base НЕ долбим подряд: храним cooldown и курсор в БД, грузим по одному окну.
* Заказы и выкуп разделены: sales.revenue = ЗАКАЗЫ, finance_events = выкуп/возврат.
* SKU = вариант (баркод/размер), product_id = nmId карточки.
* Остатки не удаляются при сбое отчёта; статус PART/SCHEDULED вместо ложного OK.

Только чтение. Ключи не логируются.
"""
from __future__ import annotations
import json, time, base64, hashlib, datetime as dt
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

try:
    from parsers import parse_offer_id, _is_valid_size, NO_COLOR, UNKNOWN_SIZE
except Exception:
    parse_offer_id = None
    NO_COLOR = "Без цвета"
    UNKNOWN_SIZE = "Unknown"
    def _is_valid_size(t):
        return str(t).isdigit()

STAT = "https://statistics-api.wildberries.ru"
COMMON = "https://common-api.wildberries.ru"
SELLER_AN = "https://seller-analytics-api.wildberries.ru"
MARKETPLACE = "https://marketplace-api.wildberries.ru"
SALES_DAYS_LIMIT = 90
WB_BASE = 900000
PAGE_LIMIT = 80000
MAX_PAGES = 500

# Битовая маска категорий WB (поле s в JWT), официальная таблица WB API.
WB_CATEGORY_BITS = {
    1: "Content", 2: "Analytics", 3: "Prices and discounts", 4: "Marketplace",
    5: "Statistics", 6: "Promotion", 7: "Feedbacks and questions", 9: "Buyers chat",
    10: "Supplies", 11: "Buyers returns", 12: "Documents", 13: "Finance", 16: "Users",
}
WB_TOKEN_TYPES = {1: "Base", 2: "Test", 3: "Personal", 4: "Service"}
# Кулдауны для Base-токена (секунды). Personal/Service ограничиваем мягким троттлингом.
BASE_COOLDOWN = {"orders": 3 * 3600, "sales": 2 * 3600,
                 "stocks_create": 900, "stocks_download": 900}
FAST_INTERVAL = 1.2
# Основные отчёты Statistics: Personal/Service/Base-with-secret — 1 запрос/мин, burst 1.
# Base ограничивается отдельными кулдаунами (orders 3ч, sales 2ч) и грузит по одной странице.
REPORT_INTERVAL = 61.0


class WBStockPending(RuntimeError):
    def __init__(self, task_id):
        super().__init__("WB: отчёт остатков ещё формируется")
        self.task_id = task_id


class WBHTTPError(RuntimeError):
    def __init__(self, code, message, retry_after=None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def jwt_meta(token: str) -> dict:
    """Декодирует JWT WB без проверки подписи: тип, категории, срок, read-only."""
    try:
        p = token.split(".")[1]; p += "=" * (-len(p) % 4)
        d = json.loads(base64.urlsafe_b64decode(p))
        s = int(d.get("s") or 0)
        cats = [name for bit, name in WB_CATEGORY_BITS.items() if s & (1 << bit)]
        if s & (1 << 30):
            cats.append("Read-only")
        acc = d.get("acc")
        exp = d.get("exp")
        return {"oid": d.get("oid"), "sid": d.get("sid"), "acc": acc,
                "token_type": WB_TOKEN_TYPES.get(acc, f"Unknown({acc})"),
                "read_only": bool(s & (1 << 30)), "scope_mask": s,
                "categories": cats, "test": bool(d.get("t") or d.get("test")),
                "exp": dt.datetime.fromtimestamp(exp, dt.timezone.utc).strftime("%Y-%m-%d") if exp else None}
    except Exception:
        return {}


def is_base_token(meta: dict) -> bool:
    return str(meta.get("token_type") or "") == "Base"


def wb_sku(nm_id, barcode="", tech_size="", vendor_code="") -> int:
    """Стабильный числовой SKU варианта WB. Баркод (EAN) — приоритет, иначе хэш."""
    b = str(barcode or "").strip()
    if b.isdigit() and 6 <= len(b) <= 18:
        return int(b)
    key = f"{nm_id}|{b}|{tech_size}|{vendor_code}"
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:15], 16)


def parse_wb_article(article: str, tech_size: str = "") -> dict:
    """WB supplierArticle часто = МОДЕЛЬ/ЦВЕТ или МОДЕЛЬ-ЦВЕТ; размер берём из techSize."""
    art = str(article or "").strip()
    ts = str(tech_size or "").strip()
    if ts in ("0", "Unknown", "unknown"):
        ts = ""
    if not art:
        return {"model": "", "color": NO_COLOR, "size": ts or UNKNOWN_SIZE}
    if parse_offer_id and "/" in art:
        p = parse_offer_id(art)
        model, color, size = p.get("model") or art, p.get("color") or NO_COLOR, p.get("size") or ""
        if ts and (not _is_valid_size(size) or size in ("", UNKNOWN_SIZE)):
            if color == NO_COLOR and size and not _is_valid_size(size):
                color = size
            size = ts
        elif ts and _is_valid_size(ts):
            size = ts
        return {"model": model, "color": color or NO_COLOR, "size": size or ts or UNKNOWN_SIZE}
    if "-" in art:
        head, tail = art.rsplit("-", 1)
        if head and tail and not _is_valid_size(tail) and not tail.isdigit():
            return {"model": head.strip(), "color": tail.strip(), "size": ts or UNKNOWN_SIZE}
    return {"model": art, "color": NO_COLOR, "size": ts or UNKNOWN_SIZE}


class WBClient:
    def __init__(self, token: str, timeout: int = 90, retries: int = 3, min_interval: float = FAST_INTERVAL):
        self.token = token
        self.timeout = timeout
        self.retries = max(1, retries)
        self.min_interval = min_interval
        self._last_req = 0.0
        self._last_by_url = {}
        self.is_base = is_base_token(jwt_meta(token))

    def _throttle(self, min_interval=None, key=None):
        interval = self.min_interval if min_interval is None else min_interval
        key = key or "__default__"
        last = self._last_by_url.get(key, 0.0)
        wait = interval - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        now = time.monotonic()
        self._last_by_url[key] = now
        self._last_req = now

    def _get(self, url, params, min_interval=None):
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        last = None
        for attempt in range(self.retries):
            self._throttle(min_interval, key=url)
            req = urllib.request.Request(full, headers={
                "Authorization": self.token, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last = e
                retry_after = None
                if e.code == 429:
                    raw = e.headers.get("X-Ratelimit-Retry") or e.headers.get("Retry-After")
                    try:
                        retry_after = int(raw) if raw is not None else None
                    except ValueError:
                        retry_after = None
                    # для Base не пытаемся переспрашивать через секунды — отдаём наверх
                    raise WBHTTPError(429, "WB HTTP 429: лимит запросов токена", retry_after) from None
                if e.code in (500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(2 * (attempt + 1)); continue
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:160]
                except Exception:
                    pass
                raise WBHTTPError(e.code, f"WB HTTP {e.code}: {body or e.reason}", retry_after) from None
            except urllib.error.URLError as e:
                last = e
                if attempt < self.retries - 1:
                    time.sleep(2 * (attempt + 1)); continue
                raise RuntimeError(f"WB сеть: {e.reason}") from None
        raise RuntimeError(f"WB: не удалось получить данные ({last})")

    def _post(self, url, body, min_interval=None):
        last = None
        data = json.dumps(body).encode("utf-8")
        for attempt in range(self.retries):
            self._throttle(min_interval, key=url)
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Authorization": self.token, "Content-Type": "application/json", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 429:
                    raw = e.headers.get("X-Ratelimit-Retry") or e.headers.get("Retry-After")
                    try: retry_after = int(raw) if raw is not None else None
                    except ValueError: retry_after = None
                    raise WBHTTPError(429, "WB HTTP 429: лимит запросов токена", retry_after) from None
                if e.code in (500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(2 * (attempt + 1)); continue
                body_txt = ""
                try: body_txt = e.read().decode("utf-8", "replace")[:160]
                except Exception: pass
                raise WBHTTPError(e.code, f"WB HTTP {e.code}: {body_txt or e.reason}") from None
            except urllib.error.URLError as e:
                last = e
                if attempt < self.retries - 1:
                    time.sleep(2 * (attempt + 1)); continue
                raise RuntimeError(f"WB сеть: {e.reason}") from None
        raise RuntimeError(f"WB: не удалось получить данные ({last})")

    def stocks_fbs(self, barcodes):
        """FBS (склады продавца): POST /api/v3/stocks, категория Marketplace.

        Экспериментально (v2.7.6): требует живой проверки на ПК пользователя.
        Возвращает список {barcode, amount}. Не входит в источники по умолчанию.
        """
        out = []
        barcodes = [b for b in dict.fromkeys(barcodes) if b]
        for i in range(0, len(barcodes), 1000):
            batch = barcodes[i:i + 1000]
            d = self._post(MARKETPLACE + "/api/v3/stocks", {"skus": batch},
                           min_interval=BASE_COOLDOWN["stocks_create"] if self.is_base else 61)
            for s in (d.get("stocks") or []):
                out.append({"barcode": str(s.get("sku") or ""), "amount": int(s.get("amount") or 0)})
        return out

    def seller_info(self) -> dict:
        return self._get(COMMON + "/api/v1/seller-info", {})

    def sales(self, dfrom, flag=0):
        return self._get(STAT + "/api/v1/supplier/sales", {"dateFrom": dfrom, "flag": flag},
                         min_interval=REPORT_INTERVAL) or []

    def orders(self, dfrom, flag=0):
        return self._get(STAT + "/api/v1/supplier/orders", {"dateFrom": dfrom, "flag": flag},
                         min_interval=REPORT_INTERVAL) or []

    def _paged(self, fn, dfrom, date_to=None, max_pages=MAX_PAGES):
        cursor = dfrom
        out, seen, pages = [], set(), 0
        self.last_raw_count = 0
        while pages < max_pages:
            batch = fn(cursor) or []
            self.last_raw_count = len(batch)
            pages += 1
            if not batch:
                break
            new = 0
            last_change = cursor
            for r in batch:
                key = (r.get("saleID") or r.get("srid") or "", r.get("nmId"),
                       r.get("barcode"), r.get("date"), r.get("lastChangeDate"))
                if key in seen:
                    continue
                seen.add(key); new += 1
                lc = str(r.get("lastChangeDate") or "")
                if lc > last_change:
                    last_change = lc
                d = str(r.get("date") or "")[:10]
                if date_to and d and d > date_to:
                    continue
                out.append(r)
            if new == 0 or last_change <= cursor:
                break
            cursor = last_change
        return out, pages, cursor

    def sales_all(self, dfrom, date_to=None, max_pages=MAX_PAGES):
        return self._paged(self.sales, dfrom, date_to, max_pages=max_pages)

    def orders_all(self, dfrom, date_to=None, max_pages=MAX_PAGES):
        return self._paged(self.orders, dfrom, date_to, max_pages=max_pages)

    def stocks(self, dfrom=None, task_id=None):
        """Создаёт/продолжает отчёт остатков. Base не опрашиваем чаще лимита; если не готов — WBStockPending."""
        if not task_id:
            d = self._get(SELLER_AN + "/api/v1/warehouse_remains",
                          {"locale": "ru", "groupByNm": "true", "groupByBarcode": "true",
                           "groupBySize": "true", "groupBySa": "true"},
                          min_interval=BASE_COOLDOWN["stocks_create"] if self.is_base else 61)
            task_id = (d.get("data") or {}).get("taskId") or d.get("taskId")
            if not task_id:
                raise RuntimeError("WB: не получен taskId отчёта остатков")
        status_interval = BASE_COOLDOWN["stocks_create"] if self.is_base else 6
        st = self._get(SELLER_AN + f"/api/v1/warehouse_remains/tasks/{task_id}/status", {},
                       min_interval=status_interval)
        status = str((st.get("data") or {}).get("status") or "").lower()
        if status in ("failed", "error", "canceled"):
            raise RuntimeError(f"WB: отчёт остатков завершился со статусом {status}")
        if status not in ("done", "success", "completed"):
            if self.is_base:
                raise WBStockPending(task_id)
            for _ in range(40):
                time.sleep(3)
                st = self._get(SELLER_AN + f"/api/v1/warehouse_remains/tasks/{task_id}/status", {},
                               min_interval=status_interval)
                status = str((st.get("data") or {}).get("status") or "").lower()
                if status in ("done", "success", "completed"):
                    break
                if status in ("failed", "error", "canceled"):
                    raise RuntimeError(f"WB: отчёт остатков завершился со статусом {status}")
            else:
                raise WBStockPending(task_id)
        rows = self._get(SELLER_AN + f"/api/v1/warehouse_remains/tasks/{task_id}/download", {},
                         min_interval=BASE_COOLDOWN["stocks_create"] if self.is_base else 61)
        out = []
        for r in rows or []:
            whs = r.get("warehouses") or []
            if whs:
                qty = 0
                for w in whs:
                    name = str(w.get("warehouseName") or "").lower()
                    if any(x in name for x in ("total in warehouses", "всего на складах",
                                               "to the client", "from the client",
                                               "в пути к клиенту", "в пути от клиента")):
                        continue
                    qty += int(w.get("quantity") or 0)
            else:
                qty = int(r.get("quantity") or 0)
            out.append({"nmId": r.get("nmId"), "supplierArticle": r.get("vendorCode"),
                        "techSize": r.get("techSize"), "barcode": r.get("barcode"),
                        "brand": r.get("brand"), "subject": r.get("subjectName"),
                        "quantity": qty, "quantityFull": qty, "warehouseName": "WB"})
        return out

    def probe(self, with_sales: bool = False, timeout: int = 20) -> dict:
        """Идентификация ключа. По умолчанию БЕЗ sales, чтобы не тратить лимит Base."""
        info = {"ok": False}
        self.timeout = min(self.timeout, timeout)
        self.retries = min(self.retries, 2)
        meta = jwt_meta(self.token)
        info.update(meta)
        try:
            si = self.seller_info() or {}
            info["seller_name"] = si.get("name") or ""
            info["tradeMark"] = si.get("tradeMark") or ""
            info["tin"] = str(si.get("tin") or "")
            info["sid"] = si.get("sid") or info.get("sid") or ""
            info["ok"] = True
        except Exception as e:
            info["error"] = str(e)[:160]
        if with_sales:
            try:
                s = self.sales((dt.date.today() - dt.timedelta(days=7)).isoformat()) or []
                info["rows7"] = len(s)
                arts, brands = set(), set()
                for x in s[:4000]:
                    if x.get("supplierArticle"):
                        arts.add(str(x["supplierArticle"]))
                    if x.get("brand"):
                        brands.add(str(x["brand"]))
                info["articles"] = sorted(arts)[:400]
                info["brands"] = sorted(brands)
                if brands and not info.get("tradeMark"):
                    info["tradeMark"] = sorted(brands)[0]
                info["ok"] = True
            except Exception as e:
                info["sales_error"] = str(e)[:160]
        return info


# ------------------------------------------------------------------ служебные таблицы WB
def _ensure_wb_tables(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS wb_api_cooldowns(
        cabinet_id INTEGER NOT NULL,
        endpoint   TEXT NOT NULL,
        next_allowed_at TEXT NOT NULL,
        last_status TEXT,
        updated_at TEXT,
        PRIMARY KEY(cabinet_id, endpoint)
    );
    CREATE TABLE IF NOT EXISTS wb_sync_state(
        cabinet_id INTEGER NOT NULL,
        endpoint   TEXT NOT NULL,
        date_from  TEXT,
        date_to    TEXT,
        cursor     TEXT,
        done       INTEGER DEFAULT 0,
        updated_at TEXT,
        PRIMARY KEY(cabinet_id, endpoint)
    );
    CREATE TABLE IF NOT EXISTS wb_order_events(
        cabinet_id INTEGER NOT NULL,
        srid       TEXT NOT NULL,
        sku        INTEGER NOT NULL,
        date       TEXT NOT NULL,
        gross      REAL NOT NULL DEFAULT 0,
        qty        INTEGER NOT NULL DEFAULT 1,
        is_cancel  INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT,
        PRIMARY KEY(cabinet_id, srid)
    );
    CREATE INDEX IF NOT EXISTS idx_wb_order_events_date ON wb_order_events(cabinet_id, date);
    CREATE TABLE IF NOT EXISTS wb_stock_tasks(
        cabinet_id INTEGER PRIMARY KEY,
        task_id    TEXT NOT NULL,
        created_at TEXT,
        updated_at TEXT
    );
    """)
    conn.commit()


def _cooldown_left(conn, cid, endpoint):
    row = conn.execute("SELECT next_allowed_at FROM wb_api_cooldowns WHERE cabinet_id=? AND endpoint=?",
                       (cid, endpoint)).fetchone()
    if not row:
        return 0
    try:
        nxt = dt.datetime.fromisoformat(row[0])
        now = dt.datetime.now(dt.timezone.utc)
        if nxt.tzinfo is None:
            nxt = nxt.replace(tzinfo=dt.timezone.utc)
        return max(0, int((nxt - now).total_seconds()))
    except Exception:
        return 0


def _set_cooldown(conn, cid, endpoint, seconds, status=""):
    if seconds <= 0:
        return
    nxt = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    conn.execute("""INSERT INTO wb_api_cooldowns(cabinet_id,endpoint,next_allowed_at,last_status,updated_at)
        VALUES (?,?,?,?,?)
        ON CONFLICT(cabinet_id,endpoint) DO UPDATE SET
          next_allowed_at=excluded.next_allowed_at, last_status=excluded.last_status, updated_at=excluded.updated_at""",
        (cid, endpoint, nxt.isoformat(timespec="seconds"), status, now))


def _get_cursor(conn, cid, endpoint, d_from, d_to):
    row = conn.execute("SELECT cursor,done,date_to FROM wb_sync_state WHERE cabinet_id=? AND endpoint=?",
                       (cid, endpoint)).fetchone()
    if row and row[2] == d_to and not row[1] and row[0]:
        return row[0], False
    return d_from, True


def _save_cursor(conn, cid, endpoint, d_from, d_to, cursor, done):
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    conn.execute("""INSERT INTO wb_sync_state(cabinet_id,endpoint,date_from,date_to,cursor,done,updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(cabinet_id,endpoint) DO UPDATE SET
          date_from=excluded.date_from, date_to=excluded.date_to, cursor=excluded.cursor,
          done=excluded.done, updated_at=excluded.updated_at""",
        (cid, endpoint, d_from, d_to, cursor, 1 if done else 0, now))


def _recompute_wb_sales_days(conn, cab_id, days):
    """Пересчёт дневных агрегатов из сырых событий, чтобы страницы не затирали друг друга."""
    days = sorted({d for d in days if d})
    if not days:
        return
    q = ",".join("?" for _ in days)
    # WB-агрегаты за день собираем заново из сырых заказов и выкупов/возвратов.
    # Это важно при пагинации Base: следующая страница не должна затирать предыдущую.
    conn.execute(f"DELETE FROM sales WHERE cabinet_id=? AND date IN ({q})", (cab_id, *days))
    conn.execute(f"""INSERT INTO sales (cabinet_id,sku,date,revenue,ordered_units,returns_count,payout)
        SELECT k.cabinet_id, k.sku, k.date,
               COALESCE(o.rev,0), COALESCE(o.qty,0), COALESCE(f.ret,0), COALESCE(f.pay,0)
        FROM (
            SELECT cabinet_id,sku,date FROM wb_order_events WHERE cabinet_id=? AND date IN ({q})
            UNION
            SELECT cabinet_id,sku,date FROM finance_events
            WHERE cabinet_id=? AND date IN ({q}) AND event IN ('sale','return')
        ) k
        LEFT JOIN (
            SELECT cabinet_id,sku,date,SUM(gross) rev,SUM(qty) qty
            FROM wb_order_events WHERE cabinet_id=? AND date IN ({q})
            GROUP BY cabinet_id,sku,date
        ) o ON o.cabinet_id=k.cabinet_id AND o.sku=k.sku AND o.date=k.date
        LEFT JOIN (
            SELECT cabinet_id,sku,date,
                   SUM(CASE WHEN event='return' THEN qty ELSE 0 END) ret,
                   SUM(amount) pay
            FROM finance_events WHERE cabinet_id=? AND date IN ({q}) AND event IN ('sale','return')
            GROUP BY cabinet_id,sku,date
        ) f ON f.cabinet_id=k.cabinet_id AND f.sku=k.sku AND f.date=k.date""",
        (cab_id, *days, cab_id, *days, cab_id, *days, cab_id, *days))


def _upsert_product(conn, cab_id, sku, nm_id, art, parsed, barcode, name):
    conn.execute("""INSERT INTO products
        (cabinet_id,sku,offer_id,model,color,size,barcode,product_id,name,is_archived)
        VALUES (?,?,?,?,?,?,?,?,?,0)
        ON CONFLICT(cabinet_id,sku) DO UPDATE SET
          offer_id=excluded.offer_id, model=excluded.model, color=excluded.color,
          size=excluded.size, barcode=excluded.barcode, product_id=excluded.product_id,
          name=excluded.name""",
        (cab_id, sku, art, parsed.get("model") or art, parsed.get("color") or NO_COLOR,
         parsed.get("size") or UNKNOWN_SIZE, str(barcode or ""), int(nm_id or 0), name or art))


def ingest_wb(conn, cab_id: int, token: str, days: int = 30, date_from: str = None,
              date_to: str = None, force: bool = False, sources=None, client=None) -> dict:
    """Ингест WB с учётом типа токена и лимитов. Возвращает status OK|PART|SCHEDULED|SKIPPED|ERROR."""
    import database as db
    _ensure_wb_tables(conn)
    src = set(sources) if sources else {"sales", "finance", "postings", "stocks", "products"}
    if not (src & {"sales", "finance", "postings", "stocks", "stocks_fbs", "products"}):
        return {"status": "SKIPPED", "notes": "источники WB не выбраны"}
    want = date_from or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    d_to = date_to or dt.date.today().isoformat()
    floor = (dt.date.today() - dt.timedelta(days=SALES_DAYS_LIMIT)).isoformat()
    dfrom = max(want, floor)
    notes = []
    if want < floor:
        notes.append(f"WB хранит оперативные данные {SALES_DAYS_LIMIT} дней — взято с {dfrom}")
    if not force and db.already_synced(conn, cab_id, "wb", want, d_to):
        return {"status": "SKIPPED", "notes": "уже синхронизировано"}

    meta = jwt_meta(token)
    base = is_base_token(meta)
    ttype = meta.get("token_type") or "Unknown"
    cats = set(meta.get("categories") or [])
    if ttype != "Unknown":
        notes.append(f"токен {ttype}" + (", read-only" if meta.get("read_only") else ""))
    if base:
        notes.append("Base-токен рабочий: лимиты WB ~продажи 1/2ч, заказы 1/3ч; грузим по расписанию, не подряд")
    cl = client or WBClient(token, min_interval=FAST_INTERVAL)
    res = {"status": "OK", "orders": 0, "sales": 0, "finance_events": 0,
           "products": 0, "stocks": 0, "pages_sales": 0, "pages_orders": 0,
           "date_from": dfrom, "date_to": d_to, "token_type": ttype}
    prod_seen = set()
    had_data = False
    had_error = False
    scheduled = False

    def need_cat(cat):
        return (not cats) or (cat in cats) or ("Read-only" in cats and cat in cats)

    # ---- ЗАКАЗЫ ----
    if src & {"sales", "postings", "products"}:
        if not need_cat("Statistics"):
            notes.append("заказы пропущены: у токена нет категории Statistics")
            scheduled = True
        else:
            left = _cooldown_left(conn, cab_id, "orders")
            if left > 0:
                notes.append(f"заказы: кулдаун ещё {left//60} мин")
                scheduled = True
            else:
                try:
                    cur, _fresh = _get_cursor(conn, cab_id, "orders", dfrom, d_to)
                    max_pages = 1 if base else MAX_PAGES
                    orders, pages_o, next_cur = cl.orders_all(cur, d_to, max_pages=max_pages)
                    res["pages_orders"] = pages_o
                    raw_count = getattr(cl, "last_raw_count", len(orders))
                    done = raw_count == 0 or next_cur <= cur or (base and raw_count < PAGE_LIMIT)
                    if not base and raw_count >= PAGE_LIMIT and pages_o >= max_pages:
                        done = False
                    _save_cursor(conn, cab_id, "orders", dfrom, d_to, next_cur, done)
                    _set_cooldown(conn, cab_id, "orders", BASE_COOLDOWN["orders"] if base else 2, "OK")
                    if base and not done:
                        notes.append("заказы: загружена часть, продолжение после кулдауна")
                        scheduled = True
                    raw_rows, touched = [], set()
                    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                    for o in orders:
                        nm = int(o.get("nmId") or 0)
                        if not nm:
                            continue
                        d = str(o.get("date") or o.get("lastChangeDate") or "")[:10]
                        if not d:
                            continue
                        art = str(o.get("supplierArticle") or nm)
                        bc = str(o.get("barcode") or "")
                        ts = str(o.get("techSize") or "")
                        sku = wb_sku(nm, bc, ts, art)
                        parsed = parse_wb_article(art, ts)
                        if sku not in prod_seen:
                            _upsert_product(conn, cab_id, sku, nm, art, parsed, bc, o.get("subject") or art)
                            prod_seen.add(sku)
                        gross = float(o.get("priceWithDisc") or o.get("totalPrice") or 0)
                        srid = str(o.get("srid") or "")
                        if not srid:
                            srid = hashlib.sha1(f"{nm}|{bc}|{ts}|{art}|{o.get('date')}|{o.get('lastChangeDate')}".encode()).hexdigest()
                        raw_rows.append((cab_id, srid, sku, d, gross, 1, 1 if o.get("isCancel") else 0, now))
                        touched.add(d)
                    if raw_rows:
                        conn.executemany("""INSERT INTO wb_order_events
                            (cabinet_id,srid,sku,date,gross,qty,is_cancel,updated_at) VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(cabinet_id,srid) DO UPDATE SET
                              sku=excluded.sku, date=excluded.date, gross=excluded.gross,
                              qty=excluded.qty, is_cancel=excluded.is_cancel, updated_at=excluded.updated_at""", raw_rows)
                        _recompute_wb_sales_days(conn, cab_id, touched)
                        res["orders"] = len(raw_rows)
                        had_data = True
                    conn.commit()
                except WBHTTPError as e:
                    had_error = True
                    cd = e.retry_after or (BASE_COOLDOWN["orders"] if base else 60)
                    _set_cooldown(conn, cab_id, "orders", cd, f"HTTP {e.code}")
                    notes.append(f"заказы: {e}; повтор через {cd//60} мин")
                    scheduled = True
                    conn.commit()
                except Exception as e:
                    had_error = True
                    notes.append("заказы: " + str(e)[:140])
                    conn.commit()

    # ---- ВЫКУП / ВОЗВРАТ ----
    if src & {"sales", "finance", "products"}:
        if not need_cat("Statistics"):
            notes.append("продажи пропущены: у токена нет категории Statistics")
            scheduled = True
        else:
            left = _cooldown_left(conn, cab_id, "sales")
            if left > 0:
                notes.append(f"продажи: кулдаун ещё {left//60} мин")
                scheduled = True
            else:
                try:
                    cur, _fresh = _get_cursor(conn, cab_id, "sales", dfrom, d_to)
                    max_pages = 1 if base else MAX_PAGES
                    sales_rows, pages_s, next_cur = cl.sales_all(cur, d_to, max_pages=max_pages)
                    res["pages_sales"] = pages_s
                    raw_count = getattr(cl, "last_raw_count", len(sales_rows))
                    done = raw_count == 0 or next_cur <= cur or (base and raw_count < PAGE_LIMIT)
                    if not base and raw_count >= PAGE_LIMIT and pages_s >= max_pages:
                        done = False
                    _save_cursor(conn, cab_id, "sales", dfrom, d_to, next_cur, done)
                    _set_cooldown(conn, cab_id, "sales", BASE_COOLDOWN["sales"] if base else 2, "OK")
                    if base and not done:
                        notes.append("продажи: загружена часть, продолжение после кулдауна")
                        scheduled = True
                    fe = []
                    touched = set()
                    for s in sales_rows:
                        nm = int(s.get("nmId") or 0)
                        if not nm:
                            continue
                        d = str(s.get("date") or s.get("lastChangeDate") or "")[:10]
                        if not d:
                            continue
                        art = str(s.get("supplierArticle") or nm)
                        bc = str(s.get("barcode") or "")
                        ts = str(s.get("techSize") or "")
                        sku = wb_sku(nm, bc, ts, art)
                        parsed = parse_wb_article(art, ts)
                        if sku not in prod_seen:
                            _upsert_product(conn, cab_id, sku, nm, art, parsed, bc, s.get("subject") or art)
                            prod_seen.add(sku)
                        is_ret = str(s.get("saleID", "")).startswith("R")
                        gross = float(s.get("priceWithDisc") or 0)
                        pay = float(s.get("forPay") or 0)
                        spp = float(s.get("spp") or 0)
                        finished = float(s.get("finishedPrice") or 0) or round(gross * (1 - spp / 100.0), 2)
                        sign = -1 if is_ret else 1
                        fe.append((cab_id, d, str(s.get("saleID") or s.get("srid") or ""), sku,
                                   "return" if is_ret else "sale", 0, 1,
                                   sign * gross, sign * finished, 0, 0, sign * pay))
                        touched.add(d)
                    if fe:
                        conn.executemany("""INSERT OR REPLACE INTO finance_events
                            (cabinet_id,date,accrual_id,sku,event,type_id,qty,sale_amount,realiz,commission,logistics,amount)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", fe)
                        res["finance_events"] = len(fe)
                        had_data = True
                    if touched:
                        _recompute_wb_sales_days(conn, cab_id, touched)
                        res["sales"] = len(touched)
                        had_data = True
                    res["products"] = len(prod_seen)
                    conn.commit()
                except WBHTTPError as e:
                    had_error = True
                    cd = e.retry_after or (BASE_COOLDOWN["sales"] if base else 60)
                    _set_cooldown(conn, cab_id, "sales", cd, f"HTTP {e.code}")
                    notes.append(f"продажи: {e}; повтор через {cd//60} мин")
                    scheduled = True
                    conn.commit()
                except Exception as e:
                    had_error = True
                    notes.append("продажи: " + str(e)[:140])
                    conn.commit()

    # ---- ОСТАТКИ ----
    if "stocks" in src:
        if not need_cat("Analytics"):
            notes.append("остатки пропущены: у токена нет категории Analytics")
            scheduled = True
        else:
            left = _cooldown_left(conn, cab_id, "stocks_create")
            task_row = conn.execute("SELECT task_id FROM wb_stock_tasks WHERE cabinet_id=?", (cab_id,)).fetchone()
            if left > 0 and not task_row:
                notes.append(f"остатки: кулдаун ещё {left//60} мин")
                scheduled = True
            else:
                try:
                    stocks = cl.stocks(task_id=task_row[0] if task_row else None)
                    conn.execute("DELETE FROM wb_stock_tasks WHERE cabinet_id=?", (cab_id,))
                    _set_cooldown(conn, cab_id, "stocks_create", BASE_COOLDOWN["stocks_create"] if base else 61, "OK")
                    st = defaultdict(int)
                    for s in stocks:
                        nm = int(s.get("nmId") or 0)
                        if not nm:
                            continue
                        art = str(s.get("supplierArticle") or nm)
                        bc = str(s.get("barcode") or "")
                        ts = str(s.get("techSize") or "")
                        sku = wb_sku(nm, bc, ts, art)
                        if sku not in prod_seen:
                            parsed = parse_wb_article(art, ts)
                            _upsert_product(conn, cab_id, sku, nm, art, parsed, bc, s.get("subject") or art)
                            prod_seen.add(sku)
                        st[sku] += int(s.get("quantity") or 0)
                    # v2.7.6: обновляем ТОЛЬКО FBO (warehouse_remains = склады WB).
                    # FBS (склады продавца) — отдельный источник, не затираем и не выдумываем.
                    conn.execute("DELETE FROM stocks WHERE cabinet_id=? AND wh_type='fbo'", (cab_id,))
                    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                    conn.executemany("""INSERT INTO stocks (cabinet_id,sku,wh_type,quantity,reserved,updated_at)
                        VALUES (?,?,?,?,0,?)""",
                        [(cab_id, sku, "fbo", q, now) for sku, q in st.items()])
                    conn.commit()
                    res["stocks"] = len(st)
                    had_data = True
                except WBStockPending as e:
                    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                    conn.execute("""INSERT INTO wb_stock_tasks(cabinet_id,task_id,created_at,updated_at)
                        VALUES (?,?,?,?) ON CONFLICT(cabinet_id) DO UPDATE SET
                          task_id=excluded.task_id, updated_at=excluded.updated_at""",
                        (cab_id, e.task_id, now, now))
                    _set_cooldown(conn, cab_id, "stocks_create", BASE_COOLDOWN["stocks_create"] if base else 6, "PENDING")
                    notes.append("остатки: отчёт ещё формируется, продолжим по тому же taskId после кулдауна")
                    scheduled = True
                    conn.commit()
                except WBHTTPError as e:
                    had_error = True
                    cd = e.retry_after or (BASE_COOLDOWN["stocks_create"] if base else 61)
                    _set_cooldown(conn, cab_id, "stocks_create", cd, f"HTTP {e.code}")
                    notes.append(f"остатки: {e}; повтор через {cd//60} мин")
                    scheduled = True
                    conn.commit()
                except Exception as e:
                    notes.append("остатки пропущены: " + str(e)[:140])
                    res["status"] = "PART"
                    conn.commit()

    # ---- ОСТАТКИ FBS (опционально, v2.7.6) ----
    if "stocks_fbs" in src:
        if not need_cat("Marketplace"):
            notes.append("FBS пропущен: у токена нет категории Marketplace")
        else:
            try:
                bcs = [r[0] for r in conn.execute(
                    "SELECT DISTINCT barcode FROM products WHERE cabinet_id=? AND barcode!=''", (cab_id,))]
                fbs = cl.stocks_fbs(bcs)
                by_sku = defaultdict(int)
                bc2sku = {r[0]: r[1] for r in conn.execute(
                    "SELECT barcode, sku FROM products WHERE cabinet_id=? AND barcode!=''", (cab_id,))}
                for s in fbs:
                    sku = bc2sku.get(s["barcode"])
                    if sku is not None:
                        by_sku[sku] += s["amount"]
                conn.execute("DELETE FROM stocks WHERE cabinet_id=? AND wh_type='fbs'", (cab_id,))
                now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                conn.executemany("""INSERT INTO stocks (cabinet_id,sku,wh_type,quantity,reserved,updated_at)
                    VALUES (?,?,?,?,0,?)""", [(cab_id, sku, "fbs", q, now) for sku, q in by_sku.items()])
                conn.commit()
                res["stocks_fbs"] = len(by_sku)
                had_data = True
            except Exception as e:
                notes.append("FBS остатки пропущены (нужна живая проверка): " + str(e)[:140])
                conn.commit()

    res["products"] = len(prod_seen)
    try:
        db.normalize_mp_labels(conn)   # единая парадигма имён с Ozon (без дублей)
    except Exception:
        pass
    if had_error and not had_data:
        res["status"] = "ERROR"
    elif had_error or scheduled:
        res["status"] = "SCHEDULED" if scheduled and not had_data else "PART"
    if notes:
        res["notes"] = "; ".join(notes)
    return res


def diagnose_token(token: str) -> dict:
    """Локальная диагностика токена без сети: тип, категории, лимиты, рекомендация."""
    meta = jwt_meta(token)
    cats = set(meta.get("categories") or [])
    missing = [c for c in ("Statistics", "Analytics", "Finance", "Documents") if c not in cats]
    base = is_base_token(meta)
    rec = []
    if base:
        rec.append("Base подходит для аналитики, но медленнее: продажи ~1 запрос/2ч, заказы ~1/3ч. Personal (read-only) не обязателен, но ускорит загрузку до ~1 запроса/мин.")
    if missing:
        rec.append("Добавьте категории: " + ", ".join(missing))
    if not meta.get("read_only"):
        rec.append("Для аналитики достаточно read-only; не выдавайте права на запись.")
    return {"token_type": meta.get("token_type"), "acc": meta.get("acc"),
            "expires_at": meta.get("exp"), "read_only": meta.get("read_only"),
            "categories": sorted(cats), "missing_categories": missing,
            "rate_limits": BASE_COOLDOWN if base else {"orders": REPORT_INTERVAL, "sales": REPORT_INTERVAL},
            "recommendation": " ".join(rec) or "Токен подходит для аналитики"}
