# -*- coding: utf-8 -*-
"""Конфигурация кабинетов Ozon. Ключи взяты из КЛЮЧИ.txt."""
from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("NEXORA_DB_PATH") or (BASE_DIR / "ozon.db"))
RAW_DIR = BASE_DIR / "data" / "raw"
LOG_DIR = BASE_DIR / "data" / "logs"
SCHEMA_PATH = BASE_DIR / "db_schema.sql"


def _load_dotenv():
    """Ключи — только из .env (ПРАВИЛА_АГЕНТА, п.7). Файл не коммитим/не публикуем."""
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

SELLER_API_URL = "https://api-seller.ozon.ru"
PERF_API_URL = "https://api-performance.ozon.ru"

# Rate-limit (секунд между запросами), чтобы не ловить 429
RATE_LIMIT_DEFAULT = float(os.getenv("NEXORA_OZON_INTERVAL", "0.4"))   # обычные методы Seller API
# Аналитика: у кабинетов Premium / Premium Plus квота выше, поэтому базовый
# интервал прежний — 3 с (как в версии, где всё грузилось быстро).
# Если площадка всё-таки ответит 429, клиент сам замедлится и потом вернётся
# к быстрому режиму (адаптивный троттл в ozon_api._Throttle).
RATE_LIMIT_ANALYTICS = float(os.getenv("NEXORA_OZON_ANALYTICS_INTERVAL", "3.0"))
RATE_LIMIT_ACCRUAL = 1.0       # /v1/finance/accrual/by-day

CABINETS_SEED = [
    {
        "slug": "monill",
        "name": "Монил (Monill)",
        "client_id": "2321984",
        "api_key": os.getenv("OZON_MONILL_API_KEY", ""),
        "perf_client_id": "111587146-1795438007113@advertising.performance.ozon.ru",
        "perf_client_secret": os.getenv("OZON_MONILL_PERF_SECRET", ""),
    },
    {
        "slug": "detsky_boom",
        "name": "Детский бум",
        "client_id": "331444",
        "api_key": os.getenv("OZON_DETSKY_BOOM_API_KEY", ""),
        "perf_client_id": "111587196-1795438095372@advertising.performance.ozon.ru",
        "perf_client_secret": os.getenv("OZON_DETSKY_BOOM_PERF_SECRET", ""),
    },
    {
        "slug": "vioteks",
        "name": "Виотекс",
        "client_id": "2262664",
        "api_key": os.getenv("OZON_VIOTEKS_API_KEY", ""),
        "perf_client_id": "111587230-1795438168686@advertising.performance.ozon.ru",
        "perf_client_secret": os.getenv("OZON_VIOTEKS_PERF_SECRET", ""),
    },
]

CABINETS = [dict(c) for c in CABINETS_SEED]

# ---- v2.2.0: кабинеты как данные (управление из UI, ротация ключей) ----
import re as _re

