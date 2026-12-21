# -*- coding: utf-8 -*-
"""MVD · отгрузка ФБО.

Один инструмент в каждом кабинете: выбираем кабинет по площадке, период (календарь),
галки «делить кратно 5» и «оставить на ФБС не меньше N» — получаем список размерных строк
(модель + цвет + РАЗМЕР = отдельная позиция) с количеством «отвезти» и остатком на ФБС.

Откуда данные:
  · заказы/выкупы/остатки за период — TrueStats `/reporting/main/products/sizes` (ts_sizes);
  · НАШИ штрихкоды и фактические остатки ФБО/ФБС — кабинет Ozon `/v3/product/info/list`;
  · разбивка по складам и подсказка «куда везти» — кабинет Ozon `/v1/analytics/stocks`.

Логика количества (как в постановке пользователя, пример Ивет/Фуме/48):
    период 14 дней: заказы 100, выкуп 20, ФБО 3, ФБС 23
    берём базу (по умолчанию ЗАКАЗЫ — «всегда везём по заказам, чтобы был остаток на заказ»),
    считаем темп в день, потребность на горизонт, минус то, что уже на ФБО,
    дефицит округляем вниз до 5 (если галка), режем по остатку ФБС с учётом минимума.
Всё это видно в колонках — расчёт не чёрный ящик.
"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mvdlog as LOG                       # noqa: E402
import xlsx                                # noqa: E402
from db import connect, to_num             # noqa: E402

BASE_DAYS = 1                              # на случай нулевого периода
GRADE_RANK = {"DEFICIT": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "EXCESS": 4}



# ══ кабинеты: одно имя для TS, ключей и выгрузки ═══════════════════════════
def ozon_link() -> dict:
    """TS-account ↔ ключ кабинета (из известного соответствия в cards.OZON_CABINETS)."""
    import cards as CD
    return {str(acc): {"slug": slug, "client_id": str(cid), "brand": brand}
            for slug, cid, acc, brand in CD.OZON_CABINETS}


def cab_list(conn, mp="Ozon", cab="") -> list:
    """Мультивыбор кабинета: «Monill Ozon,Boom Club Ozon» → канонические label по отдельности."""
    parts = [x.strip() for x in str(cab or "").split(",") if x.strip()]
    if not parts:
        # «все кабинеты площадки» = реально все, а не «самый большой»: иначе выбор
        # пустого кабинета тихонько превращается в один кабинет
        rows = [r["label"] for r in conn.execute(
            "SELECT label FROM cab_registry WHERE marketplace=? ORDER BY label", (mp,))]
        return rows or [canon_cab(conn, mp, "")]
    out = []
    for x in parts:
        lab = canon_cab(conn, mp, x)
        if lab and lab not in out:
            out.append(lab)
    return out


def canon_cab(conn, mp="Ozon", cab="") -> str:
    """Каноническое имя кабинета = label из cab_registry («Monill Ozon»): им размечены
    строки ts_sizes, его же пишем в cab_products. Пусто → самый крупный кабинет площадки."""
    c = (cab or "").strip()
    rows = [dict(r) for r in conn.execute(
        "SELECT label, ts_name, brand, account_id FROM cab_registry WHERE marketplace=?", (mp,)).fetchall()]
    if not c:
        r = conn.execute("SELECT cab, COUNT(*) n FROM ts_sizes WHERE mp=? AND cab<>'' "
                         "GROUP BY cab ORDER BY n DESC LIMIT 1", (mp,)).fetchone()
        if r:
            return r["cab"]
        return rows[0]["label"] if rows else ""
    want = c.lower()
    for key in ("label", "ts_name", "brand"):
        for r in rows:
            if str(r[key] or "").strip().lower() == want:
                return r["label"]
    for r in rows:                                   # «monill»/«10314»/«2321984»/id ключа
        if want in str(r["label"] or "").lower() or want in str(r["ts_name"] or "").lower() \
           or want in str(r["brand"] or "").lower() or want == str(r["account_id"] or ""):
            return r["label"]
    for acc, v in ozon_link().items():                # client_id кабинета → TS-аккаунт → label
        if want in (str(v["client_id"]), str(v["slug"]), str(v["brand"]).lower()):
            for r in rows:
                if str(r["account_id"] or "") == acc:
                    return r["label"]
    return c


def key_for(conn, mp="Ozon", cab=""):
    """Полный ключ кабинета площадки (внутренний ход). Ищем по TS-аккаунту реестра."""
    import keys as KY
    label = canon_cab(conn, mp, cab)
    rec_reg = conn.execute("SELECT account_id FROM cab_registry WHERE marketplace=? AND label=?",
                           (mp, label)).fetchone()
    ts_acc = str(rec_reg["account_id"]) if rec_reg else ""
    cid = ozon_link().get(ts_acc, {}).get("client_id") or ""
    rows = KY.active_keys(conn, mp)
    for r in rows:
        if cid and str(r.get("client_id")) == str(cid):
            return r, label
    # ВАЖНО: чужой ключ подставлять нельзя. Раньше здесь был возврат rows[0] «на крайний
    # случай» — из-за него данные кабинета Boom Club записались под именем VV Viola Ozon
    # (у VV Viola своего ключа в dop/.env нет). Одинаковые SKU/product_id у двух кабинетов
    # невозможны, поэтому такая подмена тихо удваивала позиции в витринах.
    # Второй шанс — точное совпадение бренда/имени кабинета с ключом (без «первого попавшегося»).
    brand = ""
    if rec_reg:
        rr = conn.execute("SELECT brand FROM cab_registry WHERE marketplace=? AND label=?",
                          (mp, label)).fetchone()
        brand = str(rr["brand"] or "").strip().lower() if rr else ""
    if brand:
        for r in rows:
            lab = str(r.get("label") or "").strip().lower()
            slug = str(r.get("slug") or "").strip().lower()
            if lab and (lab == brand or brand in lab or lab in brand or slug == brand):
                return r, label
    return None, label


def audit_cabinets(conn) -> dict:
    """Проверка целостности кабинетов: не задвоены ли данные и у всех ли есть ключ.

    Признак беды: два кабинета с ОДИНАКОВЫМ набором SKU/product_id. У Ozon SKU глобально
    уникален, поэтому такое возможно только если данные одного кабинета записаны под
    именем другого (раньше так было: чужой ключ подставлялся «на крайний случай»).
    """
    import keys as KY
    out = {"duplicates": [], "no_key": [], "ok": True}
    sets = {}
    for r in conn.execute("SELECT mp, cab, sku FROM cab_products"):
        sets.setdefault((r["mp"], r["cab"]), set()).add(str(r["sku"]))
    names = sorted(sets)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if a[0] != b[0] or not sets[a] or not sets[b]:
                continue
            inter = len(sets[a] & sets[b])
            if inter >= 0.9 * min(len(sets[a]), len(sets[b])):
                out["duplicates"].append({"mp": a[0], "a": a[1], "b": b[1], "common": inter,
                                          "hint": "одинаковые SKU у двух кабинетов невозможны — "
                                                  "данные одного записаны под именем другого"})
    keyed = {str(r.get("client_id") or "") for r in KY.active_keys(conn, "Ozon")}
    for r in conn.execute("SELECT label, account_id FROM cab_registry WHERE marketplace='Ozon'"):
        cid = ozon_link().get(str(r["account_id"]), {}).get("client_id") or ""
        if not cid or cid not in keyed:
            out["no_key"].append({"cab": r["label"], "account_id": r["account_id"],
                                  "hint": "нет Client-Id/Api-Key этого кабинета — данные из кабинета "
                                          "не качаются (данные TrueStats по нему есть)"})
    out["ok"] = not out["duplicates"]
    return out


def cab_for(conn, mp: str = "Ozon", cab: str = "") -> dict | None:
    """Совместимость со старым зовом: запись ключа по кабинету."""
    return key_for(conn, mp, cab)[0]


def _ozon(client_id, api_key, path, body, tries=4, conn=None):
    import cards as CD
    import db as _D
    import oauth as OV
    hdr = OV.headers(conn or _D.connect(), client_id, api_key)
    last = None
    for a in range(tries):
        code, b = CD._http(CD.OZON_URL + path, hdr, body)
        if code in (429, 500, 502, 503, 504):      # 500 у Ozon бывает на ровном месте
            last = f"HTTP {code} на {path}"
            time.sleep(3 + 3 * a)
            continue
        return code, b
    return 429, {"message": last or "429"}


def pull_cabinet(conn, mp="Ozon", cab="", limit=4000, with_stocks=True, sleep=1.25,
                 with_products=True) -> dict:
    """Тянем из кабинета Ozon штрихкоды/остатки и разбивку по складам для тех SKU,
    которые есть в ts_sizes (то есть по которым вообще думаем везти)."""
    # выбрано несколько кабинетов — качаем каждый своим ключом и обновляем базу знаний
    if "," in str(cab or ""):
        res = {"ok": True, "cab": cab, "keys": [], "errors": [], "products": 0, "stocks": 0,
               "skus": 0}
        for one in [x.strip() for x in str(cab).split(",") if x.strip()]:
            r = pull_cabinet(conn, mp, one, limit=limit, with_stocks=with_stocks,
                             sleep=sleep, with_products=with_products)
            res["keys"].append({"cab": r.get("cab"), "products": r.get("products"),
                                "stocks": r.get("stocks"), "error": r.get("error")})
            for k in ("products", "stocks", "skus"):
                res[k] += r.get(k) or 0
            res["errors"] += r.get("errors") or []
        try:
            import kb as KB
            KB.harvest(conn)
        except Exception:                                          # noqa: BLE001
            pass
        return res
    rec, label = key_for(conn, mp, cab)
    if not rec:
        return {"ok": False, "error": f"нет ключа кабинета {mp}"
                                      + (f" «{label}»" if label else "")
                                      + ". Чужой ключ не подставляем: добавьте Client-Id и Api-Key "
                                        "этого кабинета в dop/.env (OZON_<ИМЯ>_API_KEY) или на странице «Настройки»."}
    if str(rec.get("marketplace")) != "Ozon":
        return {"ok": False, "error": "пока умеем читать остатки и штрихкоды из кабинета только Ozon"}
    # только артикулы своей площадки: WB-номера в кабинет Ozon слать бессмысленно
    cu = conn.execute("SELECT DISTINCT article FROM ts_sizes WHERE mp=? AND article<>'' LIMIT ?",
                      (mp, int(limit)))
    skus = [str(r["article"]) for r in cu if r["article"]]
    if not skus:
        return {"ok": False, "error": f"в ts_sizes нет артикулов {mp} — сначала выгрузите размеры"}
    now = datetime.now().isoformat(timespec="seconds")
    out = {"ok": True, "cab": label, "skus": len(skus), "products": 0, "stocks": 0, "errors": []}
    for i in (range(0, len(skus), 100) if with_products else []):
        batch = [int(s) if str(s).isdigit() else s for s in skus[i:i + 100]]
        ints = [x for x in batch if isinstance(x, int)]
        offs = [x for x in batch if not isinstance(x, int)]
        body = ({"sku": ints} if ints and not offs else
                {"offer_id": offs} if offs and not ints else
                {"sku": ints or [0]})
        code, b = _ozon(rec.get("client_id"), rec.get("api_key"), "/v3/product/info/list", body)
        if code != 200:
            out["errors"].append(f"product/info/list: HTTP {code} {str(b.get('message'))[:90]}")
            LOG.warn("fbo", f"Ozon product/info/list HTTP {code}", cab=label, batch=i // 100)
            continue
        for it in b.get("items") or []:
            st = {s.get("source"): s for s in ((it.get("stocks") or {}).get("stocks") or [])}
            conn.execute("""INSERT INTO cab_products(mp,cab,sku,product_id,offer_id,model_id,name,barcode,
                            barcodes,fbo,fbo_reserved,fbs,is_archive,sizes,pulled_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(mp,cab,sku) DO UPDATE SET product_id=excluded.product_id,
                            offer_id=excluded.offer_id, model_id=excluded.model_id, name=excluded.name,
                            barcode=excluded.barcode, barcodes=excluded.barcodes, fbo=excluded.fbo,
                            fbo_reserved=excluded.fbo_reserved, fbs=excluded.fbs,
                            is_archive=excluded.is_archive, pulled_at=excluded.pulled_at""",
                         [mp, label, str(it.get("sku") or ""), str(it.get("id") or ""),
                          str(it.get("offer_id") or ""), str((it.get("model_info") or {}).get("model_id") or ""),
                          str(it.get("name") or "")[:180],
                          str((it.get("barcodes") or [""])[0] or ""),
                          ",".join(str(x) for x in (it.get("barcodes") or []) if x),
                          to_num((st.get("fbo") or {}).get("present")), to_num((st.get("fbo") or {}).get("reserved")),
                          to_num((st.get("fbs") or {}).get("present")),
                          1 if (it.get("is_archive") or it.get("is_discounted")) else 0,
                          json.dumps(it.get("sizes") or [], ensure_ascii=False), now])
            out["products"] += 1
        conn.commit()
        LOG.info("fbo", f"кабинет {label}: карточек {out['products']}/{len(skus)}")
        if with_stocks and i + 100 <= len(skus):
            time.sleep(sleep)
    if with_stocks:
        for i in range(0, len(skus), 100):
            batch = [int(s) if str(s).isdigit() else 0 for s in skus[i:i + 100]]
            batch = [x for x in batch if x]
            if not batch:
                continue
            code, b = _ozon(rec.get("client_id"), rec.get("api_key"), "/v1/analytics/stocks",
                            {"skus": batch, "dimension": ["warehouse"], "limit": 1000, "offset": 0})
            if code != 200:
                out["errors"].append(f"analytics/stocks: HTTP {code} {str(b.get('message'))[:90]}")
                LOG.warn("fbo", f"Ozon analytics/stocks HTTP {code} — пропускаю пачку", cab=label, batch=i // 100)
                continue
            for it in b.get("items") or []:
                conn.execute("""INSERT INTO cab_wh_stock(mp,cab,sku,warehouse_id,warehouse_name,cluster,
                                available,in_transit,grade,days_no_sales,ads,pulled_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                                ON CONFLICT(mp,cab,sku,warehouse_id) DO UPDATE SET
                                warehouse_name=excluded.warehouse_name, cluster=excluded.cluster,
                                available=excluded.available, in_transit=excluded.in_transit,
                                grade=excluded.grade, days_no_sales=excluded.days_no_sales,
                                ads=excluded.ads, pulled_at=excluded.pulled_at""",
                             [mp, label, str(it.get("sku") or ""), str(it.get("warehouse_id") or ""),
                              str(it.get("warehouse_name") or ""), str(it.get("cluster_name") or ""),
                              to_num(it.get("available_stock_count")), to_num(it.get("transit_stock_count")),
                              str(it.get("turnover_grade") or ""), to_num(it.get("days_without_sales")),
                              to_num(it.get("ads")), now])
                out["stocks"] += 1
            conn.commit()
            LOG.info("fbo", f"кабинет {label}: складских строк {out['stocks']}")
            time.sleep(sleep)
    conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('fbo_cab_run',?)", (now,))
    if with_products and not out["products"]:
        out["ok"] = False
        out["error"] = "кабинет не вернул ни одной карточки (ключи/права?)"
    return out


def cabinet_age(conn, mp="Ozon", cab="") -> str:
    cab = canon_cab(conn, mp, cab)
    r = conn.execute("SELECT MAX(pulled_at) p, COUNT(*) n FROM cab_products WHERE mp=? AND (?='' OR cab=?)",
                     (mp, cab or "", cab or "")).fetchone()
    if not r["n"]:
        return ""
    return f"{r['n']} карточек · {str(r['p'])[:16]}"


# ══ расчет поставки ════════════════════════════════════════════════════════
def _floor_step(v, step):
    if step and step > 1:
        return int(math.floor(v / step) * step)
    return int(round(v))


def plan(conn, mp="Ozon", cab="", frm=None, to=None, horizon=None, basis="orders",
         div5=True, step=5, keep_fbs=True, keep_min=5, search="", limit=2000,
         only_deficit=True, cover_current=True) -> dict:
    """Размерные строки → сколько везти. Возвращает rows + totals + мета (окно, источники)."""
    to = to or (date.today() - timedelta(days=1)).isoformat()
    frm = frm or (date.fromisoformat(to) - timedelta(days=6)).isoformat()
    days = max(BASE_DAYS, (date.fromisoformat(to) - date.fromisoformat(frm)).days + 1)
    cabs = cab_list(conn, mp, cab)
    cab = cabs[0] if len(cabs) == 1 else ""            # один кабинет = одна поставка
    hz = int(horizon or days)
    step = int(step) if div5 else 0

    import sizes as SZ
    pw = SZ.pick_window(conn, mp, frm, to)          # период → реальное окно в базе
    if not pw["frm"]:
        near = pw.get("nearest")
        return {"rows": [], "empty": True, "window": [frm, to], "window_asked": [frm, to],
                "why": (f"нет размерных данных за {frm}…{to}" +
                        (f": ближайшее окно в базе {near[0]}…{near[1]}" if near else "") +
                        " — нажмите «Размеры из TS», чтобы докачать период"),
                "cab": cab}
    w = {"frm": pw["frm"], "to_d": pw["to"]}
    frm, to = pw["frm"], pw["to"]
    days = max(BASE_DAYS, (date.fromisoformat(to) - date.fromisoformat(frm)).days + 1)
    args = [mp, w["frm"], w["to_d"]]
    sql = """SELECT z.*, p.vendor_code, p.name, p.brand, p.category, p.marketplace, p.account_id,
                    c.offer_id, c.barcode AS cab_barcode, c.barcodes AS cab_barcodes, c.model_id,
                    c.fbo AS cab_fbo, c.fbo_reserved, c.fbs AS cab_fbs, c.name AS cab_name,
                    c.is_archive
             FROM ts_sizes z
             LEFT JOIN ts_products p ON p.article = z.nm_id
             LEFT JOIN cab_products c ON c.mp = z.mp AND c.sku = z.article AND c.cab = z.cab
             WHERE z.mp=? AND z.frm=? AND z.to_d=?"""
    if cabs:                                        # мультивыбор: IN по каноническим именам
        sql += " AND z.cab IN (" + ",".join("?" * len(cabs)) + ")"
        args += cabs
    if search:
        sql += " AND COALESCE(p.vendor_code, c.offer_id, z.nm_id) LIKE ?"
        args.append(f"%{search}%")
    sql += " ORDER BY COALESCE(p.vendor_code, z.nm_id), z.size LIMIT ?"
    args.append(int(limit))

    # Склейка по SKU размера: у одной размерной строки один штрихкод, значит и одна строка
    # в поставке. Если TS показал её дважды (несколько карточек/аккаунтов) — берём максимум,
    # а не сумму: остатки одной и той же позиции складывать нельзя.
    agg, skipped = {}, {"no_fbs": 0, "covered": 0, "merged": 0, "zero_rate": 0, "below_step": 0}
    for r in conn.execute(sql, args):
        orders, sales = to_num(r["ordersCount"]) or 0, to_num(r["salesCount"]) or 0
        ts_fbo, ts_fbs = to_num(r["stockBalanceInWh"]) or 0, to_num(r["fbsStockBalance"]) or 0
        cab_fbo_raw, cab_fbs_raw = to_num(r["cab_fbo"]), to_num(r["cab_fbs"])
        reserved = to_num(r["fbo_reserved"]) or 0
        fbo = max(0, int(cab_fbo_raw - reserved)) if cab_fbo_raw is not None else int(ts_fbo)
        fbs = max(int(cab_fbs_raw or 0), int(ts_fbs or 0))
        vc = str(r["offer_id"] or r["vendor_code"] or r["nm_id"] or "").strip()
        parts = vc.split("/")
        ts_bc, cab_bc = str(r["barcode"] or ""), str(r["cab_barcode"] or "")
        # третий источник — база знаний по GTIN: служебный номер Ozon из TS баркодом не считается
        kb_bc = ""
        for cand in (r["article"], r["nm_id"], r["offer_id"], r["vendor_code"]):
            if cand:
                lst = _kb_gtins(conn, mp, str(cand))
                if lst:
                    kb_bc = lst[0]
                    break
        key = str(r["article"] or "") or f'{vc}|{r["size"]}'
        d = agg.get(key)
        if d:
            skipped["merged"] += 1
            d["orders"] = max(d["orders"], orders); d["sales"] = max(d["sales"], sales)
            d["fbo"] = max(d["fbo"], fbo); d["fbs"] = max(d["fbs"], fbs)
            d["in_way"] = max(d["in_way"], to_num(r["stockBalanceInWayToClient"]) or 0)
            d["in_way_back"] = max(d.get("in_way_back") or 0,
                                   to_num(r["stockBalanceInWayFromClient"]) or 0)
            d["realisation"] = max(d["realisation"] or 0, to_num(r["realisation"]) or 0)
            d["profit"] = max(d["profit"] or 0, to_num(r["profit"]) or 0)
            d["nm_ids"].add(str(r["nm_id"] or ""))
            continue
        agg[key] = {
            "size_sku": str(r["article"] or ""), "nm_ids": {str(r["nm_id"] or "")},
            "article": str(r["nm_id"] or ""), "vendor_code": vc, "offer_id": str(r["offer_id"] or ""),
            "model": (parts[0].strip() if parts and parts[0].strip() else "—"),
            "color": (parts[1].strip() if len(parts) > 1 and parts[1].strip() else "—"),
            "size": str(r["size"] or "").strip(), "brand": r["brand"] or "", "category": r["category"] or "",
            "cab": r["cab"] or "", "ts_account": str(r["ts_account"] or ""),
            "orders": orders, "sales": sales,
            "realisation": to_num(r["realisation"]), "profit": to_num(r["profit"]),
            "fbo": fbo, "fbs": fbs, "in_way": to_num(r["stockBalanceInWayToClient"]) or 0,
            "in_way_back": to_num(r["stockBalanceInWayFromClient"]) or 0,
            "barcode": cab_bc or kb_bc or (ts_bc if len(ts_bc) >= 13 else ""),
            "barcode_ts": ts_bc, "barcode_cab": cab_bc, "barcode_kb": kb_bc,
            "barcode_src": ("кабинет" if cab_bc else "база знаний" if kb_bc else
                            ("TrueStats" if len(ts_bc) >= 13 else
                             "нет GTIN" if ts_bc else "нет")),
            "barcode_match": ("same" if cab_bc and cab_bc == ts_bc else
                              "diff" if cab_bc and ts_bc else "cab_only" if cab_bc else "ts_only"),
            "gtins": _kb_gtins(conn, mp, str(r["article"] or r["nm_id"] or "")),
            "model_id": str(r["model_id"] or ""), "wh": "", "wh_grade": "", "wh_cluster": "", "wh_list": [],
        }

    rows = []
    for d in agg.values():
        # ── % выкупа СНАЧАЛА: из «в пути к клиенту» выкупят только часть ──────────
        bo = (d["sales"] / d["orders"]) if d["orders"] else 0.0
        d["buyout_pct"] = round(bo * 100, 1) if d["orders"] else None
        in_way_to = int(d["in_way"])
        # то, что уехало к покупателям: выкупят ≈ bo — эти штуки назад на ФБО не вернутся;
        # остальное доедет обратно и снова будет в продаже ФБО
        d["in_way_gone"] = int(round(in_way_to * bo))
        d["in_way_from"] = int(round(d.get("in_way_back") or 0))   # возвраты уже едут к нам
        d["in_way_back"] = d["in_way_from"] + (in_way_to - d["in_way_gone"])
        base = d["sales"] if basis == "sales" else d["orders"]
        rate = base / days
        need = rate * hz
        # покрытие горизонта: склад + то, что физически вернётся на склад
        covered = (d["fbo"] + d["in_way_back"]) if cover_current else d["fbo"]
        deficit = max(0.0, need - covered)
        # сколько вообще можно снять с ФБС, не сломи минимум
        cap = (int(d["fbs"]) - int(keep_min)) if (keep_fbs and d["fbs"] > keep_min) \
            else (0 if keep_fbs else int(d["fbs"]))
        cap = max(0, cap)
        # кратность применяем ПОСЛЕ всех ограничений: иначе «везём 18» при пачках по 5
        ship = _floor_step(min(deficit, cap), step) if deficit > 0 else 0
        d["rate_day"] = round(rate, 2)
        d["need"] = int(round(need))
        d["covered"] = int(covered)
        d["deficit"] = int(round(deficit))
        d["cap_fbs"] = cap
        d["ship_raw"] = int(round(min(deficit, cap)))
        d["ship"] = int(ship)
        d["remain_fbs"] = int(d["fbs"] - ship)
        d["stock_total"] = int(d["fbo"] + d["fbs"])
        weekly = rate * 7
        d["weeks_cover"] = round(covered / weekly, 1) if weekly > 0 else None
        d["nm_id"] = " / ".join(sorted(x for x in d["nm_ids"] if x))
        d.pop("nm_ids", None)
        d["trace"] = (f"нужно {d['need']} (темп {d['rate_day']}/дн × {hz} дн) − ФБО {d['fbo']}"
                      + (f" − вернётся {d['in_way_back']} «в пути» {in_way_to} минус выкуп "
                         f"{d['buyout_pct'] if d['buyout_pct'] is not None else '—'}% = "
                         f"{in_way_to - d['in_way_gone']}"
                         + (f" + возвраты {d['in_way_from']}" if d["in_way_from"] else "")
                         if cover_current else "")
                      + f" = дефицит {d['deficit']}"
                      + (f"; с ФБС можно {cap} (остаток {int(d['fbs'])} − минимум {int(keep_min)})" if keep_fbs
                         else f"; ФБС {int(d['fbs'])} без минимума")
                      + (f", кратно {step} → {ship}" if step else f" → {ship}")
                      + f", на ФБС останется {d['remain_fbs']}")
        if only_deficit and ship <= 0:
            if deficit <= 0:
                skipped["covered"] += 1
            elif cap <= 0:
                skipped["no_fbs"] += 1
            elif step and d["ship_raw"] < step:
                skipped["below_step"] += 1          # 3 штуки в пачку по 5 не повезём
            else:
                skipped["no_fbs"] += 1
            continue
        if rate <= 0:
            skipped["zero_rate"] += 1
        rows.append(d)
    _attach_warehouses(conn, rows, mp, ", ".join(cabs))
    rows.sort(key=lambda x: (-x["ship"], x["model"], x["color"], _size_key(x["size"])))
    tot = {"positions": len(rows), "units": sum(r["ship"] for r in rows),
           "raw_units": sum(r["ship_raw"] for r in rows),
           "in_way_to": sum(r["in_way"] for r in rows),
           "in_way_back": sum(r["in_way_back"] for r in rows),
           "below_step_units": sum(max(0, r["ship_raw"] - r["ship"]) for r in rows),
           "fbo_total": sum(r["fbo"] for r in rows), "fbs_total": sum(r["fbs"] for r in rows),
           "orders": sum(r["orders"] for r in rows), "sales": sum(r["sales"] for r in rows),
           "realisation": sum(r["realisation"] or 0 for r in rows),
           "profit": sum(r["profit"] or 0 for r in rows),
           "no_barcode": sum(1 for r in rows if not r["barcode"]),
           "barcodes_diff": sum(1 for r in rows if r["barcode_match"] == "diff")}
    return {"rows": rows, "totals": tot, "window": [w["frm"], w["to_d"]], "days": days,
            "window_asked": pw["asked"], "window_exact": pw["exact"], "window_covers": pw["covers"],
            "window_cover_days": pw["cover_days"],
            "horizon": hz, "basis": basis, "step": step, "keep_fbs": keep_fbs,
            "keep_min": keep_min, "div5": bool(div5), "cover_current": cover_current,
            "skipped": skipped, "cab": ", ".join(cabs), "cabs": cabs,
            "cab_age": "; ".join(f"{c}: {cabinet_age(conn, mp, c)}" for c in cabs
                                 if cabinet_age(conn, mp, c)),
            "window_note": ("" if pw["exact"] else
                            f"ровно за {pw['asked'][0]}…{pw['asked'][1]} размеров в базе нет — считаю по окну "
                            f"{w['frm']}…{w['to_d']} ({pw['cover_days']} дн. пересечения). «Размеры из TS» докачает"),
            "note": ("штрихкод берём из кабинета площадки; где кабинета нет — из TS (он помечен). "
                 "Количества везём по " + ("выкупам" if basis == "sales" else "заказам") +
                 (f": округление ВНИЗ до {step} уже после того, как посчитали, сколько можно снять с ФБС "
                  f"(ФБС 23 и минимум 5 → везём 15, остаётся 8)" if step else ", без округления") +
                 ("; на ФБС оставляем не меньше " + str(keep_min) if keep_fbs else "; остаток на ФБС не ограничиваем") +
                 "; «в пути к клиенту» делим по % выкупа: выкупленное на склад не вернётся, "
                 "остальное считается как скоро доступный ФБО-остаток")}


_KB_CACHE = {}


def _kb_gtins(conn, mp, article) -> list:
    """Штрихкоды позиции из базы знаний (кэш на процесс: витрина дергает её на каждую строку)."""
    if not article:
        return []
    key = (mp, str(article))
    if key not in _KB_CACHE:
        try:
            import kb as KB
            _KB_CACHE[key] = KB.gtin_map(conn).get((str(mp or ""), str(article))) or []
        except Exception:                                          # noqa: BLE001
            _KB_CACHE[key] = []
    return _KB_CACHE[key]


def kb_refresh():
    _KB_CACHE.clear()


def _size_key(s):
    try:
        from views import size_key
        return size_key(s or "")
    except Exception:
        return (1, float("inf"), str(s))


def _attach_warehouses(conn, rows, mp, cab):
    """К каждой строке — склады этой модели: самый загруженный и куда советуем везти.

    Совет = склад Ozon с худшим покрытием (turnover_grade DEFICIT/LOW), при равенстве —
    тот, где меньше остатка. Это оценка по данным кабинета, не «рекомендация Ozon»."""
    if not rows:
        return
    skus = list({r["size_sku"] for r in rows if r["size_sku"]})[:900]
    if not skus:
        return
    by = {}
    q = ",".join("?" * len(skus))
    want = [x.strip() for x in str(cab or "").split(",") if x.strip()]
    sql = f"SELECT * FROM cab_wh_stock WHERE mp=? AND sku IN ({q})" + \
          (" AND cab IN (" + ",".join("?" * len(want)) + ")" if want else "")
    for r in conn.execute(sql, [mp] + skus + (want if want else [])):
        by.setdefault(str(r["sku"]), []).append(r)
    for r in rows:
        lst = by.get(r["size_sku"]) or by.get(r["article"]) or []
        if not lst:
            continue
        # ПВЗ — точки выдачи, поставку туда не везут: совет ищем по реальным складам (РФЦ/СК/хаб)
        hubs = [x for x in lst if not str(x["warehouse_name"] or "").upper().startswith("ПВЗ")] or lst
        ranked = sorted(hubs, key=lambda x: (GRADE_RANK.get(str(x["grade"]).upper(), 9),
                                             -(to_num(x["available"]) or 0)))
        r["wh"] = ranked[0]["warehouse_name"] or str(ranked[0]["warehouse_id"])
        r["wh_grade"] = str(ranked[0]["grade"] or "")
        r["wh_cluster"] = str(ranked[0]["cluster"] or "")
        top = sorted(hubs, key=lambda x: -(to_num(x["available"]) or 0))[:6]
        r["wh_list"] = [{"wh": x["warehouse_name"] or x["warehouse_id"],
                         "qty": int(to_num(x["available"]) or 0), "grade": str(x["grade"] or ""),
                         "cluster": str(x["cluster"] or "")} for x in top]


# ══ выгрузка в Excel для склада ════════════════════════════════════════════
HEADERS = ["Артикул", "Баркод", "Количество отвезти", "Останется на ФБС", "Рекомендованный склад",
           "Модель", "Цвет", "Размер", "Заказов", "Выкупов", "% выкупа", "Остаток ФБО", "Остаток ФБС",
           "Темп/день", "Потребность", "Дефицит", "Покрытие, недель", "Источник баркода", "Кабинет",
           "SKU размера", "Артикул карточки (nmId)", "Баркод TrueStats"]


def export_xlsx(conn, params=None) -> bytes:
    p = params or {}
    d = plan(conn, **{k: v for k, v in p.items() if k in
                      ("mp", "cab", "frm", "to", "horizon", "basis", "div5", "step",
                       "keep_fbs", "keep_min", "search", "limit", "only_deficit", "cover_current")})
    rows = d.get("rows") or []
    g = lambda r, k: r.get(k, "")                     # noqa: E731  (строка может прийти без нового поля)
    body = [[g(r, "offer_id") or g(r, "vendor_code"), g(r, "barcode"), g(r, "ship"),
             g(r, "remain_fbs"), g(r, "wh"), g(r, "model"), g(r, "color"), g(r, "size"),
             g(r, "orders"), g(r, "sales"), g(r, "buyout_pct"), g(r, "fbo"), g(r, "fbs"),
             g(r, "rate_day"), g(r, "need"), g(r, "deficit"), g(r, "weeks_cover"),
             g(r, "barcode_src"), g(r, "cab"), g(r, "size_sku"), g(r, "nm_id"), g(r, "barcode_ts")]
            for r in rows]
    t = d.get("totals") or {}
    title = (f"MVD · отгрузка ФБО · {d.get('cab') or ''} · период {d['window'][0]}…{d['window'][1]}"
             f" · везём на {d.get('horizon')} дн · по {'выкупам' if d.get('basis') == 'sales' else 'заказам'}"
             f" · позиций {t.get('positions', 0)} · штук {t.get('units', 0)}")
    return xlsx.build("Отгрузка ФБО", HEADERS, body, title=title,
                      text_cols=(0, 1, 7, 17, 19, 20, 21),
                      wide={0: 26, 1: 16, 2: 12, 3: 14, 4: 22, 17: 14, 18: 16, 19: 14, 20: 18, 21: 16})


CSV_HEADERS = ["Артикул", "Баркод", "Количество отвезти", "Останется на ФБС", "Рекомендованный склад",
               "Модель", "Цвет", "Размер", "Заказов", "Выкупов", "% выкупа", "Остаток ФБО", "Остаток ФБС",
               "В пути к клиенту", "Вернётся на склад", "Темп/день", "Потребность", "Покрытие",
               "Дефицит", "Можно снять с ФБС", "Без кратности", "Покрытие, недель",
               "Как считали", "Источник баркода", "Кабинет", "SKU размера", "Артикул карточки (nmId)",
               "Баркод TrueStats"]


def _csv_cell(v):
    if v is None:
        s = ""
    elif isinstance(v, float):
        s = str(int(v)) if abs(v - round(v)) < 1e-9 else ("%.2f" % v)
    else:
        s = str(v)
    s = s.replace('"', "'").replace("\r", " ").replace("\n", " ")
    return '"' + s.replace(";", ",") + '"'


def export_csv(conn, params=None, sep=";") -> bytes:
    """Выгрузка для склада/1С в CSV: BOM + точка с запятой + всё в кавычках.

    Штрихкод в кавычках — Excel и 1С читают его как текст и не портят в 4,67E+12.
    """
    d = plan(conn, **{k: v for k, v in (params or {}).items() if k in
                      ("mp", "cab", "frm", "to", "horizon", "basis", "div5", "step",
                       "keep_fbs", "keep_min", "search", "limit", "only_deficit", "cover_current")})
    rows = d.get("rows") or []
    body = []
    for r in rows:
        body.append([r.get("offer_id") or r.get("vendor_code"), r.get("barcode"), r.get("ship"),
                     r.get("remain_fbs"), r.get("wh"), r.get("model"), r.get("color"), r.get("size"),
                     r.get("orders"), r.get("sales"), r.get("buyout_pct"), r.get("fbo"), r.get("fbs"),
                     r.get("in_way"), r.get("in_way_back"), r.get("rate_day"), r.get("need"),
                     r.get("covered"), r.get("deficit"), r.get("cap_fbs"), r.get("ship_raw"),
                     r.get("weeks_cover"), r.get("trace"), r.get("barcode_src"), r.get("cab"),
                     r.get("size_sku"), r.get("nm_id"), r.get("barcode_ts")])
    t = d.get("totals") or {}
    head = [f"MVD · отгрузка ФБО · {d.get('cab') or ''} · период {d['window'][0]}…{d['window'][1]}"
            f" · везём на {d.get('horizon')} дн · по "
            f"{'выкупам' if d.get('basis') == 'sales' else 'заказам'}"
            f" · кратно {d.get('step') or 1} · минимум на ФБС {d.get('keep_min')}"
            f" · позиций {t.get('positions', 0)} · штук {t.get('units', 0)}"]
    lines = ["#" + x for x in head] + [sep.join(_csv_cell(x) for x in CSV_HEADERS)]
    lines += [sep.join(_csv_cell(x) for x in row) for row in body]
    return ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")


def summary(conn, mp="Ozon", cab="") -> dict:
    """Короткое состояние для шапки страницы: есть ли данные и откуда они взяты."""
    n_sizes = conn.execute("SELECT COUNT(*) n, MAX(to_d) t FROM ts_sizes WHERE mp=?", (mp,)).fetchone()
    own = conn.execute("SELECT COUNT(*) n FROM ts_warehouses").fetchone()["n"]
    wh = conn.execute("SELECT COUNT(DISTINCT warehouse_name) n FROM cab_wh_stock WHERE mp=?",
                      (mp,)).fetchone()["n"]
    return {"sizes_rows": n_sizes["n"], "sizes_to": n_sizes["t"],
            "cab_age": cabinet_age(conn, mp, cab),
            "warehouses": wh, "warehouses_own": own,
            "wh_src": ("остатки из кабинета Ozon (analytics/stocks)" if wh else "нет данных о складах"),
            "own_src": ("свои склады из TrueStats (warehouse/my/warehouses)" if own else "не качались")}
