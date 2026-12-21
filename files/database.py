# -*- coding: utf-8 -*-
"""Работа с SQLite: инициализация схемы, UPSERT, журнал синхронизаций."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import config


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_SCHEMA_READY = set()


def get_conn(db_path: Path = None) -> sqlite3.Connection:
    db_path = Path(db_path or config.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=60000")   # ждать блокировку (ETL || дашборд)
    # миграции схемы применяются сами, один раз на процесс:
    # старые БД (до этапа 4) получают funnel.session_view_pdp и пр. без ручных шагов
    key = str(db_path)
    if key not in _SCHEMA_READY:
        init_db(conn)
        _SCHEMA_READY.add(key)
    return conn


def normalize_mp_labels(conn):
    """Приводит метки моделей/цветов WB/ЯМ (client_id>=900000) к канону Ozon.

    Только метки (model/color), не факты. Ozon не трогаем. Убирает дубли
    «ДЖЕЙМС/Джейймс/ДЖЕЙЙМС» и разнобой регистра, чтобы модель была одна.
    """
    import parsers as _pp
    from collections import Counter
    mcount, ccount = {}, {}
    for r in conn.execute("SELECT cabinet_id, model, color FROM products"):
        src = "ozon" if int(r["cabinet_id"]) < 900000 else "mp"
        mk = _pp.canon_norm(r["model"])
        if not mk:
            continue
        mcount.setdefault(mk, {"ozon": Counter(), "mp": Counter()})[src][r["model"]] += 1
        ck = (mk, _pp.canon_norm(r["color"]))
        ccount.setdefault(ck, {"ozon": Counter(), "mp": Counter()})[src][r["color"] or ""] += 1

    def pick(b):
        for s in ("ozon", "mp"):
            if b[s]:
                return b[s].most_common(1)[0][0]
        return None
    mmap = {k: pick(v) for k, v in mcount.items()}
    cmap = {k: pick(v) for k, v in ccount.items()}
    for r in conn.execute("SELECT cabinet_id, sku, model, color, offer_id FROM products WHERE cabinet_id>=900000"):
        # v2.7.6: заново разбираем артикул, чтобы «ИВЕТ-светло» стало модель=Ивет, цвет=светло,
        # а не отдельная модель. Канон имён — из Ozon.
        pm, pc = _pp.split_model_color(r["offer_id"] or r["model"])
        base_m = pm or r["model"]
        base_c = pc or r["color"]
        nm = mmap.get(_pp.canon_norm(base_m)) or _pp.display_model(base_m)
        nc = cmap.get((_pp.canon_norm(base_m), _pp.canon_norm(base_c)))
        if nc is None:
            nc = (base_c or "").strip()
        if nm != r["model"] or nc != (r["color"] or ""):
            conn.execute("UPDATE products SET model=?, color=? WHERE cabinet_id=? AND sku=?",
                         (nm, nc, r["cabinet_id"], r["sku"]))
    conn.commit()


def init_db(conn: sqlite3.Connection):
    """Применяет db_schema.sql (идемпотентно, IF NOT EXISTS) + лёгкие миграции."""
    conn.executescript(config.SCHEMA_PATH.read_text(encoding="utf-8"))
    # v2.2.0: кабинеты из таблицы (seed при первом запуске, in-place в config.CABINETS)
    config.load_cabinets(conn)
    # Миграция Этапа 2: finance.ads_cost (для уже созданных БД)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(finance)")}
    if "ads_cost" not in cols:
        conn.execute("ALTER TABLE finance ADD COLUMN ads_cost REAL DEFAULT 0")
    # Миграция v2: funnel.session_view_pdp
    fcols = {r[1] for r in conn.execute("PRAGMA table_info(funnel)")}
    if "session_view_pdp" not in fcols:
        conn.execute("ALTER TABLE funnel ADD COLUMN session_view_pdp INTEGER DEFAULT 0")
    # Миграция Этапа 3: флаги архивации в products
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
    for col in ("is_archived_ozon", "is_archived_local"):
        if col not in pcols:
            conn.execute(f"ALTER TABLE products ADD COLUMN {col} INTEGER DEFAULT 0")
    # Миграция v2.1.5: цены — ограничение акций, себестоимость Ozon, конкурент, НДС
    prcols = {r[1] for r in conn.execute("PRAGMA table_info(prices)")}
    for col, ddl in (("net_price", "REAL DEFAULT 0"), ("comp_min", "REAL DEFAULT 0"),
                     ("vat", "REAL DEFAULT 0")):
        if col not in prcols:
            conn.execute(f"ALTER TABLE prices ADD COLUMN {col} {ddl}")
    # Миграция v2.1.6: правила цен — tag_val (метка) + одноразовая активация пресетов
    rcols = {r[1] for r in conn.execute("PRAGMA table_info(price_rules)")}
    if "tag_val" not in rcols:
        conn.execute("ALTER TABLE price_rules ADD COLUMN tag_val TEXT")
    # Миграция v2.3.0: индекс цен в prices (значения индекса + цены конкурентов)
    prcols2 = {r[1] for r in conn.execute("PRAGMA table_info(prices)")}
    for col in ("idx_ozon", "idx_ext", "idx_self", "comp_ozon", "comp_self"):
        if col not in prcols2:
            conn.execute(f"ALTER TABLE prices ADD COLUMN {col} REAL DEFAULT 0")
    # Миграция v2.3.0: засев ИУ-настроек по кабинетам (планы из оферты Ozon 18.11.2026)
    if not conn.execute("SELECT 1 FROM iu_settings LIMIT 1").fetchone():
        import json as _json
        _plans = {
            "monill":      [89330599, 43786158, 62114219, 85226351, 124145374],
            "vioteks":     [33160155, 18032626, 33426589, 25711047, 32450613],
            "detsky_boom": [52200268, 24686539, 24368795, 40415135, 56707292],
        }
        _drr = {"monill": 0.20, "vioteks": 0.20, "detsky_boom": 0.20}  # v2.7.4: цель ДРР 20% после СПП
        _spp = {"monill": 0.46, "vioteks": 0.46, "detsky_boom": 0.45}
        for c in config.CABINETS:
            slug = c["slug"]
            conn.execute(
                "INSERT OR IGNORE INTO iu_settings (cabinet_id, mode, pp, km, iu_pp, "
                "drr_commit, drr_base, spp_ref, logistics, plans, index_kind, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(c["client_id"]), "offer", 0.52, 0.03, 0.27,
                 _drr.get(slug, 0.20), "B", _spp.get(slug), "paid",
                 _json.dumps(_plans.get(slug, [])), "external",
                 datetime.now().isoformat(timespec="seconds")))
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, val TEXT)")
    # v2.7.4: пользователь зафиксировал цель ДРР = 20% от реализации ПОСЛЕ СПП.
    # Одноразовая миграция старых настроек ИУ; дальше пользователь может менять вручную.
    if not conn.execute("SELECT 1 FROM meta WHERE key='drr_target_v274'").fetchone():
        conn.execute("UPDATE iu_settings SET drr_commit=0.20, drr_base='B'")
        conn.execute("INSERT OR REPLACE INTO meta(key,val) VALUES ('drr_target_v274','1')")
    # v2.7.5/2.7.6: единая парадигма имён моделей/цветов (см. normalize_mp_labels).
    # v2.7.6 добавляет повторный разбор артикула (Ивет-светло), поэтому ключ миграции новый.
    if not conn.execute("SELECT 1 FROM meta WHERE key='canon_labels_v276'").fetchone():
        try:
            normalize_mp_labels(conn)
            conn.execute("INSERT OR REPLACE INTO meta(key,val) VALUES ('canon_labels_v276','1')")
        except Exception:
            pass  # миграция меток не должна ронять запуск
    if not conn.execute("SELECT 1 FROM meta WHERE key='presets_on_v216'").fetchone():
        conn.execute("UPDATE price_rules SET active=1 WHERE id IN (1,2,3) AND active=0")
        conn.execute("INSERT OR REPLACE INTO meta(key, val) VALUES ('presets_on_v216','1')")
    # Миграция v3: себестоимость моделей + планировщик (создаются схемой выше,
    # но для старых БД продублируем CREATE IF NOT EXISTS через executescript)
    conn.executescript(config.SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute("INSERT OR IGNORE INTO cost_settings (id, commercial_coef) "
                 "VALUES (1, 1.78)")
    conn.execute("INSERT OR IGNORE INTO sync_settings (id, auto, every) "
                 "VALUES (1, 0, 'day')")
    conn.commit()


# ------------------------------------------------------------
# UPSERT: обновляются ТОЛЬКО переданные в rows колонки,
# поэтому разные источники (analytics и finance) не затирают друг друга.
# ------------------------------------------------------------
def upsert_rows(conn: sqlite3.Connection, table: str, pk: list, rows: list,
                update_cols: list = None) -> int:
    """rows: list[dict]. Возвращает число обработанных строк."""
    if not rows:
        return 0
    cols = list(rows[0].keys())
    update_cols = update_cols or [c for c in cols if c not in pk]
    if not update_cols:
        update_cols = [c for c in cols if c not in pk] or cols

    placeholders = ", ".join("?" for _ in cols)
    set_clause = ", ".join(f"{c}=excluded.{c}" for c in update_cols)
    sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
           f"ON CONFLICT({', '.join(pk)}) DO UPDATE SET {set_clause}")
    data = [tuple(r.get(c) for c in cols) for r in rows]
    conn.executemany(sql, data)
    conn.commit()
    return len(data)


# ------------------------------------------------------------
# Журнал синхронизаций (контроль: что уже выгружено)
# ------------------------------------------------------------
def log_sync(conn, cabinet_id: int, source: str, date_from: str, date_to: str,
             rows_synced: int, status: str, message: str = "", raw_files=None):
    conn.execute(
        "INSERT INTO sync_logs (cabinet_id, source, date_from, date_to, rows_synced,"
        " status, message, raw_files, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (cabinet_id, source, date_from, date_to, rows_synced, status,
         (message or "")[:500], ";".join(raw_files or [])[:2000], utc_now()))
    conn.commit()


def already_synced(conn, cabinet_id: int, source: str, date_from: str, date_to: str) -> bool:
    """True, если диапазон уже успешно выгружен НЕПУСТЫМ (rows>0).
    Дни с 0 строк считаются недозагруженными и повторяются при следующем синке."""
    row = conn.execute(
        "SELECT 1 FROM sync_logs WHERE cabinet_id=? AND source=? AND date_from=?"
        " AND date_to=? AND status='OK' AND rows_synced>0 LIMIT 1",
        (cabinet_id, source, date_from, date_to)).fetchone()
    return row is not None


def table_counts(conn) -> dict:
    out = {}
    for t in ("products", "sales", "funnel", "finance", "ads", "sync_logs"):
        out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    return out
