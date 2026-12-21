# -*- coding: utf-8 -*-
"""Хаб данных MVD: что выкачано, чего не хватает, докачка и правка значений.

Зачем модуль. Пользовательская задача: «вижу, что уже загружено, могу править и
перезаписывать, всё сохраняется, данные лежат по дням — строю графики за любой период».
Раньше это было размазано по daily/sizes/cards/fbo и не было видно целиком.

Что здесь:
  · реестр ВСЕХ ручек TrueStats (app/ts_api.json, 248 операций из живой спецификации
    https://api.truestats.ru/api/public/doc.json) — какой раздел что отдаёт, что уже
    подключено, что осталось;
  · SOURCES — наши хранилища: таблица, есть ли разбивка по дням, какой ручкой качается;
  · coverage() — матрица «источник × день»: есть / дыра / частично, сколько строк;
  · readiness() — готовность данных на стороне TrueStats (/v1/data-readiness);
  · pull() — докачка любого источника за период (фоновая задача, с журналом);
  · правки: hub_override + hub_audit, применяются к витринам поверх исходных значений,
    исходник не портится и всегда можно вернуть «как в источнике».

Запись в сам TrueStats (себестоимость, планы, комментарии) сознательно НЕ включена:
клиент MVD работает только на чтение (tools/ts_client.READ_ALLOWLIST). Правки живут
локально и помечены в витринах — это честно и ничего не ломает в кабинете.
"""
from __future__ import annotations

import json
import sys
import zlib
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import mvdlog as LOG                                                   # noqa: E402

REG_PATH = Path(__file__).resolve().parent / "ts_api.json"

# ── наши хранилища ────────────────────────────────────────────────────────────
# day_col — колонка дня (тогда источник подневный); window — окно «с…по» (снимок периода)
SOURCES = [
    {"key": "products_day", "title": "Товары по дням · оцифровка", "mp": "TS",
     "op": "/reporting/main/products", "table": "ts_products_daily", "day_col": "day",
     "note": "основа всех витрин: продажи, к выводу, прибыль, заказы, остатки — по каждому дню"},
    {"key": "agg_day", "title": "Свод по дням · все метрики", "mp": "TS",
     "op": "/reporting/aggregated-view/day", "table": "hub_day", "day_col": "day",
     "note": "независимая сверка итогов дня: то, что показывает сама оцифровка"},
    {"key": "sizes", "title": "Размерные строки", "mp": "TS",
     "op": "/reporting/main/products/sizes", "table": "ts_sizes", "window": ("frm", "to_d"),
     "note": "модель → цвет → размер, баркоды; окно, а не день"},
    {"key": "adv_day", "title": "Реклама по дням", "mp": "TS",
     "op": "/adv/campaigns/summary", "table": "hub_day", "day_col": "day",
     "note": "расход, показы, клики, заказы ДРР по кампаниям и дням"},
    {"key": "stock_hist", "title": "История остатков", "mp": "TS",
     "op": "/stock-history", "table": "hub_day", "day_col": "day",
     "note": "остатки по дням в разрезе складов — для графиков запаса"},
    {"key": "fin_ops", "title": "Финансовые операции", "mp": "TS",
     "op": "/v1/operation/list", "table": "hub_ops", "day_col": "day",
     "note": "начисления, удержания, выплаты — то, чего нет в оцифровке"},
    {"key": "costs", "title": "Себестоимость и фулфилмент", "mp": "TS",
     "op": "/income/list", "table": "hub_cost", "snapshot": True,
     "note": "себестоимость артикула; правится в TrueStats, у нас — снимок по артикулам"},
    {"key": "warehouses", "title": "Склады и остатки TS", "mp": "TS",
     "op": "/warehouse/stock-balance/v2", "table": "ts_warehouses", "snapshot": True,
     "note": "шапка складов и остатки по размерам"},
    {"key": "cab_funnel", "title": "Кабинеты: воронка по дням", "mp": "Ozon/WB/YM",
     "op": "", "table": "cab_funnel", "day_col": "day",
     "note": "аналитика кабинетов: показы, клики, конверсии — по дням"},
    {"key": "cab_products", "title": "Кабинеты: карточки и баркоды", "mp": "Ozon/WB",
     "op": "", "table": "cab_products", "snapshot": True,
     "note": "снимок карточек: offer_id, GTIN, остатки ФБО/ФБС — база знаний по штрихкодам"},
    {"key": "cab_wh_stock", "title": "Кабинеты: остатки складов", "mp": "Ozon/WB",
     "op": "", "table": "cab_wh_stock", "snapshot": True,
     "note": "снимок остатков по складам кабинета — для отгрузки ФБО"},
    {"key": "ozon_perf", "title": "Ozon Performance: реклама по дням", "mp": "Ozon",
     "op": "", "table": "hub_day", "day_col": "day",
     "note": "OAuth client_id + secret кабинета: расход и заказы по кампаниям, чего нет в TS"},
]
BY_KEY = {s["key"]: s for s in SOURCES}

