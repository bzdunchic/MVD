# -*- coding: utf-8 -*-
"""MVD · L1/L2 — схема SQLite.

Правило №17 из ПРАВИЛА_АГЕНТА.md: DDL применяется ОДИН РАЗ на файл БД за процесс,
не на каждый запрос (иначе `database is locked` во время загрузки).
Правило: отсутствие данных = NULL, никогда не 0.
Префиксы таблиц по источнику, чтобы никогда не смешивать базы (архитектура §2).
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(ROOT / "data" / "mvd.db")

_initialized = set()          # файлы БД, где схема уже применена (правило №17)
_lock = threading.Lock()

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- ── происхождение и доказательная база ─────────────────────────────
CREATE TABLE IF NOT EXISTS src_call (
  id          INTEGER PRIMARY KEY,
  source      TEXT NOT NULL,            -- truestats | cabinet | onec | mvd
  method      TEXT, path TEXT, body     TEXT,
  file        TEXT UNIQUE,               -- сырой ответ на диске = естественный ключ
  fetched_at  TEXT, period_from TEXT, period_to TEXT,
  rows        INTEGER, note TEXT
);

CREATE TABLE IF NOT EXISTS ts_meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS ts_accounts (
  id TEXT PRIMARY KEY, name TEXT, account_type INTEGER, marketplace TEXT
);

CREATE TABLE IF NOT EXISTS ts_metric_dict (
  slug TEXT PRIMARY KEY, header TEXT, suffix TEXT, filter_type TEXT,
  kind TEXT,                             -- flow | stock | percent | count | text | json
  base TEXT,                             -- для percent/stock: из каких величин пересчитать
  hint TEXT, seen_in TEXT                -- catalog | agg | kpi | products
);

-- ── L1: атомарные факты ────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS ts_facts_daily (
  day TEXT NOT NULL, metric TEXT NOT NULL, value REAL, raw TEXT,
  PRIMARY KEY (day, metric)
);
CREATE TABLE IF NOT EXISTS ts_agg_summary (                 -- summary за ВЕСЬ период, не за день
  metric TEXT PRIMARY KEY, value REAL, raw TEXT
);
CREATE TABLE IF NOT EXISTS ts_metric_shape (                -- как метрика ведёт себя по дням
  metric TEXT PRIMARY KEY, days INTEGER, uniq INTEGER, is_constant INTEGER,
  agg_rule TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS ts_kpi (
  metric TEXT PRIMARY KEY, value REAL, raw TEXT
);
CREATE TABLE IF NOT EXISTS ts_waterfall (
  idx INTEGER PRIMARY KEY, title TEXT, amount REAL
);
CREATE TABLE IF NOT EXISTS ts_breakdown (
  kind TEXT, idx INTEGER, title TEXT, amount REAL, payload TEXT,
  PRIMARY KEY (kind, idx)
);
CREATE TABLE IF NOT EXISTS ts_products (
  article TEXT, account_id TEXT, account_type INTEGER, marketplace TEXT,
  name TEXT, brand TEXT, category TEXT, vendor_code TEXT, image TEXT, link TEXT,
  group_id TEXT, group_name TEXT, has_multiple_sizes INTEGER, sizes_count INTEGER,
  realisation REAL, sales REAL, orders REAL, orders_count INTEGER, profit REAL,
  profit_fin REAL, cost_of_sales REAL, commission REAL, logistics REAL,
  storage REAL, advertising REAL, returns REAL, refunds INTEGER, sales_count INTEGER,
  stock_balance INTEGER, profitability REAL, drr REAL, drr_sum REAL, gmroi REAL,
  sales_turnover REAL, comments_count INTEGER, cost REAL, spp REAL,
  share_in_total_profit REAL, extra TEXT,
  PRIMARY KEY (article, account_id)
);
CREATE TABLE IF NOT EXISTS ts_widgets (
  kind TEXT, rank INTEGER, payload TEXT, PRIMARY KEY (kind, rank)
);
CREATE TABLE IF NOT EXISTS ts_readiness (
  account_id TEXT, data_type TEXT, status TEXT, last_date TEXT, error TEXT,
  PRIMARY KEY (account_id, data_type)
);
CREATE TABLE IF NOT EXISTS ts_sync_watermark (
  job TEXT PRIMARY KEY, last_day TEXT, last_run TEXT, rows INTEGER, status TEXT, note TEXT
);

-- ── слой кабинетов (поведение/цена — того нет в TS) ────────────────
CREATE TABLE IF NOT EXISTS cab_funnel (
  day TEXT, marketplace TEXT, account_id TEXT, nm_id TEXT, metric TEXT, value REAL, name TEXT,
  PRIMARY KEY (day, marketplace, account_id, nm_id, metric)
);
-- реестр кабинетов: как показывать, к какому юрлицу относится и откуда это известно
CREATE TABLE IF NOT EXISTS cab_registry (
  marketplace TEXT, ts_name TEXT, label TEXT, brand TEXT,
  legal_entity TEXT, tin TEXT, trademark TEXT, account_id TEXT,
  source TEXT, note TEXT, updated_at TEXT,
  PRIMARY KEY (marketplace, ts_name)
);
CREATE TABLE IF NOT EXISTS cab_sync_state (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS cab_keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  marketplace TEXT NOT NULL, slug TEXT NOT NULL, label TEXT,
  client_id TEXT, api_key TEXT, secret TEXT,
  active INTEGER NOT NULL DEFAULT 1, note TEXT,
  last_check TEXT, last_status TEXT,
  UNIQUE (marketplace, slug)
);

-- ── приём 1С (пока в статусе «ожидание») ───────────────────────────
CREATE TABLE IF NOT EXISTS onec_inbox_files (
  path TEXT PRIMARY KEY, size INTEGER, mtime TEXT, sha TEXT,
  status TEXT, rows_parsed INTEGER, message TEXT, seen_at TEXT
);

-- ── мастер-номенклатура и сверка ───────────────────────────────────
CREATE TABLE IF NOT EXISTS master_model (
  master_id TEXT PRIMARY KEY, brand TEXT, model TEXT, color TEXT, size TEXT,
  ean TEXT, vendor_code TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS master_alias (
  marketplace TEXT, nm_id TEXT, article TEXT, master_id TEXT, note TEXT,
  PRIMARY KEY (marketplace, nm_id, article)
);
-- сопоставление товар -> группа. TS остаётся read-only: перенос живёт здесь,
-- в ts_products не пишем никогда (иначе разбор его затрёт).
CREATE TABLE IF NOT EXISTS map_article_group (
    article    TEXT    NOT NULL,
    account_id INTEGER NOT NULL DEFAULT 0,
    group_name TEXT    NOT NULL,
    note       TEXT,
    updated_at TEXT,
    PRIMARY KEY (article, account_id)
);

CREATE TABLE IF NOT EXISTS reconciliation (
  day TEXT, metric TEXT, src_a TEXT, val_a REAL, src_b TEXT, val_b REAL,
  delta REAL, tol REAL, verdict TEXT, PRIMARY KEY (day, metric, src_a, src_b)
);

-- Размеры со штрихкодами (POST /reporting/main/products/sizes). Ключ — строка размера
-- за конкретное окно: «заказы за 7 дней» и «за 30 дней» — разные факты.
CREATE TABLE IF NOT EXISTS ts_sizes (
  article TEXT NOT NULL, size TEXT NOT NULL, nm_id TEXT, ts_account TEXT, mp TEXT, cab TEXT,
  frm TEXT NOT NULL, to_d TEXT NOT NULL, barcode TEXT, barcodes TEXT, pulled_at TEXT,
  ordersCount REAL, salesCount REAL, realisation REAL, sales REAL, profit REAL, cost REAL,
  costOfSales REAL, commission REAL, logistics REAL, storage REAL, advertisingExpense REAL,
  returns REAL, returnsCount REAL, refunds REAL, totalPaid REAL, totalSales REAL,
  stockBalance REAL, stockBalanceInWh REAL, fbsStockBalance REAL, stockBalanceOverall REAL,
  stockBalanceInWayToClient REAL, stockBalanceInWayFromClient REAL,
  userWarehouseStockBalance REAL, toTransfer REAL, averagePriceBeforeSPP REAL,
  averagePriceAfterSPP REAL, averageRedemption REAL,
  PRIMARY KEY (article, size, frm, to_d)
);
CREATE INDEX IF NOT EXISTS ix_sizes_nm ON ts_sizes(nm_id, frm, to_d);
CREATE INDEX IF NOT EXISTS ix_sizes_barcode ON ts_sizes(barcode);

-- Склады из TS (POST /warehouse/stock-balance/v2/warehouses): список для подсказки «куда везти».
CREATE TABLE IF NOT EXISTS ts_warehouses (
  wh_id TEXT PRIMARY KEY, name TEXT, grp TEXT, mp TEXT, qty REAL, in_transit REAL,
  articles INTEGER, pulled_at TEXT
);


-- Наши штрихкоды и остатки из кабинета площадки (Ozon /v3/product/info/list). Ключ — SKU:
-- именно он приходит из TrueStats, им и сцепляем сущности (правило пользователя: баркод TS
-- подозрительный, в Excel едет баркод кабинета).
CREATE TABLE IF NOT EXISTS cab_products (
  mp TEXT NOT NULL, cab TEXT NOT NULL, sku TEXT NOT NULL, product_id TEXT, offer_id TEXT,
  model_id TEXT, name TEXT, barcode TEXT, barcodes TEXT, fbo REAL, fbo_reserved REAL,
  fbs REAL, is_archive INTEGER, sizes TEXT, pulled_at TEXT,
  PRIMARY KEY (mp, cab, sku)
);
CREATE INDEX IF NOT EXISTS ix_cabprod_offer ON cab_products(offer_id);
CREATE INDEX IF NOT EXISTS ix_cabprod_barcode ON cab_products(barcode);

/* ── БАЗА ЗНАНИЙ по штрихкодам (GTIN) ──────────────────────────────────────
   Наш главный ключ одинаков для всех площадок: официальный EAN-13/GTIN вида 46….
   В 1С номенклатура тоже живёт по баркоду, поэтому связываем артикулы площадок
   именно им, а не названием модели.
   kb_sku   — «кто этот штрихкод на каждой площадке»: SKU/Offer_ID карточки Ozon,
              nmID/vendorCode WB, артикул ЯМ + размер.
   kb_gtin  — сам штрихкод: нормализованные модель/цвет/размер, где встречается.
   kb_model — иерархия: модель → цвета → размеры → площадки (для витрин и дрилла).
   kb_flag  — что база считает спорным (конфликт имён у одного GTIN, невалидная EAN). */
CREATE TABLE IF NOT EXISTS kb_sku (
  gtin TEXT NOT NULL, mp TEXT NOT NULL, cab TEXT, card_article TEXT, size_article TEXT,
  chrt_id TEXT, offer_id TEXT, vendor_code TEXT, nm_id TEXT, size TEXT, brand TEXT,
  subject TEXT, source TEXT, is_current INTEGER DEFAULT 1, updated_at TEXT,
  PRIMARY KEY (gtin, mp, size_article)
);
CREATE INDEX IF NOT EXISTS ix_kb_sku_art ON kb_sku(mp, card_article);
CREATE INDEX IF NOT EXISTS ix_kb_sku_offer ON kb_sku(offer_id);
CREATE TABLE IF NOT EXISTS kb_gtin (
  gtin TEXT PRIMARY KEY, is_valid INTEGER, model TEXT, model_key TEXT, color TEXT, size TEXT,
  brand TEXT, mps TEXT, cabs TEXT, n_sku INTEGER, sizes_n INTEGER, sources TEXT,
  conflict INTEGER DEFAULT 0, note TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_kb_gtin_key ON kb_gtin(model_key);
CREATE TABLE IF NOT EXISTS kb_model (
  model_key TEXT PRIMARY KEY, model TEXT, brand TEXT, colors INTEGER, sizes INTEGER,
  gtin_n INTEGER, mps TEXT, cabs TEXT, mp_list TEXT, by_color TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS kb_flag (
  key TEXT PRIMARY KEY, kind TEXT, gtin TEXT, model_key TEXT, detail TEXT, updated_at TEXT
);

-- Остатки ФБО по складам (Ozon /v1/analytics/stocks): отсюда «куда везти» и тултип
-- «самый загруженный склад этой модели».
CREATE TABLE IF NOT EXISTS cab_wh_stock (
  mp TEXT NOT NULL, cab TEXT NOT NULL, sku TEXT NOT NULL, warehouse_id TEXT, warehouse_name TEXT,
  cluster TEXT, available REAL, in_transit REAL, grade TEXT, days_no_sales REAL, ads REAL,
  pulled_at TEXT, PRIMARY KEY (mp, cab, sku, warehouse_id)
);
CREATE INDEX IF NOT EXISTS ix_whsku ON cab_wh_stock(sku);

-- Ручные пометки по модели («РК», «новинка», дата выхода) — то, чего нет ни в одном API.
CREATE TABLE IF NOT EXISTS article_note (
  mp TEXT NOT NULL, model TEXT NOT NULL, note TEXT, launch_date TEXT, updated_at TEXT,
  PRIMARY KEY (mp, model)
);

-- Подневная база артикулов: один ряд = артикул × кабинет × ДЕНЬ (main/products за сутки).
-- Период считается локально: поток — SUM по дням, остаток/цена — снимок последнего дня.
-- Именно это чинит «меняю календарь, а цифры те же»: снимок за окно больше не источник.
CREATE TABLE IF NOT EXISTS ts_products_daily (
  day TEXT NOT NULL, article TEXT NOT NULL, account_id TEXT NOT NULL, mp TEXT,
  vendor_code TEXT, name TEXT, brand TEXT, category TEXT, group_name TEXT, sizes_count INTEGER,
  -- поток (складывается за дни)
  sales REAL, realisation REAL, to_transfer REAL, profit REAL, profit_fin REAL,
  orders_count REAL, sales_count REAL, returns_count REAL, total_sales REAL,
  cost_of_sales REAL, commission REAL, logistics REAL, storage REAL, advertising REAL,
  returns REAL, refunds REAL, tax REAL, acquiring REAL, other_expense REAL, self_buyout REAL,
  compensation REAL, tt_src TEXT,
  -- запас (берётся снимком последнего дня окна)
  stock_wh REAL, way_to REAL, way_from REAL, stock_balance REAL, fbs_stock REAL, own_wh REAL,
  price_before REAL, price_after REAL, order_price REAL, cost REAL,
  cap_cost REAL, cap_price REAL, fbs_cap_cost REAL,
  abc_profit TEXT, abc_realisation TEXT, is_linkable INTEGER,
  pulled_at TEXT,
  PRIMARY KEY (day, article, account_id)
);
CREATE INDEX IF NOT EXISTS ix_daily_day ON ts_products_daily(day);
CREATE INDEX IF NOT EXISTS ix_daily_art ON ts_products_daily(article);
CREATE INDEX IF NOT EXISTS ix_daily_mp ON ts_products_daily(mp, day);

-- Ватермарка по дням: что скачано, сколько строк, сколько запросов, чем закончилось.
CREATE TABLE IF NOT EXISTS ts_daily_state (
  day TEXT PRIMARY KEY, rows INTEGER, total INTEGER, calls INTEGER,
  pulled_at TEXT, ok INTEGER, note TEXT
);

CREATE INDEX IF NOT EXISTS ix_products_realisation ON ts_products(realisation DESC);
CREATE INDEX IF NOT EXISTS ix_products_profit      ON ts_products(profit DESC);
CREATE INDEX IF NOT EXISTS ix_facts_metric         ON ts_facts_daily(metric, day);
"""


