# -*- coding: utf-8 -*-
"""HTTP-клиенты Ozon Seller API и Performance API.

Только стандартная библиотека (Windows 11, Python 3.9+, pip не нужен).
* Rate-limit: пауза между запросами (настраивается в config).
* Ретраи: 429/5xx — экспоненциальная задержка (до 6 попыток).
* Каждый ответ сохраняется в data/raw/<cabinet>/... .json
"""
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("ozon_api")


class OzonAPIError(Exception):
    def __init__(self, status, body, path):
        self.status = status
        self.body = body
        super().__init__(f"Ozon API {path}: HTTP {status}: {str(body)[:300]}")


class _Throttle:
    """Адаптивный rate-limiter.

    Базовый интервал — быстрый (как в версии с Premium-подписками).
    При 429 клиент поднимает интервал до подсказанного площадкой и держит его
    некоторое число успешных запросов, затем плавно возвращается к базовому.
    Так быстрые кабинеты не тормозят, а квота всё равно соблюдается.
    """

    def __init__(self, min_interval: float):
        self.base = float(min_interval)
        self.min_interval = float(min_interval)
        self._last = 0.0
        self._ok_streak = 0
        self._lock = threading.Lock()   # perf-отчёты отправляются в несколько потоков

    def wait(self):
        with self._lock:
            delta = time.monotonic() - self._last
            if delta < self.min_interval:
                time.sleep(self.min_interval - delta)
            self._last = time.monotonic()

    def on_success(self):
        if self.min_interval <= self.base:
            return
        self._ok_streak += 1
        if self._ok_streak >= 20:                 # 20 удачных запросов — можно ускоряться
            self._ok_streak = 0
            self.min_interval = max(self.base, self.min_interval / 2)
            log.info("лимит: интервал снижен до %.1fс", self.min_interval)

    def on_429(self, hint: float = 0.0):
        self._ok_streak = 0
        # Не меньше 15 с и не больше 120 с: суточную квоту долбить бессмысленно.
        step = max(hint, self.min_interval * 2, 15.0)
        self.min_interval = min(120.0, step)
        log.warning("лимит 429: интервал поднят до %.1fс", self.min_interval)