SCHEMA = """
CREATE TABLE IF NOT EXISTS hub_raw(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL, op TEXT NOT NULL, frm TEXT, to_d TEXT,
  payload BLOB, bytes INTEGER DEFAULT 0, calls INTEGER DEFAULT 0,
  ok INTEGER DEFAULT 1, note TEXT, pulled_at TEXT);
CREATE INDEX IF NOT EXISTS ix_hub_raw_src ON hub_raw(source, pulled_at);
CREATE TABLE IF NOT EXISTS hub_day(
  source TEXT NOT NULL, day TEXT NOT NULL, account_id TEXT NOT NULL DEFAULT '',
  article TEXT NOT NULL DEFAULT '', metric TEXT NOT NULL, value REAL,
  name TEXT, pulled_at TEXT,
  PRIMARY KEY(source, day, account_id, article, metric));
CREATE INDEX IF NOT EXISTS ix_hub_day_day ON hub_day(source, day);
CREATE TABLE IF NOT EXISTS hub_cost(
  article TEXT NOT NULL, account_id TEXT NOT NULL DEFAULT '', vendor_code TEXT, name TEXT,
  cost REAL, fulfillment REAL, vat REAL, delivery TEXT, pulled_at TEXT,
  PRIMARY KEY(article, account_id, delivery));
CREATE TABLE IF NOT EXISTS hub_ops(
  id TEXT PRIMARY KEY, day TEXT, account_id TEXT, article TEXT, kind TEXT,
  amount REAL, comment TEXT, raw TEXT, pulled_at TEXT);
CREATE TABLE IF NOT EXISTS hub_state(
  source TEXT PRIMARY KEY, frm TEXT, to_d TEXT, rows INTEGER DEFAULT 0,
  calls INTEGER DEFAULT 0, ok INTEGER DEFAULT 1, note TEXT, pulled_at TEXT);
CREATE TABLE IF NOT EXISTS hub_override(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  day TEXT NOT NULL, article TEXT NOT NULL DEFAULT '', account_id TEXT NOT NULL DEFAULT '',
  metric TEXT NOT NULL, value REAL, note TEXT, source TEXT DEFAULT 'ручная правка',
  updated_at TEXT, UNIQUE(day, article, account_id, metric));
CREATE TABLE IF NOT EXISTS hub_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, action TEXT, scope TEXT, detail TEXT);
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def audit(conn, action: str, scope: str, detail: str = "") -> None:
    ensure(conn)
    conn.execute("INSERT INTO hub_audit(ts,action,scope,detail) VALUES(?,?,?,?)",
                 (_now(), action, scope, str(detail)[:900]))
    conn.commit()


# ── реестр ручек TrueStats ────────────────────────────────────────────────────
_REG = None


def registry(refresh: bool = False) -> dict:
    """Все операции публичного API TrueStats, сгруппированные по разделам."""
    global _REG
    if _REG is None or refresh:
        try:
            _REG = json.loads(REG_PATH.read_text(encoding="utf-8"))
        except Exception:                                          # noqa: BLE001
            _REG = {"source": "", "operations": []}
    ops = _REG.get("operations", [])
    groups = {}
    for o in ops:
        g = groups.setdefault(o["tag"], {"tag": o["tag"], "ops": []})
        g["ops"].append(o)
    src_by_op = {s["op"]: s["key"] for s in SOURCES if s.get("op")}
    for g in groups.values():
        for o in g["ops"]:
            o["source"] = src_by_op.get(o["p"], "")
        g["n"] = len(g["ops"])
        g["used"] = sum(1 for o in g["ops"] if o["used"] or o["source"])
        g["daily"] = sum(1 for o in g["ops"] if o["daily"])
    return {"source": _REG.get("source", ""), "total": len(ops),
            "used": sum(1 for o in ops if o["used"] or src_by_op.get(o["p"])),
            "daily": sum(1 for o in ops if o["daily"]),
            "write": sum(1 for o in ops if o["write"]),
            "groups": sorted(groups.values(), key=lambda g: -g["n"])}


# ── покрытие: что лежит по дням ───────────────────────────────────────────────
def days_between(frm: str, to: str) -> list:
    a, b = date.fromisoformat(frm), date.fromisoformat(to)
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def _table_exists(conn, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (name,)).fetchone())


def coverage(conn, frm: str, to: str) -> dict:
    """Матрица «источник × день» + дыры. Это ответ на «что у меня уже загружено»."""
    ensure(conn)
    days = days_between(frm, to)
    out = []
    for s in SOURCES:
        t, key = s["table"], s["key"]
        row = {"key": key, "title": s["title"], "mp": s["mp"], "op": s.get("op", ""),
               "note": s.get("note", ""), "table": t, "kind": "snapshot" if s.get("snapshot")
               else ("window" if s.get("window") else "daily")}
        if not _table_exists(conn, t):
            row.update({"rows": 0, "days": {}, "missing": days, "have": 0, "state": None})
            out.append(row)
            continue
        if s.get("day_col"):
            dc = s["day_col"]
            extra, args = "", []
            if t == "hub_day":
                extra, args = " AND source=?", [key]
            q = (f"SELECT {dc} d, COUNT(*) n FROM {t} WHERE {dc} BETWEEN ? AND ?{extra} "
                 f"GROUP BY {dc}")
            per = {r["d"]: r["n"] for r in conn.execute(q, [frm, to] + args)}
            row["days"] = {d: per.get(d, 0) for d in days}
            row["have"] = sum(1 for d in days if per.get(d))
            row["missing"] = [d for d in days if not per.get(d)]
            row["rows"] = sum(per.values())
        elif s.get("window"):
            a, b = s["window"]
            extra, args = "", []
            if t == "ts_sizes":
                extra, args = "", []
            r = conn.execute(f"SELECT COUNT(*) n, MIN({a}) f, MAX({b}) t FROM {t}"
                             f" WHERE {a}<=? AND {b}>=?{extra}", [to, frm] + args).fetchone()
            row["rows"] = r["n"] or 0
            row["window"] = [r["f"], r["t"]]
            row["have"] = days.__len__() if row["rows"] else 0
            row["missing"] = [] if row["rows"] else days
            row["days"] = {}
        else:
            r = conn.execute(f"SELECT COUNT(*) n, MAX(pulled_at) p FROM {t}").fetchone()
            row["rows"] = r["n"] or 0
            row["pulled_at"] = r["p"]
            row["have"] = 0
            row["missing"] = []
            row["days"] = {}
        st = conn.execute("SELECT * FROM hub_state WHERE source=?", (key,)).fetchone()
        row["state"] = dict(st) if st else None
        out.append(row)
    return {"frm": frm, "to": to, "days": days, "sources": out,
            "total_rows": sum(r["rows"] for r in out)}


def readiness(conn, live: bool = True) -> dict:
    """Готовность данных на стороне TrueStats по аккаунтам (/v1/data-readiness)."""
    ensure(conn)
    err = ""
    if live:
        try:
            from ts_client import TrueStatsClient
            cl = TrueStatsClient()
            data = cl.request("GET", "/v1/data-readiness", tag="readiness")
            rows = _flatten_rows(data)
            conn.execute("DELETE FROM ts_readiness")
            for r in rows:
                if not isinstance(r, dict):
                    continue
                conn.execute("INSERT OR REPLACE INTO ts_readiness(account_id,data_type,status,last_date,error)"
                             " VALUES(?,?,?,?,?)",
                             (str(r.get("accountId") or r.get("account_id") or ""),
                              str(r.get("dataType") or r.get("type") or ""),
                              str(r.get("status") or ""),
                              str(r.get("lastDataDate") or r.get("lastDate") or r.get("checkedDate") or ""),
                              str(r.get("error") or r.get("syncEndedAt") or "")[:300]))
            conn.commit()
            audit(conn, "readiness", "TS", f"{len(rows)} записей")
        except Exception as e:                                     # noqa: BLE001
            err = f"{type(e).__name__}: {str(e)[:200]}"
            LOG.warn("hub", "готовность TS не получена", error=err)
    rows = [dict(r) for r in conn.execute("SELECT * FROM ts_readiness ORDER BY account_id, data_type")]
    return {"rows": rows, "n": len(rows), "error": err, "live": live}


# ── универсальная докачка ─────────────────────────────────────────────────────
def _client():
    from ts_client import TrueStatsClient
    return TrueStatsClient()


def _store_raw(conn, source: str, op: str, frm: str, to: str, data, calls: int, ok=True, note="") -> None:
    blob = zlib.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), 6)
    conn.execute("INSERT INTO hub_raw(source,op,frm,to_d,payload,bytes,calls,ok,note,pulled_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (source, op, frm, to, blob, len(blob), calls, int(ok), note[:400], _now()))
    conn.commit()


def raw_of(conn, source: str, limit: int = 5) -> list:
    ensure(conn)
    out = []
    for r in conn.execute("SELECT id,source,op,frm,to_d,bytes,calls,ok,note,pulled_at FROM hub_raw"
                          " WHERE source=? ORDER BY id DESC LIMIT ?", (source, limit)):
        out.append(dict(r))
    return out


def raw_payload(conn, raw_id: int):
    r = conn.execute("SELECT payload FROM hub_raw WHERE id=?", (raw_id,)).fetchone()
    if not r:
        return None
    return json.loads(zlib.decompress(r["payload"]).decode("utf-8"))


def _num(v):
    try:
        if v is None or v == "":
            return None
        return float(str(v).replace(" ", "").replace(",", "."))
    except Exception:                                              # noqa: BLE001
        return None


def _day_of(row: dict):
    for k in ("day", "date", "dateFrom", "period", "dt"):
        v = row.get(k)
        if isinstance(v, str) and len(v) >= 10 and v[4] == "-":
            return v[:10]
    return None


def _flatten_rows(data) -> list:
    """Достаём список строк из ответа любой формы: result / data / rows / items / сам список."""
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if not isinstance(data, dict):
        return []
    for k in ("result", "data", "rows", "items", "list", "operations", "campaigns", "stats", "summary"):
        v = data.get(k)
        if isinstance(v, list):
            return [r for r in v if isinstance(r, dict)]
        if isinstance(v, dict):
            inner = _flatten_rows(v)
            if inner:
                return inner
    return []


def _flat_metrics(r: dict, prefix: str = "", depth: int = 0) -> dict:
    """{total: {spend: 10}} → {total_spend: 10}: метрики часто лежат вложенно."""
    out = {}
    for k, v in (r or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and depth < 2:
            out.update(_flat_metrics(v, key + "_", depth + 1))
        elif isinstance(v, list):
            continue                      # списки (кампании, размеры) не сворачиваем в число
        else:
            out[key] = v
    return out


def _normalize(conn, source: str, rows: list, day_hint: str = "") -> int:
    """Длинные строки «день × аккаунт × артикул × метрика → значение» в hub_day."""
    n = 0
    skip = {"day", "date", "period", "name", "vendorCode", "article", "nmId", "accountId",
            "account_id", "currency", "id", "campaignId", "title", "status", "type"}
    for r in rows:
        day = _day_of(r) or day_hint
        if not day:
            continue
        acc = str(r.get("accountId") or r.get("account_id") or "")
        art = str(r.get("nmId") or r.get("article") or r.get("vendorCode") or "")
        nm = str(r.get("name") or r.get("title") or "")[:120]
        for k, v in _flat_metrics(r).items():
            if k in skip:
                continue
            val = _num(v)
            if val is None:
                continue
            conn.execute("INSERT OR REPLACE INTO hub_day(source,day,account_id,article,metric,value,name,pulled_at)"
                         " VALUES(?,?,?,?,?,?,?,?)", (source, day, acc, art, k, val, nm, _now()))
            n += 1
    conn.commit()
    return n


def _body_for(op: dict, frm: str, to: str, extra: dict | None = None) -> dict:
    """Тело собираем по схеме ручки: какие поля и какого типа — такие и шлём.
    У /adv/campaigns/summary поля snake_case (date_from), у /reporting/* — camelCase;
    угадывать нельзя, иначе 400 Validation failed."""
    spec = op.get("body") or {}
    body = {}
    for k, meta in spec.items():
        kl = k.lower()
        typ = meta.get("t") or "string"
        req = meta.get("req")
        if kl in ("datefrom", "date_from"):
            body[k] = frm
        elif kl in ("dateto", "date_to"):
            body[k] = to
        elif kl == "months":
            body[k] = sorted({d[:7] + "-01" for d in days_between(frm, to)})
        elif kl in ("day", "date") and typ == "string":
            body[k] = frm
        elif kl == "page":
            body[k] = 1
        elif kl in ("limit", "pagesize", "perpage"):
            body[k] = 100
        elif k == "filters":
            body[k] = []                  # в примерах документации именно [] (пустой набор фильтров)
        elif k in ("orderBy", "financialMod", "columns", "group_by", "withSummary"):
            body[k] = [] if typ == "array" else ({} if typ == "object"
                      else (False if typ == "boolean" else None))
        elif not req:
            continue                      # прочее необязательное не шлём — меньше поводов для 400
        elif meta.get("enum"):
            body[k] = meta["enum"][0]
        elif typ == "array":
            body[k] = []
        elif typ == "object":
            body[k] = {}
        elif typ in ("integer", "number"):
            body[k] = meta.get("def") if meta.get("def") is not None else 0
        elif typ == "boolean":
            body[k] = bool(meta.get("def"))
        else:
            body[k] = meta.get("def") if meta.get("def") is not None else ""
    for k, v in (extra or {}).items():
        body[k] = v
    if not body and op["m"] == "POST":
        body = {"dateFrom": frm, "dateTo": to}
    return body


def pull_generic(conn, source: str, frm: str, to: str, client=None, extra: dict | None = None,
                 max_pages: int = 12) -> dict:
    """Качаем любую read-only ручку TS за период и сохраняем сырьё + подневные значения."""
    ensure(conn)
    ops = {o["p"]: o for g in registry()["groups"] for o in g["ops"]}
    s = BY_KEY[source]
    op = ops.get(s["op"])
    if not op:
        return {"ok": False, "error": f"ручка {s['op']} не найдена в реестре"}
    cl = client or _client()
    rows, calls, pages = [], 0, 0
    body = _body_for(op, frm, to, extra)
    try:
        while pages < max_pages:
            data = cl.request(op["m"], op["p"], body=body if op["m"] == "POST" else None,
                              params=None if op["m"] == "POST" else body, tag=f"hub:{source}")
            calls += 1
            pages += 1
            chunk = _flatten_rows(data)
            rows += chunk
            _store_raw(conn, source, op["p"], frm, to, data, calls)
            # пагинация: только если ручка её действительно объявляет
            pk = [k for k in ("page", "offset", "cursor") if k in (op.get("body") or [])]
            if not pk or not chunk:
                break
            if "page" in pk:
                body["page"] = body.get("page", 1) + 1
            elif "offset" in pk:
                body["offset"] = body.get("offset", 0) + len(chunk)
            else:
                break
        n = _normalize(conn, source, rows, day_hint=frm if frm == to else "")
        if source == "fin_ops":
            n = _store_ops(conn, rows) or n
        conn.execute("INSERT OR REPLACE INTO hub_state(source,frm,to_d,rows,calls,ok,note,pulled_at)"
                     " VALUES(?,?,?,?,?,?,?,?)",
                     (source, frm, to, n, calls, 1, f"{len(rows)} строк ответа", _now()))
        conn.commit()
        audit(conn, "pull", source, f"{frm}…{to}: строк {len(rows)}, значений {n}, вызовов {calls}")
        LOG.info("hub", f"{s['title']}: {frm}…{to} → {n} значений", calls=calls)
        return {"ok": True, "source": source, "rows": len(rows), "values": n, "calls": calls}
    except Exception as e:                                         # noqa: BLE001
        msg = f"{type(e).__name__}: {str(e)[:300]}"
        conn.execute("INSERT OR REPLACE INTO hub_state(source,frm,to_d,rows,calls,ok,note,pulled_at)"
                     " VALUES(?,?,?,?,?,?,?,?)", (source, frm, to, 0, calls, 0, msg, _now()))
        conn.commit()
        audit(conn, "pull-fail", source, msg)
        LOG.warn("hub", f"{s['title']}: не выкачалось", error=msg)
        return {"ok": False, "source": source, "error": msg, "calls": calls}


def _store_ops(conn, rows: list) -> int:
    n = 0
    for r in rows:
        oid = str(r.get("id") or r.get("operationId") or "")
        if not oid:
            continue
        day = str(r.get("operationDate") or r.get("accrualDate") or "")[:10] or _day_of(r) or ""
        conn.execute("INSERT OR REPLACE INTO hub_ops(id,day,account_id,article,kind,amount,comment,raw,pulled_at)"
                     " VALUES(?,?,?,?,?,?,?,?,?)",
                     (oid, day, str(r.get("accountId") or ""), str(r.get("nmId") or r.get("article") or ""),
                      str(r.get("operationType") or r.get("activityType") or r.get("type") or ""),
                      _num(r.get("amount") or r.get("sum") or r.get("value")),
                      str(r.get("description") or r.get("comment") or "")[:300],
                      json.dumps(r, ensure_ascii=False)[:4000], _now()))
        n += 1
    conn.commit()
    return n


def pull_costs(conn, limit: int = 1000, max_pages: int = 20, client=None) -> dict:
    """Себестоимость — справочник по артикулам (не по дням): снимаем снапшот целиком."""
    ensure(conn)
    cl = client or _client()
    page, got, calls, total = 1, 0, 0, None
    try:
        while page <= max_pages:
            data = cl.request("POST", "/income/list", body={"page": page, "limit": limit}, tag="hub:costs")
            calls += 1
            items = (data or {}).get("items") or []
            pg = (data or {}).get("pagination") or {}
            total = pg.get("total", total)
            _store_raw(conn, "costs", "/income/list", "", "", data, calls)
            for r in items:
                art = str(r.get("marketplaceArticle") or r.get("nmId") or "")
                if not art:
                    continue
                conn.execute("INSERT OR REPLACE INTO hub_cost(article,account_id,vendor_code,name,cost,"
                             "fulfillment,vat,delivery,pulled_at) VALUES(?,?,?,?,?,?,?,?,?)",
                             (art, str(r.get("accountId") or ""), str(r.get("vendorCode") or "")[:120],
                              str(r.get("title") or "")[:160], _num(r.get("minCost")),
                              _num(r.get("minFulfillment")), _num(r.get("minVat") or r.get("vat")),
                              str(r.get("effectiveDeliveryMethod") or "общий"), _now()))
                got += 1
            conn.commit()
            if not items or (total and page * limit >= total):
                break
            page += 1
        conn.execute("INSERT OR REPLACE INTO hub_state(source,frm,to_d,rows,calls,ok,note,pulled_at)"
                     " VALUES('costs','','',?,?,1,?,?)",
                     (got, calls, f"всего в TS: {total}", _now()))
        conn.commit()
        audit(conn, "pull", "costs", f"артикулов {got} из {total}, вызовов {calls}")
        LOG.info("hub", f"себестоимость: {got} артикулов из {total}", calls=calls)
        return {"ok": True, "source": "costs", "rows": got, "total": total, "calls": calls}
    except Exception as e:                                         # noqa: BLE001
        msg = f"{type(e).__name__}: {str(e)[:250]}"
        conn.execute("INSERT OR REPLACE INTO hub_state(source,frm,to_d,rows,calls,ok,note,pulled_at)"
                     " VALUES('costs','','',?,?,0,?,?)", (got, calls, msg, _now()))
        conn.commit()
        return {"ok": False, "source": "costs", "error": msg, "rows": got, "calls": calls}


def pull(conn, source: str, frm: str, to: str, force: bool = False, **kw) -> dict:
    """Единая точка докачки: свои проверенные качалки + универсальная для остальных."""
    ensure(conn)
    if source not in BY_KEY:
        return {"ok": False, "error": f"неизвестный источник {source}"}
    LOG.info("hub", f"докачка «{BY_KEY[source]['title']}» {frm}…{to}")
    if source == "products_day":
        import daily as DL
        r = DL.pull_range(conn, frm=frm, to=to, force=force)
        audit(conn, "pull", source, f"{frm}…{to}: {r}")
        return {"ok": True, "source": source, **({"days": r.get("days"), "rows": r.get("rows")} if isinstance(r, dict) else {})}
    if source == "sizes":
        import sizes as SZ
        r = SZ.pull(conn, frm=frm, to=to)
        audit(conn, "pull", source, f"{frm}…{to}: {r}")
        return {"ok": bool(r.get("ok", True)), "source": source, "detail": r}
    if source == "warehouses":
        import sizes as SZ
        r = SZ.pull_warehouses(conn, frm=frm, to=to)
        audit(conn, "pull", source, str(r)[:300])
        return {"ok": bool(r.get("ok", True)), "source": source, "detail": r}
    if source == "cab_funnel":
        import cards as C
        r = C.sync_window(conn, frm, to)
        audit(conn, "pull", source, str(r)[:300])
        return {"ok": True, "source": source, "detail": r}
    if source in ("cab_products", "cab_wh_stock"):
        import fbo as F
        r = F.pull_cabinet(conn, mp=kw.get("mp") or "", cab=kw.get("cab") or "")
        audit(conn, "pull", source, str(r)[:300])
        return {"ok": True, "source": source, "detail": r}
    if source == "costs":
        return pull_costs(conn, limit=int(kw.get("limit") or 1000), max_pages=int(kw.get("max_pages") or 20))
    if source == "ozon_perf":
        import ozonperf as OP
        r = OP.pull(conn, frm=frm, to=to)
        audit(conn, "pull", source, str(r)[:300])
        return r
    return pull_generic(conn, source, frm, to)


def pull_all(conn, frm: str, to: str, sources=None, **kw) -> dict:
    """Докачка всего за период: идём по источникам по очереди, ошибки не останавливают остальные."""
    ensure(conn)
    keys = sources or [s["key"] for s in SOURCES]
    out = []
    for k in keys:
        if k not in BY_KEY:
            out.append({"source": k, "ok": False, "error": "неизвестный источник"})
            continue
        try:
            r = pull(conn, k, frm, to, **kw)
        except Exception as e:                                     # noqa: BLE001
            r = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        r["source"] = k
        out.append(r)
        LOG.info("hub", f"докачка {k}: {'ok' if r.get('ok') else r.get('error', '')[:80]}")
    ok = sum(1 for r in out if r.get("ok"))
    audit(conn, "pull-all", f"{frm}…{to}", f"{ok}/{len(out)} источников")
    return {"ok": ok == len(out), "done": ok, "total": len(out), "results": out}


# ── правки пользователя ───────────────────────────────────────────────────────
METRICS = ["sales", "realisation", "to_transfer", "profit", "orders_count", "sales_count",
           "advertising", "commission", "logistics", "storage", "returns", "cost_of_sales",
           "stock_balance", "fbs_stock", "cost"]


def overrides(conn, frm: str = "", to: str = "") -> list:
    ensure(conn)
    q, args = "SELECT * FROM hub_override", []
    if frm and to:
        q += " WHERE day BETWEEN ? AND ?"
        args = [frm, to]
    return [dict(r) for r in conn.execute(q + " ORDER BY day DESC, article, metric", args)]


def set_override(conn, day: str, metric: str, value, article: str = "", account_id: str = "",
                 note: str = "") -> dict:
    """Правка поверх источника. Исходные данные не трогаем — их всегда можно вернуть."""
    ensure(conn)
    if metric not in METRICS:
        return {"ok": False, "error": f"метрика {metric} не правится (список: {', '.join(METRICS)})"}
    v = _num(value)
    if v is None:
        return {"ok": False, "error": "значение должно быть числом"}
    old = conn.execute("SELECT value FROM hub_override WHERE day=? AND article=? AND account_id=? AND metric=?",
                       (day, article, account_id, metric)).fetchone()
    conn.execute("INSERT OR REPLACE INTO hub_override(day,article,account_id,metric,value,note,source,updated_at)"
                 " VALUES(?,?,?,?,?,?,?,?)",
                 (day, article, account_id, metric, v, note[:300], "ручная правка", _now()))
    conn.commit()
    audit(conn, "override", f"{day}/{article or 'все'}/{metric}",
          f"{old['value'] if old else '—'} → {v} {note}".strip())
    LOG.info("hub", f"правка {day} {article or 'все артикулы'} {metric} = {v}")
    return {"ok": True, "day": day, "article": article, "metric": metric, "value": v,
            "was": old["value"] if old else None}


def clear_override(conn, day: str, metric: str, article: str = "", account_id: str = "") -> dict:
    ensure(conn)
    conn.execute("DELETE FROM hub_override WHERE day=? AND article=? AND account_id=? AND metric=?",
                 (day, article, account_id, metric))
    conn.commit()
    audit(conn, "override-revert", f"{day}/{article or 'все'}/{metric}", "вернули значение источника")
    return {"ok": True}


def pivot_sql(conn, frm: str, to: str, cols: list) -> tuple:
    """CTE с правками для подневной таблицы: (sql, args, набор_правленых_метрик).

    Витрины подставляют COALESCE(правка, исходник) — исходные строки остаются нетронутыми.
    """
    ensure(conn)
    have = {r["metric"] for r in conn.execute(
        "SELECT DISTINCT metric FROM hub_override WHERE day BETWEEN ? AND ?", (frm, to))}
    use = [c for c in cols if c in have]
    if not use:
        return "", [], set()
    piv = ",\n".join(f"MAX(CASE WHEN metric='{c}' THEN value END) AS {c}" for c in use)
    sql = (f", ovp AS (SELECT day, article, account_id, {piv} FROM hub_override "
           f"WHERE day BETWEEN ? AND ? GROUP BY day, article, account_id)")
    return sql, [frm, to], set(use)


def override_deltas(conn, frm: str, to: str) -> dict:
    """Насколько правка меняет исходные значения: по артикулам и по дням.

    Семантика правки (показана в UI):
      · день + артикул + кабинет → значение конкретной строки;
      · день + артикул           → сумма по кабинетам этого артикула за день;
      · день без артикула        → итог дня; дельта относится к самой крупной строке дня,
                                   чтобы суммы витрин сходились, а исходник остался цел.
    Исходные строки TS не меняются: витрина получает сумму + дельта.
    """
    ensure(conn)
    ovs = overrides(conn, frm, to)
    if not ovs:
        return {"by_article": {}, "by_day": {}, "edited": [], "n": 0}
    cache = {}

    def rows_of(day, art="", acc=""):
        key = (day, art, acc)
        if key not in cache:
            q, args = "SELECT * FROM ts_products_daily WHERE day=?", [day]
            if art:
                q += " AND article=?"
                args.append(art)
            if acc:
                q += " AND account_id=?"
                args.append(acc)
            cache[key] = [dict(r) for r in conn.execute(q, args)]
        return cache[key]

    by_article, by_day, edited = {}, {}, set()
    for o in ovs:
        day, art, acc, metric = o["day"], o["article"], o["account_id"], o["metric"]
        rs = rows_of(day, art, acc)
        if not rs:
            continue                      # правка на день/артикул, которого нет в базе — не выдумываем
        was = sum(_num(r.get(metric)) or 0.0 for r in rs)
        delta = float(o["value"]) - was
        if not delta:
            continue
        if art:
            ka = (art, acc, metric)
            by_article[ka] = by_article.get(ka, 0.0) + delta
            edited.add(art)
        else:
            big = max(rs, key=lambda r: _num(r.get(metric)) or 0.0)
            ka = (big["article"], str(big["account_id"] or ""), metric)
            by_article[ka] = by_article.get(ka, 0.0) + delta
            edited.add(big["article"])
        kd = (day, metric)
        by_day[kd] = by_day.get(kd, 0.0) + delta
    return {"by_article": by_article, "by_day": by_day, "edited": sorted(edited), "n": len(ovs)}


def current_value(conn, day: str, metric: str, article: str = "", account_id: str = "") -> dict:
    """Что сейчас в источнике по этому дню/артикулу/метрике — чтобы правка была осознанной.

    Показываем три числа: источник, ваша правка (если есть) и то, что уйдёт в витрину.
    Семантика та же, что у override_deltas: артикул+кабинет = строка, артикул = сумма
    по кабинетам, без артикула = итог дня.
    """
    ensure(conn)
    if not day or metric not in METRICS:
        return {"ok": False, "error": "нужны день и правимая метрика", "metrics": METRICS}
    q, args = "SELECT * FROM ts_products_daily WHERE day=?", [day]
    if article:
        q += " AND article=?"
        args.append(article)
    if account_id:
        q += " AND account_id=?"
        args.append(account_id)
    rs = [dict(r) for r in conn.execute(q, args)]
    src = sum(_num(r.get(metric)) or 0.0 for r in rs)
    ov = conn.execute("SELECT value, note, updated_at FROM hub_override"
                      " WHERE day=? AND article=? AND account_id=? AND metric=?",
                      (day, article, account_id, metric)).fetchone()
    scope = ("строка артикула в кабинете" if article and account_id else
             "артикул за день (сумма по кабинетам)" if article else "итог дня по всем артикулам")
    return {"ok": True, "day": day, "metric": metric, "article": article, "account_id": account_id,
            "rows": len(rs), "source": round(src, 2),
            "override": (float(ov["value"]) if ov else None),
            "effective": round(float(ov["value"]) if ov else src, 2),
            "note": (ov["note"] if ov else ""), "updated_at": (ov["updated_at"] if ov else ""),
            "scope": scope,
            "hint": ("введите НОВОЕ значение — оно перезапишет источник в витринах; "
                     "исходник TS не меняется, кнопка «вернуть источник» откатит правку")}


def apply_to_articles(conn, rows: list, frm: str, to: str) -> list:
    """Прибавляем дельты правок к суммам периода и помечаем строку как правленую."""
    d = override_deltas(conn, frm, to)
    if not d["by_article"]:
        return rows
    used = set()
    for r in rows:
        hit = False
        for (art, acc, metric), delta in d["by_article"].items():
            if art != r.get("article"):
                continue
            if acc and acc != str(r.get("account_id") or ""):
                continue
            if metric not in r:
                continue
            if not acc:
                # правка на артикул без кабинета: дельта один раз, а не в каждый кабинет
                if (art, metric) in used:
                    r["edited"] = True
                    continue
                used.add((art, metric))
            r[metric] = (_num(r.get(metric)) or 0.0) + delta
            hit = True
        if hit:
            r["edited"] = True
    return rows


def apply_to_days(conn, rows: list, frm: str, to: str) -> list:
    d = override_deltas(conn, frm, to)
    if not d["by_day"]:
        return rows
    for r in rows:
        hit = False
        for (day, metric), delta in d["by_day"].items():
            if day == r.get("day") and metric in r:
                r[metric] = (_num(r.get(metric)) or 0.0) + delta
                hit = True
        if hit:
            r["edited"] = True
    return rows


def series(conn, source: str, frm: str, to: str, metric: str = "", account_id: str = "") -> list:
    """Ряд по дням из любого подневного источника хаба — для графиков за любой период."""
    ensure(conn)
    q = ("SELECT day, SUM(value) value, COUNT(*) n FROM hub_day WHERE source=? AND day BETWEEN ? AND ?")
    args = [source, frm, to]
    if metric:
        q += " AND metric=?"
        args.append(metric)
    if account_id:
        q += " AND account_id=?"
        args.append(account_id)
    return [dict(r) for r in conn.execute(q + " GROUP BY day ORDER BY day", args)]


def metrics_of(conn, source: str) -> list:
    ensure(conn)
    return [r["metric"] for r in conn.execute(
        "SELECT metric, COUNT(*) n FROM hub_day WHERE source=? GROUP BY metric ORDER BY n DESC", (source,))]


def summary(conn, frm: str, to: str) -> dict:
    """Шапка страницы «Данные»: сколько всего лежит, что качалось последним, где дыры."""
    cov = coverage(conn, frm, to)
    ensure(conn)
    edits = conn.execute("SELECT COUNT(*) n FROM hub_override").fetchone()["n"]
    last = [dict(r) for r in conn.execute("SELECT * FROM hub_state ORDER BY pulled_at DESC LIMIT 8")]
    raws = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(bytes),0) b FROM hub_raw").fetchone()
    return {"coverage": cov, "edits": edits, "last": last,
            "raw_files": raws["n"], "raw_bytes": raws["b"],
            "registry": {k: registry()[k] for k in ("total", "used", "daily", "write")}}
