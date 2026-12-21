# -*- coding: utf-8 -*-
"""NEXORA v3.2 — ЕДИНЫЙ КАТАЛОГ: артикул → кабинет → бренд → модель.

ЗАЧЕМ ЭТО НУЖНО
---------------
Отчёт 1С «Продажи» даёт разбивку по контрагентам: «РВБ ООО» — это ВСЕ кабинеты
Wildberries одной строкой (РВБ = объединённая компания RWB). 1С не знает, что
внутри РВБ есть Monill, Детский бум и Виотекс. Поэтому «сопоставить артикул WB
с кабинетом» по данным 1С невозможно в принципе — нужен второй источник.

ДОСТОВЕРНЫЙ ИСТОЧНИК — САМА ПЛОЩАДКА
------------------------------------
WB content-api /content/v2/get/cards/list отдаёт по каждому кабинету:
    nmID (артикул WB) · vendorCode (артикул продавца) · brand · sizes[].skus (ШК)
Токен у нас свой на каждый кабинет, значит принадлежность карточки кабинету —
это ФАКТ, а не догадка. Никаких эвристик «по названию бренда» не требуется.

Отсюда строится сквозной ключ:
    ШК / nmID / vendorCode  →  кабинет  →  бренд (structure.account_brands)
                                       →  модель/цвет/размер (parsers)

ЧТО ЭТО ДАЁТ
------------
1. Строки 1С по «РВБ ООО» раскладываются по кабинетам WB через ШК/артикул.
2. Себестоимость и опт из 1С привязываются к модели, а модель — к бренду.
3. В отчётах видно, какие позиции 1С НЕ удалось сопоставить (папка «Не найдено»),
   вместо тихого размазывания суммы по всем кабинетам.

Правило проекта №1: ничего не калибруем. Несопоставленное показываем явно.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.request

import parsers

CONTENT = "https://content-api.wildberries.ru"

SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_cards(
    marketplace TEXT, cabinet_id INTEGER, nm_id INTEGER, vendor_code TEXT,
    brand TEXT, title TEXT, model TEXT, color TEXT, subject TEXT,
    updated_at TEXT, loaded_at TEXT,
    PRIMARY KEY(marketplace, cabinet_id, nm_id));
CREATE INDEX IF NOT EXISTS idx_cat_vendor ON catalog_cards(marketplace, vendor_code);
CREATE INDEX IF NOT EXISTS idx_cat_model  ON catalog_cards(model);

CREATE TABLE IF NOT EXISTS catalog_barcodes(
    barcode TEXT, marketplace TEXT, cabinet_id INTEGER, nm_id INTEGER,
    vendor_code TEXT, size TEXT, model TEXT, color TEXT, loaded_at TEXT,
    PRIMARY KEY(barcode, marketplace, cabinet_id));
CREATE INDEX IF NOT EXISTS idx_catbc_nm ON catalog_barcodes(nm_id);

-- Ручные соответствия «модель 1С → модель площадки». Один раз указал — работает
-- всегда. Это НЕ автодогадка: связь задаёт человек и она хранится явно.
CREATE TABLE IF NOT EXISTS catalog_aliases(
    name_1c TEXT PRIMARY KEY, marketplace TEXT, cabinet_id INTEGER,
    model_mp TEXT, note TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS catalog_state(
    marketplace TEXT, cabinet_id INTEGER, cards INTEGER, barcodes INTEGER,
    last_run TEXT, status TEXT, message TEXT,
    PRIMARY KEY(marketplace, cabinet_id));
"""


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


def _norm_code(s) -> str:
    """Ключ сопоставления артикулов: регистр, пробелы и ё не должны мешать."""
    return parsers.canon_norm(s).replace(" ", "")


def split_size(vendor_code: str, tech_size: str) -> str:
    """Размер берём из techSize карточки; если пусто — из хвоста артикула."""
    t = str(tech_size or "").strip()
    if t and t != "0":
        return t
    parts = [p.strip() for p in str(vendor_code or "").split("/")]
    return parts[-1] if len(parts) >= 3 else ""


