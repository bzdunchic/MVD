# -*- coding: utf-8 -*-
"""Иерархия брендов и кабинетов площадок.

Бренд — сквозная бизнес-сущность (Monill / Boom Club / Viotex).
Кабинет площадки — технический контейнер (Ozon client_id, WB sid, ЯМ campaignId).
Один бренд может иметь несколько кабинетов на разных площадках.
Ozon-кабинет «Детский бум» в этой модели относится к бренду Boom Club
(юридическое/историческое имя кабинета не обязано совпадать с брендом).

Модель не меняет факты и таблицы Ozon; это только реестр соответствий.
"""
from __future__ import annotations
import datetime as dt

BRANDS = [
    ("monill", "Monill"),
    ("boom_club", "Boom Club"),
    ("viotex", "Viotex"),
]

# (marketplace, account_slug, brand_slug, is_primary)
DEFAULT_MAP = [
    ("ozon", "monill", "monill", 1),
    ("ozon", "detsky_boom", "boom_club", 1),
    ("ozon", "vioteks", "viotex", 1),
    ("wb", "wb_1", "monill", 1),
    ("wb", "wb_2", "boom_club", 1),
    ("wb", "wb_3", "viotex", 1),
    ("ym", "ym_1", "monill", 1),
]


def ensure_schema(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS brands(
        slug TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS account_brands(
        marketplace  TEXT NOT NULL,
        account_slug TEXT NOT NULL,
        brand_slug   TEXT NOT NULL,
        is_primary   INTEGER DEFAULT 1,
        updated_at   TEXT,
        PRIMARY KEY(marketplace, account_slug, brand_slug)
    );
    """)


def seed(conn):
    ensure_schema(conn)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    for slug, name in BRANDS:
        conn.execute("INSERT OR IGNORE INTO brands(slug,name,created_at) VALUES (?,?,?)", (slug, name, now))
    for mk, acc, brand, primary in DEFAULT_MAP:
        conn.execute("""INSERT OR IGNORE INTO account_brands(marketplace,account_slug,brand_slug,is_primary,updated_at)
            VALUES (?,?,?,?,?)""", (mk, acc, brand, primary, now))
    conn.commit()


def accounts_for_brand(conn, brand):
    """brand (slug бренда ИЛИ slug кабинета Ozon) -> {marketplace: [account_slug]}.

    Используется фильтром «Магазин», чтобы НЕ показывать чужие бренды.
    Без fallback «все»: если бренд не найден — пустой список.
    """
    ensure_schema(conn)
    b = (brand or "").strip()
    if not b:
        return {}
    # если передали slug кабинета Ozon — найдём его бренд
    row = conn.execute("SELECT brand_slug FROM account_brands WHERE account_slug=?", (b,)).fetchone()
    if row:
        b = row[0]
    out = {}
    for mk, acc in conn.execute(
            "SELECT marketplace, account_slug FROM account_brands WHERE brand_slug=? ORDER BY marketplace", (b,)):
        out.setdefault(mk, []).append(acc)
    return out


def tree(conn):
    ensure_schema(conn)
    brands = {r[0]: {"slug": r[0], "name": r[1], "accounts": []}
              for r in conn.execute("SELECT slug,name FROM brands ORDER BY name")}
    for mk, acc, brand, primary in conn.execute(
            "SELECT marketplace,account_slug,brand_slug,is_primary FROM account_brands ORDER BY marketplace,account_slug"):
        if brand in brands:
            brands[brand]["accounts"].append({"marketplace": mk, "slug": acc, "is_primary": int(primary or 0)})
    return {"brands": list(brands.values())}
