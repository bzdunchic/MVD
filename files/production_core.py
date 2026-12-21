# -*- coding: utf-8 -*-
"""Производственный контур NEXORA v2.8.0 — «что и сколько шить».

Источники:
  1) файлы 1С из data/1c/inbox/{stock,sales}   (xls/xlsx/csv, только чтение);
  2) каталоги площадок из data/1c/catalog/*.json (read-only снимки API, если есть);
  3) боевая БД ozon.db — ТОЛЬКО ЧТЕНИЕ (products/sales/postings/finance_events/stocks).

Правила заказчика:
  • главный показатель — «Свободный остаток»;
  • ключ товара — штрихкод (EAN), SKU площадок вторичен;
  • бренд и канал определяются СКЛАДОМ 1С, а не карточкой площадки;
  • аномалии помечаются, но не «подгоняются»;
  • иерархия: модель → цвет → размер.

Модуль ничего не пишет в ozon.db и не меняет исходные файлы.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import threading
from collections import defaultdict
from pathlib import Path

import production_1c as p1c

BASE_DIR = Path(__file__).resolve().parent
INBOX = BASE_DIR / "data" / "1c" / "inbox"
CATALOG_DIR = BASE_DIR / "data" / "1c" / "catalog"
STATE_DIR = BASE_DIR / "data" / "1c" / "state"

# ---------------------------------------------------------------- склады
# role: selling | donor | gp | minsk
WAREHOUSES = {
    "склад монил вб":                    {"brand": "monill",    "channel": "wb",   "role": "selling", "title": "Монил ВБ"},
    "склад монил озон":                  {"brand": "monill",    "channel": "ozon", "role": "selling", "title": "Монил Озон"},
    "склад бум вб":                      {"brand": "boom_club", "channel": "wb",   "role": "selling", "title": "БУМ ВБ"},
    "склад бум озон":                    {"brand": "boom_club", "channel": "ozon", "role": "selling", "title": "БУМ Озон"},
    "склад трикотаж маркетплейсы":       {"brand": "viotex",    "channel": "wb",   "role": "selling", "title": "Виотекс ВБ"},
    "склад трикотаж озон":               {"brand": "viotex",    "channel": "ozon", "role": "selling", "title": "Виотекс Озон"},
    "склад бум маркетплейсы":            {"brand": "boom_club", "channel": None,   "role": "donor",   "title": "Бум МП (донор)"},
    "трикотаж склад бум":                {"brand": "boom_club", "channel": None,   "role": "gp",      "title": "Трикотаж БУМ (опт + выход производства)"},
    "сайт-трикотаж склад готовой продукции -": {"brand": None,  "channel": None,   "role": "gp",      "title": "ГП / производство"},
    "трикотаж гп склад -минская бум":    {"brand": "boom_club", "channel": None,   "role": "minsk",   "title": "Минская БУМ"},
}
ROLE_TITLES = {"selling": "Продающие склады", "donor": "Донор", "gp": "Производство / опт", "minsk": "Минская"}
BRAND_TITLES = {"monill": "Monill", "boom_club": "Детский бум", "viotex": "Виотекс", "mixed": "Общий / без бренда"}


def wh_meta(name: str) -> dict:
    key = p1c.norm(name).lower()
    if key in WAREHOUSES:
        return dict(WAREHOUSES[key], name=name)
    return {"brand": None, "channel": None, "role": "unknown", "title": name, "name": name}


# ---------------------------------------------------------------- кэш файлов
_CACHE = {}
_LOCK = threading.Lock()


def _cached_parse(path: Path):
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _LOCK:
        hit = _CACHE.get(str(path))
        if hit and hit[0] == key:
            return hit[1]
    data = p1c.parse_file(path)
    with _LOCK:
        _CACHE[str(path)] = (key, data)
    return data


def scan_inbox(root: Path = None):
    """Ищет файлы остатков и продаж. Приоритет — самый свежий по времени среза/имени.

    Дополнительно возвращает seen[] — ВСЕ найденные файлы, включая те, что не удалось
    прочитать: человек должен видеть «файл есть, но формат другой», а не «файлов нет».
    """
    root = Path(root or INBOX)
    out = {"stock": [], "sales": [], "errors": [], "seen": [], "root": str(root)}
    if not root.exists():
        out["missing_root"] = True
        return out
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in (".xls", ".xlsx", ".csv"):
            continue
        if "processed" in p.parts or p.name.startswith("~$"):
            continue
        try:
            rel = p.relative_to(root)
            folder = rel.parts[0] if len(rel.parts) > 1 else ""
        except Exception:
            folder = ""
        seen = {"file": p.name, "path": str(p), "folder": folder,
                "size": p.stat().st_size,
                "mtime": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
        try:
            d = _cached_parse(p)
        except Exception as e:
            msg = str(e)[:600]
            seen.update({"kind": None, "rows": 0, "error": msg})
            out["errors"].append({"file": p.name, "path": str(p), "error": msg})
            out["seen"].append(seen)
            continue
        if d.get("kind") in ("stock", "sales"):
            seen.update({"kind": d["kind"], "rows": len(d.get("leaves") or []),
                         "layout": d.get("layout", "pivot")})
            out[d["kind"]].append(d)
        else:
            seen.update({"kind": None, "rows": 0, "error": "тип отчёта не определён"})
            out["errors"].append({"file": p.name, "path": str(p), "error": "тип отчёта не определён"})
        out["seen"].append(seen)
    for k in ("stock", "sales"):
        out[k].sort(key=lambda d: (d.get("as_of") or d.get("period") or "", d.get("mtime") or ""), reverse=True)
    return out


# ---------------------------------------------------------------- каталоги площадок

def load_catalogs(root: Path = None):
    """Read-only снимки каталогов: data/1c/catalog/{ozon,wb,ym}.json.

    Формат (компактный):
      ozon.json: {"<cabinet>": [{"offer_id","barcode","barcodes","model","color","size"}]}
      wb.json:   {"<cabinet>": [{"vendorCode","brand","sizes":[{"techSize","skus":[..]}]}]}
      ym.json:   [{"offerId","barcodes":[..]}]
    """
    root = Path(root or CATALOG_DIR)
    out = {"ozon": {}, "wb": {}, "ym": [], "ym_meta": {}, "files": []}
    if not root.exists():
        return out
    for name, key in (("ozon.json", "ozon"), ("wb.json", "wb"), ("ym.json", "ym")):
        f = root / name
        if not f.exists():
            continue
        try:
            out[key] = json.loads(f.read_text(encoding="utf-8"))
            out["files"].append({"file": name, "mtime": dt.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")})
        except Exception:
            continue
    mf = root / "ym_meta.json"
    if mf.exists():
        try:
            out["ym_meta"] = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            pass
    return out


def _wb_split(vc: str):
    vc = str(vc or "")
    if "/" in vc:
        a, b = vc.split("/", 1)
        return a.strip(), b.strip()
    if "-" in vc:
        # «АНИТА-темно-серый» → модель АНИТА, цвет темно-серый;
        # «Марсель-1» / «Омбре-1 (СН001)» → это имя модели, цвета нет.
        head, tail = vc.split("-", 1)
        if head and tail and re.match(r"^[А-Яа-яA-Za-z]", tail.strip()):
            return head.strip(), tail.strip()
    return vc.strip(), ""


def build_barcode_index(catalogs, conn=None):
    """barcode → {model,color,size, links:[{mp,cabinet,sku,...}], brand_hint}."""
    idx = {}

    def put(bc, model, color, size, link):
        bc = str(bc or "").strip()
        if not bc:
            return
        e = idx.setdefault(bc, {"barcode": bc, "model": "", "color": "", "size": "", "links": []})
        if model and not e["model"]:
            e["model"] = model
        if color and not e["color"]:
            e["color"] = color
        if size and not e["size"]:
            e["size"] = str(size)
        e["links"].append(link)

    for cab, rows in (catalogs.get("ozon") or {}).items():
        for r in rows:
            parts = str(r.get("offer_id") or "").split("/")
            model = r.get("model") or (parts[0] if parts else "")
            color = r.get("color") or (parts[1] if len(parts) > 1 else "")
            size = r.get("size") or (parts[2] if len(parts) > 2 else "")
            for bc in set([r.get("barcode")] + list(r.get("barcodes") or [])):
                put(bc, model, color, size, {"mp": "ozon", "cabinet": cab, "offer_id": r.get("offer_id"), "sku": r.get("sku")})
    for cab, rows in (catalogs.get("wb") or {}).items():
        for r in rows:
            model, color = _wb_split(r.get("vendorCode"))
            for s in r.get("sizes") or []:
                for bc in s.get("skus") or []:
                    put(bc, model, color, s.get("techSize"),
                        {"mp": "wb", "cabinet": cab, "nmID": r.get("nmID"), "vendorCode": r.get("vendorCode"), "brand": r.get("brand")})
    for r in catalogs.get("ym") or []:
        parts = str(r.get("offerId") or "").split("/")
        for bc in r.get("barcodes") or []:
            put(bc, parts[0] if parts else "", parts[1] if len(parts) > 1 else "",
                parts[2] if len(parts) > 2 else "", {"mp": "ym", "cabinet": "ym_1", "offerId": r.get("offerId")})

    # боевая БД (только чтение): products.barcode может содержать несколько через ';'
    if conn is not None:
        try:
            for r in conn.execute("SELECT cabinet_id, sku, offer_id, model, color, size, barcode FROM products WHERE barcode IS NOT NULL AND barcode!=''"):
                mk = "ozon" if int(r["cabinet_id"]) < 900000 else ("ym" if int(r["cabinet_id"]) >= 910000 else "wb")
                for bc in str(r["barcode"]).split(";"):
                    put(bc, r["model"], r["color"], r["size"],
                        {"mp": mk, "cabinet": str(r["cabinet_id"]), "sku": r["sku"], "offer_id": r["offer_id"], "from_db": True})
        except Exception:
            pass
    return idx


# ---------------------------------------------------------------- ключи сопоставления

def _mbase(x):
    x = p1c.norm(x)
    x = re.sub(r"\(.*?\)", "", x)
    return re.sub(r"[-\s.]", "", x)


def _cbase(x):
    return re.sub(r"[\s\-]", "", p1c.norm(x))


def _sbase(x):
    m = re.match(r"^\d+", str(x or ""))
    return m.group() if m else p1c.norm(x)


def text_key(model, color, size):
    return (_mbase(model), _cbase(color), _sbase(size))


# ---------------------------------------------------------------- агрегация

def _new_item():
    return {
        "model": "", "color": "", "size": "", "type": "", "category": "apparel",
        "barcodes": set(), "brands": set(), "channels": set(),
        "free": defaultdict(float), "qty": defaultdict(float),
        "free_total": 0.0, "qty_total": 0.0,
        "sales_months": defaultdict(lambda: {"qty": 0.0, "amount": 0.0}),
        "sales_qty": 0.0, "sales_amount": 0.0,
        "mp": defaultdict(lambda: {"orders": 0.0, "buyout": 0.0, "returns": 0.0, "stock": 0.0, "revenue": 0.0}),
        "links": [], "flags": set(), "warehouses": defaultdict(float),
        "match_source": set(), "nomenclatures": set(),
    }


def aggregate(stock_docs, sales_docs, bc_index, conn=None, period=None):
    """Собирает плоский список SKU-уровня (модель/цвет/размер) из 1С + площадок."""
    items = {}

    def item_for(model, color, size):
        k = (p1c.norm(model), _cbase(color), _sbase(size))
        it = items.get(k)
        if it is None:
            it = _new_item()
            it["model"], it["color"], it["size"] = model, color, size
            items[k] = it
        return it

    # --- 1. Остатки 1С ---
    stock = stock_docs[0] if stock_docs else None
    wh_summary = []
    anomalies = []
    if stock:
        for w in stock["warehouses"]:
            m = wh_meta(w["name"])
            wh_summary.append({**w, **{k: m[k] for k in ("brand", "channel", "role", "title")}})
        for l in stock["leaves"]:
            meta = wh_meta(l["warehouse"])
            model = l["model"] or l["nomenclature"]
            it = item_for(model, l["color"], l["size"])
            it["type"] = it["type"] or l["type"]
            it["category"] = l.get("category") or it["category"]
            it["nomenclatures"].add(l["nomenclature"])
            if l["barcode"]:
                it["barcodes"].add(l["barcode"])
            if meta["brand"]:
                it["brands"].add(meta["brand"])
            if meta["channel"]:
                it["channels"].add(meta["channel"])
            role = meta["role"]
            it["free"][role] += l["free"]
            it["qty"][role] += l["qty"]
            it["free_total"] += l["free"]
            it["qty_total"] += l["qty"]
            it["warehouses"][l["warehouse"]] += l["free"]
            for f in l["flags"]:
                it["flags"].add(f)
                anomalies.append({"kind": f, "warehouse": l["warehouse"], "model": model,
                                  "color": l["color"], "size": l["size"], "barcode": l["barcode"],
                                  "qty": l["qty"], "free": l["free"], "row": l["row"], "file": stock["file"]})
            bi = bc_index.get(l["barcode"])
            if bi:
                it["match_source"].add("barcode")
                for ln in bi["links"]:
                    if ln not in it["links"]:
                        it["links"].append(ln)
            elif l["barcode"]:
                it["flags"].add("not_on_marketplaces")

    # --- 2. Продажи 1С (штрихкода в отчёте нет) ---
    nomchar2bc = {}
    if stock:
        for l in stock["leaves"]:
            if l["barcode"]:
                nomchar2bc[(p1c.norm(p1c.strip_unit(l["nomenclature"])), p1c.norm(l["characteristic"]))] = l["barcode"]
    text2bc = defaultdict(set)
    for bc, e in bc_index.items():
        text2bc[text_key(e["model"], e["color"], e["size"])].add(bc)

    sales_stats = defaultdict(int)
    months = set()
    for doc in sales_docs[:1]:
        for l in doc["leaves"]:
            model = l["model"] or l["nomenclature"]
            it = item_for(model, l["color"], l["size"])
            it["type"] = it["type"] or l["type"]
            if l.get("category"): it["category"] = l["category"]
            it["nomenclatures"].add(l["nomenclature"])
            key = (p1c.norm(p1c.strip_unit(l["nomenclature"])), p1c.norm(l["characteristic"]))
            bc = l.get("barcode") or nomchar2bc.get(key)
            how = "barcode_1c" if bc else None
            if not bc:
                cand = text2bc.get(text_key(model, l["color"], l["size"])) or set()
                if len(cand) == 1:
                    bc = next(iter(cand))
                    how = "text_unique"
                elif len(cand) > 1:
                    how = "text_ambiguous"
                    it["flags"].add("sales_match_ambiguous")
                else:
                    how = "unmatched"
                    it["flags"].add("sales_unmatched")
            if bc:
                it["barcodes"].add(bc)
                bi = bc_index.get(bc)
                if bi:
                    for ln in bi["links"]:
                        if ln not in it["links"]:
                            it["links"].append(ln)
            it["match_source"].add(how)
            sales_stats[how] += 1
            for m, v in l["months"].items():
                if period and not (period[0] <= m <= period[1]):
                    continue
                months.add(m)
                it["sales_months"][m]["qty"] += v["qty"]
                it["sales_months"][m]["amount"] += v["amount"]
                it["sales_qty"] += v["qty"]
                it["sales_amount"] += v["amount"]

    # --- 3. Факты площадок из БД (только чтение) ---
    if conn is not None:
        _attach_mp_facts(items, bc_index, conn, period)

    rows = []
    for it in items.values():
        rows.append(_finalize(it))
    rows.sort(key=lambda r: (-r["sales_qty"], r["model"]))
    return {"rows": rows, "warehouses": wh_summary, "anomalies": anomalies,
            "sales_match": dict(sales_stats), "months": sorted(months),
            "stock_file": stock["file"] if stock else None,
            "stock_as_of": stock["as_of"] if stock else None,
            "sales_file": sales_docs[0]["file"] if sales_docs else None,
            "sales_period": sales_docs[0]["period"] if sales_docs else None,
            "reconciled": stock["reconciled"] if stock else None,
            "stock_totals": stock["totals"] if stock else None}


def _attach_mp_facts(items, bc_index, conn, period):
    """Заказы/выкуп/остатки площадок по тем штрихкодам, что удалось связать."""
    bc2sku = defaultdict(list)
    for bc, e in bc_index.items():
        for ln in e["links"]:
            if ln.get("from_db") and ln.get("sku"):
                try:
                    bc2sku[bc].append((int(ln["cabinet"]), int(ln["sku"]), ln["mp"]))
                except Exception:
                    continue
    if not bc2sku:
        return
    sku2item = {}
    for it in items.values():
        for bc in it["barcodes"]:
            for cab, sku, mk in bc2sku.get(bc, []):
                sku2item[(cab, sku)] = (it, mk)
    if not sku2item:
        return
    d_from = (period[0] + "-01") if period else "2000-01-01"
    d_to = (period[1] + "-31") if period else "2999-12-31"
    try:
        for r in conn.execute("SELECT cabinet_id, sku, SUM(ordered_units) q, SUM(revenue) rev, SUM(returns_count) ret "
                              "FROM sales WHERE date BETWEEN ? AND ? GROUP BY cabinet_id, sku", (d_from, d_to)):
            hit = sku2item.get((r["cabinet_id"], r["sku"]))
            if hit:
                it, mk = hit
                it["mp"][mk]["orders"] += r["q"] or 0
                it["mp"][mk]["revenue"] += r["rev"] or 0
                it["mp"][mk]["returns"] += r["ret"] or 0
    except Exception:
        pass
    try:
        for r in conn.execute("SELECT cabinet_id, sku, event, SUM(qty) q FROM finance_events "
                              "WHERE date BETWEEN ? AND ? AND event IN ('sale','return','reject_flow') "
                              "GROUP BY cabinet_id, sku, event", (d_from, d_to)):
            hit = sku2item.get((r["cabinet_id"], r["sku"]))
            if not hit:
                continue
            it, mk = hit
            q = abs(r["q"] or 0)
            if r["event"] == "sale":
                it["mp"][mk]["buyout"] += q
            elif r["event"] == "return":
                it["mp"][mk]["buyout"] -= q
            else:
                it["mp"][mk]["returns"] += q
    except Exception:
        pass
    try:
        for r in conn.execute("SELECT cabinet_id, sku, SUM(quantity) q FROM stocks GROUP BY cabinet_id, sku"):
            hit = sku2item.get((r["cabinet_id"], r["sku"]))
            if hit:
                it, mk = hit
                it["mp"][mk]["stock"] += r["q"] or 0
    except Exception:
        pass


def _finalize(it):
    free = {k: round(v, 2) for k, v in it["free"].items()}
    qty = {k: round(v, 2) for k, v in it["qty"].items()}
    mp = {}
    for mk, v in it["mp"].items():
        orders, buyout = v["orders"], v["buyout"]
        mp[mk] = {**{k: round(x, 2) for k, x in v.items()},
                  "buyout_pct": round(100.0 * buyout / orders, 1) if orders > 0 else None}
    brands = sorted(it["brands"])
    if not brands:
        # бренд из кабинета площадки, если товар уже не лежит на складах 1С
        cab2brand = {"monill": "monill", "detsky_boom": "boom_club", "vioteks": "viotex",
                     "wb_1": "monill", "wb_2": "boom_club", "wb_3": "viotex", "ym_1": "monill",
                     "2321984": "monill", "331444": "boom_club", "2262664": "viotex",
                     "900001": "monill", "900002": "boom_club", "900003": "viotex", "910001": "monill"}
        guess = {cab2brand[l["cabinet"]] for l in it["links"] if l.get("cabinet") in cab2brand}
        if len(guess) == 1:
            brands = sorted(guess)
    return {
        "model": it["model"], "color": it["color"], "size": it["size"], "type": it["type"],
        "category": it.get("category") or "apparel",
        "barcode": sorted(it["barcodes"])[0] if it["barcodes"] else "",
        "barcodes": sorted(it["barcodes"]),
        "brand": brands[0] if len(brands) == 1 else ("mixed" if brands else ""),
        "brands": brands, "channels": sorted(it["channels"]),
        "free": free, "qty": qty,
        "free_selling": free.get("selling", 0.0), "free_donor": free.get("donor", 0.0),
        "free_gp": free.get("gp", 0.0), "free_minsk": free.get("minsk", 0.0),
        "free_total": round(it["free_total"], 2), "qty_total": round(it["qty_total"], 2),
        "reserved": round(it["qty_total"] - it["free_total"], 2),
        "sales_qty": round(it["sales_qty"], 2), "sales_amount": round(it["sales_amount"], 2),
        "sales_months": {k: {"qty": round(v["qty"], 2), "amount": round(v["amount"], 2)} for k, v in sorted(it["sales_months"].items())},
        "mp": mp, "links": it["links"][:12],
        "on_marketplaces": sorted({l["mp"] for l in it["links"]}),
        "flags": sorted(it["flags"]), "match_source": sorted(x for x in it["match_source"] if x),
        "warehouses": {k: round(v, 2) for k, v in it["warehouses"].items()},
        "nomenclatures": sorted(it["nomenclatures"])[:4],
    }


# ---------------------------------------------------------------- план пошива

def month_days(m: str) -> int:
    y, mm = int(m[:4]), int(m[5:7])
    nxt = dt.date(y + (mm == 12), (mm % 12) + 1, 1)
    return (nxt - dt.date(y, mm, 1)).days


def plan_rows(rows, months, target_days=30, horizon_days=None, include_donor=True,
              include_gp=False, min_speed=0.0):
    """Расчёт потребности. Никакой подгонки: скорость = факт продаж / дни периода."""
    months = sorted(months or [])
    if not months:
        days = 30
    else:
        days = 0
        today = dt.date.today()
        for m in months:
            d = month_days(m)
            y, mm = int(m[:4]), int(m[5:7])
            if y == today.year and mm == today.month:
                d = min(d, today.day)          # текущий месяц неполный
            days += d
        days = max(days, 1)
    if horizon_days:
        days = int(horizon_days)
    out = []
    for r in rows:
        speed = r["sales_qty"] / days if days else 0.0
        if speed < min_speed:
            continue
        avail = r["free_selling"]
        if include_donor:
            avail += r["free_donor"] + r["free_minsk"]
        if include_gp:
            avail += r["free_gp"]
        cover = (avail / speed) if speed > 0 else None
        need = max(0.0, speed * target_days - avail)
        out.append({**r,
                    "speed_day": round(speed, 3),
                    "available": round(avail, 2),
                    "cover_days": round(cover, 1) if cover is not None else None,
                    "need": int(math.ceil(need)),
                    "need_raw": round(need, 2),
                    "status": ("stop" if speed == 0 else
                               "critical" if (cover is not None and cover < 7) else
                               "low" if (cover is not None and cover < target_days * 0.5) else
                               "ok" if (cover is not None and cover <= target_days * 1.5) else "over")})
    out.sort(key=lambda r: (-r["need"], -r["sales_qty"]))
    return {"rows": out, "days": days, "target_days": target_days,
            "include_donor": include_donor, "include_gp": include_gp}


def rollup(rows, level="model"):
    """Свёртка модель → цвет → размер для дерева."""
    groups = defaultdict(lambda: {"sales_qty": 0.0, "sales_amount": 0.0, "free_selling": 0.0,
                                  "free_donor": 0.0, "free_gp": 0.0, "free_minsk": 0.0,
                                  "free_total": 0.0, "need": 0.0, "available": 0.0,
                                  "colors": set(), "sizes": set(), "brands": set(), "flags": set(),
                                  "mp_orders": 0.0, "mp_buyout": 0.0, "mp_stock": 0.0, "n": 0})
    for r in rows:
        key = r["model"] if level == "model" else (r["model"], r["color"])
        g = groups[key]
        for f in ("sales_qty", "sales_amount", "free_selling", "free_donor", "free_gp",
                  "free_minsk", "free_total", "need", "available"):
            g[f] += r.get(f, 0) or 0
        g["colors"].add(r["color"])
        g["sizes"].add(r["size"])
        if r["brand"]:
            g["brands"].add(r["brand"])
        g["flags"].update(r["flags"])
        for mk, v in (r.get("mp") or {}).items():
            g["mp_orders"] += v.get("orders") or 0
            g["mp_buyout"] += v.get("buyout") or 0
            g["mp_stock"] += v.get("stock") or 0
        g["n"] += 1
    out = []
    for key, g in groups.items():
        model, color = (key, "") if level == "model" else key
        speed = g.get("speed_day", 0)
        out.append({"model": model, "color": color,
                    **{f: round(g[f], 2) for f in ("sales_qty", "sales_amount", "free_selling", "free_donor",
                                                   "free_gp", "free_minsk", "free_total", "available")},
                    "need": int(math.ceil(g["need"])),
                    "colors": len(g["colors"]), "sizes": len(g["sizes"]), "sku": g["n"],
                    "brands": sorted(g["brands"]), "flags": sorted(g["flags"]),
                    "mp_orders": round(g["mp_orders"], 2), "mp_buyout": round(g["mp_buyout"], 2),
                    "mp_stock": round(g["mp_stock"], 2),
                    "mp_buyout_pct": round(100.0 * g["mp_buyout"] / g["mp_orders"], 1) if g["mp_orders"] > 0 else None})
    out.sort(key=lambda r: (-r["need"], -r["sales_qty"]))
    return out


# ---------------------------------------------------------------- справочник качества

def build_state(conn=None, root=None, period=None):
    files = scan_inbox(root)
    catalogs = load_catalogs()
    bc_index = build_barcode_index(catalogs, conn)
    agg = aggregate(files["stock"], files["sales"], bc_index, conn, period)
    return {"files": files, "catalogs": catalogs, "bc_index": bc_index, "agg": agg}