# ------------------------------------------------------------------ WB API
class WBCatalogClient:
    """Карточки кабинета. Лимит content-api — 100 запросов/мин, берём с запасом."""

    def __init__(self, token: str, timeout: int = 60, retries: int = 4):
        self.token = token
        self.timeout = timeout
        self.retries = retries
        self._last = 0.0

    def _post(self, path: str, body: dict):
        last = None
        for attempt in range(self.retries):
            wait = 0.7 - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            req = urllib.request.Request(
                CONTENT + path, data=json.dumps(body).encode("utf-8"),
                headers={"Authorization": self.token, "Content-Type": "application/json"},
                method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                txt = e.read().decode("utf-8", "replace")[:300]
                if e.code in (429, 500, 502, 503) and attempt < self.retries - 1:
                    hdr = e.headers.get("X-Ratelimit-Retry") or e.headers.get("Retry-After")
                    try:
                        delay = float(hdr) if hdr else 3.0 * (attempt + 1)
                    except ValueError:
                        delay = 3.0 * (attempt + 1)
                    time.sleep(max(1.0, delay))
                    last = RuntimeError(f"WB content HTTP {e.code}: {txt}")
                    continue
                raise RuntimeError(f"WB content HTTP {e.code}: {txt}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < self.retries - 1:
                    time.sleep(2.0 * (attempt + 1))
                    last = e
                    continue
                raise
        raise last or RuntimeError("WB content: ошибка запроса")

    def cards(self, page_limit: int = 100, max_pages: int = 200):
        """Постранично все карточки кабинета (курсор updatedAt + nmID)."""
        cursor = {"limit": page_limit}
        for _ in range(max_pages):
            d = self._post("/content/v2/get/cards/list",
                           {"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}})
            cards = d.get("cards") or []
            if not cards:
                return
            yield cards
            cur = d.get("cursor") or {}
            total = int(cur.get("total") or 0)
            if total < page_limit:
                return
            cursor = {"limit": page_limit, "updatedAt": cur.get("updatedAt"),
                      "nmID": cur.get("nmID")}


def ingest_wb_cards(conn, cabinet_id: int, client: WBCatalogClient,
                    marketplace: str = "wb") -> dict:
    ensure_schema(conn)
    now = dt.datetime.now().isoformat(timespec="seconds")
    n_cards, n_bc = 0, 0
    card_rows, bc_rows = [], []
    for page in client.cards():
        for c in page:
            nm = int(c.get("nmID") or 0)
            vc = str(c.get("vendorCode") or "")
            model, color = parsers.split_model_color(vc)
            card_rows.append((marketplace, cabinet_id, nm, vc,
                              str(c.get("brand") or ""), str(c.get("title") or ""),
                              parsers.display_model(model), color,
                              str(c.get("subjectName") or ""),
                              str(c.get("updatedAt") or "")[:19], now))
            n_cards += 1
            for s in (c.get("sizes") or []):
                size = split_size(vc, s.get("techSize") or s.get("wbSize"))
                for bc in (s.get("skus") or []):
                    bc_rows.append((str(bc), marketplace, cabinet_id, nm, vc, size,
                                    parsers.display_model(model), color, now))
                    n_bc += 1
        conn.executemany(
            "INSERT OR REPLACE INTO catalog_cards(marketplace,cabinet_id,nm_id,vendor_code,"
            "brand,title,model,color,subject,updated_at,loaded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            card_rows)
        conn.executemany(
            "INSERT OR REPLACE INTO catalog_barcodes(barcode,marketplace,cabinet_id,nm_id,"
            "vendor_code,size,model,color,loaded_at) VALUES(?,?,?,?,?,?,?,?,?)", bc_rows)
        conn.commit()
        card_rows, bc_rows = [], []
    conn.execute(
        "INSERT OR REPLACE INTO catalog_state(marketplace,cabinet_id,cards,barcodes,last_run,"
        "status,message) VALUES(?,?,?,?,?,?,?)",
        (marketplace, cabinet_id, n_cards, n_bc, now, "OK", ""))
    conn.commit()
    return {"cards": n_cards, "barcodes": n_bc}


def ingest_from_products(conn) -> dict:
    """Ozon и ЯМ: каталог уже лежит в таблице products (offer_id, model, ШК).

    Отдельный поход в API не нужен — синхронизация площадок его уже наполнила.
    Это делает сквозной каталог полным без лишних запросов и лимитов.
    """
    ensure_schema(conn)
    now = dt.datetime.now().isoformat(timespec="seconds")
    mk_of = {}
    try:
        for r in conn.execute("SELECT client_id, marketplace FROM mp_accounts"):
            mk_of[int(r[0])] = r[1]
    except Exception:
        pass
    try:
        import config
        for c in config.CABINETS:
            mk_of[int(c["client_id"])] = "ozon"
    except Exception:
        pass
    cards, bcs, per = {}, {}, {}
    try:
        rows = conn.execute("SELECT cabinet_id, sku, offer_id, model, color, size, barcode, "
                            "name, updated_at FROM products").fetchall()
    except Exception:
        return {"cards": 0, "barcodes": 0, "note": "таблица products пуста"}
    for r in rows:
        cid = int(r[0])
        mk = mk_of.get(cid, "ozon")
        offer = str(r[2] or "")
        model = str(r[3] or "") or parsers.split_model_color(offer)[0]
        color = str(r[4] or "")
        size = str(r[5] or "")
        bc = str(r[6] or "")
        key = (mk, cid, int(r[1] or 0))
        cards[key] = (mk, cid, int(r[1] or 0), offer, "", str(r[7] or ""),
                      parsers.display_model(model), color, "",
                      str(r[8] or "")[:19], now)
        if bc:
            bcs[(bc, mk, cid)] = (bc, mk, cid, int(r[1] or 0), offer, size,
                                  parsers.display_model(model), color, now)
        per[(mk, cid)] = per.get((mk, cid), [0, 0])
        per[(mk, cid)][0] += 1
        per[(mk, cid)][1] += 1 if bc else 0
    conn.executemany(
        "INSERT OR REPLACE INTO catalog_cards(marketplace,cabinet_id,nm_id,vendor_code,"
        "brand,title,model,color,subject,updated_at,loaded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        list(cards.values()))
    conn.executemany(
        "INSERT OR REPLACE INTO catalog_barcodes(barcode,marketplace,cabinet_id,nm_id,"
        "vendor_code,size,model,color,loaded_at) VALUES(?,?,?,?,?,?,?,?,?)", list(bcs.values()))
    for (mk, cid), (nc, nb) in per.items():
        conn.execute(
            "INSERT OR REPLACE INTO catalog_state(marketplace,cabinet_id,cards,barcodes,"
            "last_run,status,message) VALUES(?,?,?,?,?,?,?)",
            (mk, cid, nc, nb, now, "OK", "из каталога площадки (products)"))
    conn.commit()
    return {"cards": len(cards), "barcodes": len(bcs),
            "accounts": [{"marketplace": k[0], "cabinet_id": k[1], "cards": v[0]}
                         for k, v in per.items()]}


# ------------------------------------------------------- сопоставление с 1С
def build_index(conn) -> dict:
    """Индексы для быстрого разбора строк 1С: ШК, артикул, nmID, модель."""
    ensure_schema(conn)
    by_bc, by_vendor, by_nm, by_model = {}, {}, {}, {}
    q = ("SELECT barcode,marketplace,cabinet_id,nm_id,vendor_code,size,model,color "
         "FROM catalog_barcodes")
    for bc, mk, cid, nm, vc, size, model, color in conn.execute(q):
        rec = {"marketplace": mk, "cabinet_id": cid, "nm_id": nm, "vendor_code": vc,
               "size": size, "model": model, "color": color}
        by_bc[str(bc).strip()] = rec
        by_model.setdefault(parsers.canon_norm(model), set()).add((mk, cid))
    for mk, cid, nm, vc, model, color in conn.execute(
            "SELECT marketplace,cabinet_id,nm_id,vendor_code,model,color FROM catalog_cards"):
        rec = {"marketplace": mk, "cabinet_id": cid, "nm_id": nm, "vendor_code": vc,
               "model": model, "color": color, "size": ""}
        by_vendor.setdefault(_norm_code(vc), rec)
        by_nm[str(nm)] = rec
        by_model.setdefault(parsers.canon_norm(model), set()).add((mk, cid))
    aliases = {}
    for n1, mk, cid, mmp in conn.execute(
            "SELECT name_1c,marketplace,cabinet_id,model_mp FROM catalog_aliases"):
        aliases[parsers.canon_norm(n1)] = {"marketplace": mk, "cabinet_id": cid,
                                           "model": mmp or n1, "vendor_code": "",
                                           "nm_id": None, "size": "", "color": ""}
    return {"barcode": by_bc, "vendor": by_vendor, "nm": by_nm, "model": by_model,
            "alias": aliases}


def brand_of(conn, marketplace: str, cabinet_id: int):
    """Кабинет → бренд по реестру structure.account_brands."""
    try:
        row = conn.execute(
            "SELECT a.brand_slug, b.name FROM mp_accounts m "
            "JOIN account_brands a ON a.account_slug=m.slug AND a.marketplace=m.marketplace "
            "JOIN brands b ON b.slug=a.brand_slug "
            "WHERE m.client_id=? AND m.marketplace=? LIMIT 1",
            (cabinet_id, marketplace)).fetchone()
    except Exception:
        # Реестр кабинетов ещё не создан (свежая БД) — бренд просто неизвестен.
        return None
    return {"slug": row[0], "name": row[1]} if row else None


def resolve(index: dict, *, barcode=None, vendor_code=None, nm_id=None, model=None):
    """Одна позиция → кабинет. Возвращает (запись|None, способ|'none').

    Порядок достоверности: ШК → артикул продавца → nmID → модель.
    Модель — последний шанс и только если она ровно в одном кабинете.
    """
    if model:
        r = index.get("alias", {}).get(parsers.canon_norm(model))
        if r:
            return r, "alias"
    if barcode:
        r = index["barcode"].get(str(barcode).strip())
        if r:
            return r, "barcode"
    if nm_id:
        r = index["nm"].get(str(nm_id))
        if r:
            return r, "nm_id"
    if vendor_code:
        r = index["vendor"].get(_norm_code(vendor_code))
        if r:
            return r, "vendor_code"
    if model:
        owners = index["model"].get(parsers.canon_norm(model))
        if owners and len(owners) == 1:
            mk, cid = next(iter(owners))
            return {"marketplace": mk, "cabinet_id": cid, "model": model,
                    "vendor_code": "", "nm_id": None, "size": "", "color": ""}, "model_unique"
    return None, "none"


def set_alias(conn, name_1c: str, marketplace: str, cabinet_id: int,
              model_mp: str = "", note: str = "") -> dict:
    """Человек связал позицию 1С с кабинетом — запоминаем навсегда."""
    ensure_schema(conn)
    conn.execute("INSERT OR REPLACE INTO catalog_aliases(name_1c,marketplace,cabinet_id,"
                 "model_mp,note,updated_at) VALUES(?,?,?,?,?,?)",
                 (str(name_1c).strip(), marketplace, int(cabinet_id), model_mp,
                  note, dt.datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    return {"ok": True}


def coverage(conn) -> dict:
    """Что реально загружено в каталог — для честной плашки в интерфейсе."""
    ensure_schema(conn)
    rows = []
    for mk, cid, cards, bc, run, status, msg in conn.execute(
            "SELECT marketplace,cabinet_id,cards,barcodes,last_run,status,message "
            "FROM catalog_state ORDER BY marketplace,cabinet_id"):
        rows.append({"marketplace": mk, "cabinet_id": cid, "cards": cards, "barcodes": bc,
                     "last_run": run, "status": status, "message": msg,
                     "brand": brand_of(conn, mk, cid)})
    return {"accounts": rows,
            "total_cards": sum(r["cards"] for r in rows),
            "total_barcodes": sum(r["barcodes"] for r in rows)}