def acc_ids(flt: dict) -> list:
    """Список выбранных кабинетов. Принимаем и '10314', и '10314,10719', и ['10314','10719'] —
    мультивыбор кабинета это требование пользователя, а не опция."""
    v = (flt or {}).get("account_id")
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Открыть БД; схему применить один раз на файл за процесс (правило №17)."""
    p = Path(path or DB_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    # WAL + FULL: переживает внезапное выключение питания. Повреждение файла
    # («database disk image is malformed») чаще всего случается при копировании
    # папки с работающим сервером или потере -wal — поэтому ещё и чекпойнт при выходе.
    try:
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA synchronous=FULL")
        except sqlite3.Error:
            pass
        key = str(p.resolve())
        if key not in _initialized and ":memory:" not in key:
            with _lock:
                if key not in _initialized:
                    conn.executescript(SCHEMA)
                    migrate(conn)
                    conn.commit()
                    _initialized.add(key)
        elif ":memory:" in key:                   # in-memory — каждая своя, кэш нельзя
            conn.executescript(SCHEMA)
            migrate(conn)
            conn.commit()
    except BaseException:
        # Обязано быть здесь: если база повреждена, бросаем НЕ с открытым соединением.
        # На Windows незакрытое соединение держит ручку на data/mvd.db-wal, и починка
        # не может отвести журнал в backup — WinError 32 «файл занят другим процессом».
        try:
            conn.close()
        except Exception:                          # noqa: BLE001
            pass
        raise
    return conn


def checkpoint(path: Path | str | None = None) -> bool:
    """Слить WAL в основной файл и обрезать журнал. Звать при остановке сервера:
    тогда data/mvd.db самодостаточен и его можно копировать/архивировать."""
    p = Path(path or DB_PATH)
    if not p.exists():
        return False
    try:
        c = sqlite3.connect(str(p), timeout=30)
        try:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c.close()
        return True
    except sqlite3.Error:
        return False


def migrate(conn):
    """Мягкие миграции для файлов, созданных до появления колонок (правило №17: DDL один раз
    на файл за процесс, ALTER — только если колонки реально нет)."""
    # подневная база: компенсация СПП и источник «к выводу» (TS отдаёт его только по WB)
    try:
        dcols = {r[1] for r in conn.execute("PRAGMA table_info(ts_products_daily)")}
        for col, typ in (("compensation", "REAL"), ("tt_src", "TEXT")):
            if dcols and col not in dcols:
                conn.execute(f"ALTER TABLE ts_products_daily ADD COLUMN {col} {typ}")
    except Exception:
        pass
    have = {r[1] for r in conn.execute("PRAGMA table_info(cab_funnel)")}
    if have and "name" not in have:
        conn.execute("ALTER TABLE cab_funnel ADD COLUMN name TEXT")


# ── типизация метрик (ловушки №1..№5 из 00_ФАКТУРА) ─────────────────
# Запасы: НЕ суммировать по дням. Для периода — значение на конец (или среднее).
STOCK_METRICS = {
    "stockBalance", "stockBalanceInWh", "stockBalanceInWayToClient",
    "stockBalanceInWayFromClient", "userWarehouseStockBalance", "stockBalanceOverall",
    "fbsStockBalance", "capitalizationByCost", "capitalizationByPrice",
    "averageCapitalizationByCost", "userWarehouseCapitalizationByCost",
    "fbsCapitalizationByCost",
}
# Относительные: НЕ суммировать и НЕ усреднять арифметически — только взвешенный пересчёт.
PERCENT_METRICS = {
    "profitability", "marginality", "marginalityWithoutExpense", "roi", "averageRedemption",
    "drr", "drrSum", "drrz", "drrBonus", "averagePriceAfterSPP", "averagePriceBeforeSPP",
    "averageProfitPerPiece", "averageLogisticsCost", "orderPrice", "cost",
    "salesTurnover", "ordersTurnover", "gmroi", "gmroiYear",
    "commissionShare", "costOfSalesShare", "taxShare", "finesShare", "expensesShare",
    "otherDeductionShare", "acceptanceSumShare", "compensationShare",
    "logisticsShare", "storageShare",
}
# Приходит строкой "-" вместо числа → None (ловушка №3)
NULL_LITERALS = {"-", "", "—", "null", "None"}
# Типы плавают: строка с числом среди float (ловушка №5)
NUMERIC_AS_TEXT = {"avgCapByCost", "averageCapitalizationByCost"}


def to_num(v):
    """Централизованное приведение: '-' → None, '123.4' → float, int остаётся int."""
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip().replace("\u00a0", "").replace(" ", "")
        if s in NULL_LITERALS:
            return None
        s = s.rstrip("%").replace(",", ".")
        try:
            f = float(s)
        except ValueError:
            return None
        return int(f) if f.is_integer() and "." not in s and "e" not in s.lower() else f
    return None