class OzonSellerAPI:
    """Seller API: https://api-seller.ozon.ru (Client-Id + Api-Key)."""

    def __init__(self, cabinet: dict, raw_dir: Path,
                 min_interval: float = 0.4, timeout: int = 60, max_retries: int = 6):
        self.cabinet = cabinet
        self.headers = {
            "Client-Id": cabinet["client_id"],
            "Api-Key": cabinet["api_key"],
            "Content-Type": "application/json",
        }
        self.raw_dir = Path(raw_dir) / cabinet["slug"]
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.throttle = _Throttle(min_interval)
        self._throttles = {}         # отдельные троттлы для тяжёлых методов
        self.timeout = timeout
        self.max_retries = max_retries
        self.raw_files = []          # сырые JSON текущего шага ETL
        # Аналитика: отдельный адаптивный троттл (база 3 с, при 429 замедляется)
        try:
            import config as _cfg
            self.analytics_interval = float(getattr(_cfg, "RATE_LIMIT_ANALYTICS", 3.0))
        except Exception:
            self.analytics_interval = 3.0

    def _get_throttle(self, min_interval):
        """Общий троттл на метод-группу (сохраняет паузу между вызовами)."""
        if not min_interval:
            return self.throttle
        if min_interval not in self._throttles:
            self._throttles[min_interval] = _Throttle(min_interval)
        return self._throttles[min_interval]

    # ---------- низкоуровневый запрос ----------
    def request(self, path: str, body=None, method: str = "POST",
                raw_prefix: str = "resp", min_interval: float = None) -> dict:
        throttle = self._get_throttle(min_interval)

        url = "https://api-seller.ozon.ru" + path
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        last_err = None

        for attempt in range(self.max_retries):
            throttle.wait()
            req = urllib.request.Request(url, data=data, headers=self.headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    payload = r.read()
                    self._save_raw(raw_prefix, path, payload)
                    throttle.on_success()
                    return json.loads(payload.decode("utf-8"))
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", "replace")
                # 429 / 5xx — повторяем с экспоненциальной задержкой
                if e.code in (429, 500, 502, 503, 504) and attempt < self.max_retries - 1:
                    # v3.0: уважаем заголовки лимитов Ozon вместо слепого backoff.
                    hdr = (e.headers.get("Retry-After")
                           or e.headers.get("X-Ratelimit-Retry")
                           or e.headers.get("ratelimit-reset"))
                    try:
                        delay = float(hdr) if hdr else 0.0
                    except (TypeError, ValueError):
                        delay = 0.0
                    if delay <= 0:
                        delay = min(120, 2 ** attempt * 3)
                    if e.code == 429:
                        throttle.on_429(delay)
                        delay = max(delay, 15.0)   # суточные/минутные квоты не долбим
                    delay = min(delay, 300.0)
                    log.warning("HTTP %s на %s, повтор через %.1fс (заголовок лимита: %s)",
                                e.code, path, delay, hdr or "нет")
                    time.sleep(delay)
                    last_err = OzonAPIError(e.code, err_body, path)
                    continue
                raise OzonAPIError(e.code, err_body, path)
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < self.max_retries - 1:
                    delay = min(60, 2 ** attempt * 2)
                    log.warning("Сеть: %s, повтор %s через %sс", e, path, delay)
                    time.sleep(delay)
                    last_err = e
                    continue
                raise
        raise last_err  # pragma: no cover

    def _save_raw(self, prefix: str, path: str, payload: bytes):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        safe = re.sub(r"[^A-Za-z0-9_]+", "_", path.strip("/"))[:60]
        fname = f"{prefix}_{safe}_{stamp}.json"
        fpath = self.raw_dir / fname
        fpath.write_bytes(payload)
        self.raw_files.append(str(fpath))

    # ---------- бизнес-методы ----------
    def product_list_all(self, visibility: str = "ALL"):
        """Генератор страниц /v3/product/list."""
        last_id = ""
        page = 0
        while True:
            page += 1
            resp = self.request("/v3/product/list",
                                {"filter": {"visibility": visibility}, "limit": 1000, "last_id": last_id},
                                raw_prefix=f"product_list_p{page}")
            result = resp.get("result", {})
            items = result.get("items", [])
            if items:
                yield items
            last_id = result.get("last_id", "")
            if not last_id or not items:
                return

    def product_info_list(self, product_ids: list):
        """/v3/product/info/list батчами (ответ: {"items": [...]})."""
        out = []
        for i in range(0, len(product_ids), 100):
            batch = product_ids[i:i + 100]
            resp = self.request("/v3/product/info/list", {"product_id": batch},
                                raw_prefix=f"product_info_{i // 100:03d}")
            out.extend(resp.get("items", []))
        return out

    def product_stocks(self, skus: list = None):
        """/v4/product/info/stocks: пагинация last_id (фильтр по sku Ozon игнорирует)."""
        out, cursor, page = [], "", 0
        while True:
            page += 1
            resp = self.request("/v4/product/info/stocks",
                                {"filter": {"visibility": "ALL"},
                                 "limit": 1000, "cursor": cursor},
                                raw_prefix=f"stocks_p{page}")
            items = resp.get("items") or []
            out.extend(items)
            cursor = resp.get("cursor") or ""
            if not items or not cursor:
                return out

    def warehouse_list(self):
        """/v2/warehouse/list: склады продавца (FBS / first-mile)."""
        resp = self.request("/v2/warehouse/list", {}, raw_prefix="warehouse_list")
        return resp.get("warehouses") or []

    def stock_on_warehouses(self):
        """/v2/analytics/stock_on_warehouses: остатки ФБО по ИМЕНАМ складов (пагинация offset)."""
        out, off = [], 0
        while True:
            resp = self.request("/v2/analytics/stock_on_warehouses",
                                {"limit": 1000, "offset": off},
                                raw_prefix=f"stock_on_wh_{off // 1000:03d}")
            rows = ((resp or {}).get("result") or {}).get("rows") or []
            out.extend(rows)
            if len(rows) < 1000:
                return out
            off += 1000

    def stocks_fbo_by_warehouse(self, skus: list):
        """/v1/product/info/stocks-by-warehouse/fbo: остатки ФБО по складам (чанки по 500 sku)."""
        out = []
        for i in range(0, len(skus), 500):
            resp = self.request("/v1/product/info/stocks-by-warehouse/fbo",
                                {"skus": skus[i:i + 500], "limit": 1000},
                                raw_prefix=f"stocks_fbo_wh_{i // 500:03d}")
            out.extend(resp.get("products") or [])
        return out

    def stocks_fbs_by_warehouse(self, skus: list):
        """/v2/product/info/stocks-by-warehouse/fbs: остатки ФБС по складам (чанки по 500 sku).
        В ответе есть warehouse_name."""
        out = []
        for i in range(0, len(skus), 500):
            resp = self.request("/v2/product/info/stocks-by-warehouse/fbs",
                                {"sku": skus[i:i + 500], "limit": 1000},
                                raw_prefix=f"stocks_fbs_wh_{i // 500:03d}")
            out.extend(resp.get("products") or [])
        return out

    def product_prices(self, skus: list = None):
        """/v5/product/info/prices: пагинация last_id (фильтр по sku Ozon игнорирует)."""
        out, cursor, page = [], "", 0
        while True:
            page += 1
            resp = self.request("/v5/product/info/prices",
                                {"filter": {"visibility": "ALL"},
                                 "limit": 1000, "cursor": cursor},
                                raw_prefix=f"prices_p{page}")
            items = resp.get("items") or []
            out.extend(items)
            cursor = resp.get("cursor") or ""
            if not items or not cursor:
                return out

    def analytics_data(self, date_from: str, date_to: str, metrics: list,
                       dimensions: list = None):
        """/v1/analytics/data с пагинацией offset. Возвращает все строки result.data."""
        dimensions = dimensions or ["sku", "day"]
        rows, offset = [], 0
        page = 0
        max_pages = 200              # жёсткий предел страниц (правило агента §8)
        seen_offsets = set()
        while page < max_pages:
            page += 1
            if offset in seen_offsets:
                log.warning("analytics/data: повтор offset=%s, остановка пагинации", offset)
                break
            seen_offsets.add(offset)
            resp = self.request("/v1/analytics/data", {
                "date_from": date_from, "date_to": date_to,
                "metrics": metrics, "dimension": dimensions,
                "limit": 1000, "offset": offset,
            }, raw_prefix=f"analytics_p{page}", min_interval=self.analytics_interval)
            data = resp.get("result", {}).get("data", [])
            rows.extend(data)
            if len(data) < 1000:
                return rows
            offset += 1000

    def finance_accrual_by_day(self, date: str):
        """Генератор страниц /v1/finance/accrual/by-day (по одному дню)."""
        last_id = ""
        page = 0
        while True:
            page += 1
            resp = self.request("/v1/finance/accrual/by-day",
                                {"date": date, "last_id": last_id, "limit": 1000},
                                raw_prefix=f"accrual_{date}_p{page}",
                                min_interval=1.0)
            accruals = resp.get("accruals", [])
            if accruals:
                yield accruals
            last_id = resp.get("last_id", "")
            if not last_id or not accruals:
                return

    def _postings(self, path: str, date: str, extra_with: dict = None):
        """Курсорная пагинация списков отправлений (лимит API: 100/стр)."""
        since = f"{date}T00:00:00.000Z"
        to = f"{date}T23:59:59.999Z"
        with_flags = {"analytics_data": False, "barcodes": False, "financial_data": False}
        if extra_with:
            with_flags.update(extra_with)
        cursor = ""
        page = 0
        while True:
            page += 1
            resp = self.request(path, {
                "dir": "DESC",
                "filter": {"since": since, "to": to},
                "limit": 100, "cursor": cursor, "with": with_flags,
            }, raw_prefix=f"postings_{path.split('/')[-2]}_{date}_p{page}")
            result = resp.get("result", resp)     # v3/v4 отвечают без обёртки result
            postings = result.get("postings", [])
            if postings:
                yield postings
            cursor = result.get("cursor", "")
            if not result.get("has_next") or not postings:
                return

    def postings_fbo(self, date: str):
        """/v3/posting/fbo/list — отправления FBO за день."""
        return self._postings("/v3/posting/fbo/list", date)

    def postings_fbs(self, date: str):
        """/v4/posting/fbs/list — отправления FBS за день."""
        return self._postings("/v4/posting/fbs/list", date,
                              extra_with={"product_exemplars": False})


class OzonPerformanceAPI:
    """Performance API: https://api-performance.ozon.ru (OAuth client_credentials).

    Отчёты асинхронные: POST /api/client/statistics/json -> UUID ->
    GET /api/client/statistics/{UUID} (state OK) -> GET /api/client/statistics/report?UUID=
    """

    def __init__(self, cabinet: dict, raw_dir: Path, timeout: int = 60):
        self.cabinet = cabinet
        self.raw_dir = Path(raw_dir) / cabinet["slug"]
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self._token = None
        self._token_exp = 0.0
        self.raw_files = []
        self.throttle = _Throttle(0.5)

    # ---------- базовый запрос ----------
    def _request(self, path: str, body=None, method: str = "GET", auth: bool = True,
                 form: dict = None, raw_prefix: str = "perf"):
        url = "https://api-performance.ozon.ru" + path
        headers = {}
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        else:
            data = None
        if auth:
            headers["Authorization"] = "Bearer " + self.token()

        last_err = None
        for attempt in range(6):
            self.throttle.wait()
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    payload = r.read()
                    self._save_raw(raw_prefix, path, payload)
                    return json.loads(payload.decode("utf-8"))
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", "replace")
                if e.code == 401 and auth and attempt == 0:
                    self._token = None           # токен протух — обновим
                    continue
                if e.code in (429, 500, 502, 503, 504) and attempt < 5:
                    time.sleep(min(60, 2 ** attempt * 3))
                    last_err = OzonAPIError(e.code, err_body, path)
                    continue
                raise OzonAPIError(e.code, err_body, path)
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 5:
                    time.sleep(min(60, 2 ** attempt * 3))
                    last_err = e
                    continue
                raise
        raise last_err

    def _save_raw(self, prefix, path, payload: bytes):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        safe = re.sub(r"[^A-Za-z0-9_]+", "_", path.strip("/"))[:60]
        fpath = self.raw_dir / f"{prefix}_{safe}_{stamp}.json"
        fpath.write_bytes(payload)
        self.raw_files.append(str(fpath))

    # ---------- публичные методы ----------
    def token(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        resp = self._request("/token", method="POST", auth=False, form={
            "grant_type": "client_credentials",
            "client_id": self.cabinet["perf_client_id"],
            "client_secret": self.cabinet["perf_client_secret"],
        }, raw_prefix="perf_token")
        self._token = resp["access_token"]
        self._token_exp = time.time() + float(resp.get("expires_in", 1800))
        return self._token

    def campaigns(self) -> list:
        return self._request("/api/client/campaign", raw_prefix="perf_campaigns").get("list", [])

    def product_campaigns_spend(self) -> dict:
        """CSV /api/client/statistics/campaign/product -> {campaign_id: расход, ₽}.

        Единственный быстрый способ узнать, у каких товарных кампаний ЕСТЬ расход,
        не запрашивая 200+ асинхронных отчётов.
        """
        import csv
        import io
        url = "https://api-performance.ozon.ru/api/client/statistics/campaign/product"
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.token()})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            text = r.read().decode("utf-8-sig")
        fpath = self.raw_dir / f"perf_campaign_product_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.csv"
        fpath.write_text(text, encoding="utf-8")
        self.raw_files.append(str(fpath))

        spend = {}
        rows = list(csv.reader(io.StringIO(text), delimiter=";"))
        if not rows:
            return spend
        header = rows[0]
        i_spend = next((i for i, c in enumerate(header) if c.strip().startswith("Расход")), None)
        if i_spend is None:
            return spend
        for row in rows[1:]:
            if not row or len(row) <= i_spend:
                continue
            try:
                spend[str(row[0]).strip()] = float(
                    (row[i_spend] or "0").replace("\u00a0", "").replace(" ", "").replace(",", "."))
            except ValueError:
                continue
        return spend

    def submit_statistics(self, campaign_ids: list, date_from: str, date_to: str) -> str:
        """Отправка отчёта (не более 10 кампаний). Возвращает UUID."""
        resp = self._request("/api/client/statistics/json", method="POST", body={
            "campaigns": [str(c) for c in campaign_ids],
            "dateFrom": date_from, "dateTo": date_to, "groupBy": "DATE",
        }, raw_prefix="perf_stat_submit")
        return resp["UUID"]

    def report_state(self, uuid: str) -> str:
        """Состояние асинхронного отчёта: OK / ERROR / FAILED / в работе."""
        return self._request(f"/api/client/statistics/{uuid}",
                             raw_prefix="perf_stat_state").get("state", "")

    def wait_statistics(self, uuid: str, timeout: int = 240, poll: int = 6) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            resp = self._request(f"/api/client/statistics/{uuid}", raw_prefix="perf_stat_state")
            state = resp.get("state", "")
            if state == "OK":
                return True
            if state in ("ERROR", "FAILED"):
                log.error("Отчёт %s не сформирован: %s", uuid, state)
                return False
            time.sleep(poll)
        return False

    def get_report(self, uuid: str) -> dict:
        return self._request("/api/client/statistics/report?UUID=" + urllib.parse.quote(uuid),
                             raw_prefix=f"perf_report_{uuid[:8]}")