def set_env(name: str, value: str):
    """Замена/добавление KEY=VALUE в .env атомично, остальные строки не трогаем.
    Значения ключей НИКОГДА не пишутся в логи/ответы API (ПРАВИЛА, п.7)."""
    f = BASE_DIR / ".env"
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    out, found = [], False
    for ln in lines:
        m = _re.match(r"\s*([A-Za-z0-9_]+)\s*=", ln)
        if m and m.group(1) == name:
            out.append(name + "=" + value)
            found = True
        else:
            out.append(ln)
    if not found:
        out.append(name + "=" + value)
    tmp = f.with_name(".env.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    tmp.replace(f)
    os.environ[name] = value


def env_key_names(slug):
    up = str(slug).strip().upper()
    return "OZON_%s_API_KEY" % up, "OZON_%s_PERF_SECRET" % up


def load_cabinets(conn):
    """Пересборка CABINETS НА МЕСТЕ из таблицы cabinets + .env.
    In-place ([:] =) — все, кто держит ссылку на config.CABINETS (etl, webapp),
    получают свежие данные без перезапуска. Пустая таблица = засев seed-кабинетами."""
    conn.execute("""CREATE TABLE IF NOT EXISTS cabinets(
        slug TEXT PRIMARY KEY, name TEXT NOT NULL,
        client_id INTEGER NOT NULL UNIQUE,
        perf_client_id TEXT DEFAULT '',
        is_active INTEGER DEFAULT 1, sort INTEGER DEFAULT 100)""")
    if not conn.execute("SELECT COUNT(*) FROM cabinets").fetchone()[0]:
        for i, c in enumerate(CABINETS_SEED):
            conn.execute(
                "INSERT OR IGNORE INTO cabinets(slug,name,client_id,perf_client_id,is_active,sort)"
                " VALUES(?,?,?,?,1,?)",
                (c["slug"], c["name"], int(c["client_id"]), c.get("perf_client_id", ""), 100 + i))
        conn.commit()
    out = []
    for slug, name, cid, perf_cid, active in conn.execute(
            "SELECT slug,name,client_id,perf_client_id,is_active FROM cabinets"
            " ORDER BY sort,name"):
        k_api, k_perf = env_key_names(slug)
        if int(active) != 1:
            continue
        out.append({"slug": slug, "name": name, "client_id": str(cid),
                    "api_key": os.getenv(k_api, ""),
                    "perf_client_id": perf_cid or "",
                    "perf_client_secret": os.getenv(k_perf, "")})
    CABINETS[:] = out
    return out


# ============================================================
# Справочник типов услуг Ozon (/v1/finance/accrual/types)
# Классификация для таблицы finance: logistics / storage / other
# ============================================================

# Хранение и размещение на складах
STORAGE_TYPE_IDS = {
    46,   # Placements — размещение товаров на складах Ozon
    60,   # ReturnStorageInTheWarehouse — долгосрочное размещение возврата FBS
    78,   # TemporaryPlacement — краткосрочное размещение возврата FBS
    79,   # TemporaryPlacementsAgent — временное размещение товара партнерами
    83,   # BrandDeposit — обеспечительные платежи (складские)
    102,  # B2CTemporaryPlacement — временное размещение отправления
}

# Логистика: сборка, упаковка, магистраль, последняя миля, возвраты
LOGISTICS_TYPE_IDS = {
    2, 6, 9, 12, 13, 15, 16, 17, 21, 28, 29, 30, 32, 38, 39, 40, 42, 43, 44, 45,
    53, 56, 58, 59, 64, 67, 71, 73, 77, 82, 84, 85, 86, 88, 97, 98, 99, 100, 101,
    103, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 120, 121, 131,
    132, 133, 134, 135, 136, 137, 138,
}

# Рекламные и promotion-услуги (списываются начислениями, УЖЕ входят в payout)
AD_TYPE_IDS = {
    3,    # BrandCommission — продвижение бренда (у Monill фактически «продвижение» % с продаж)
    4,    # BrandPromotion
    5,    # BrandShelf
    19,   # ExternalPromotion
    23,   # InternetSiteAdvertising
    33,   # Marketing
    36,   # OrdersBooking
    41,   # PayPerClick
    49,   # PremiumCashbackPromotion
    54,   # Promotion
    55,   # PushCampaign
    61,   # ReviewsPin
    74,   # StarsMembership
    75,   # Stencil
    87,   # SocialMediaAdvertising
    130,  # DisplayAdvertisingPlacement
}

# Всё остальное (штрафы, эквайринг, подписки...) -> other_fees

COMMISSION_TYPE_IDS = {69}  # SaleCommission — на случай, если придёт в услугах


def get_cabinet(slug_or_id: str):
    """Кабинет по slug или Client-Id."""
    key = str(slug_or_id).strip().lower()
    for cab in CABINETS:
        if key in (cab["slug"], cab["client_id"]):
            return cab
    raise KeyError(f"Кабинет не найден: {slug_or_id}")
