# -*- coding: utf-8 -*-
"""MVD · база знаний по штрихкодам (GTIN).

Идея пользователя: «для связки артикулов и прочих взаимосвязей между площадками нужно
использовать именно баркод вида 4… — у нас это официальные GTIN, они едины для любой
площадки, в 1С тоже всё по баркодам».

Значит единственный надёжный ключ позиции = EAN-13 (46….). Название модели — подсказка:
на WB «ИВЕТ-фуме», на Ozon «Ивет/Фуме/58», в ЯМ своё. Один и тот же 4670435926310 —
это одна и та же вещь на всех витринах.

Что делает модуль:
  · собирает kb_sku из всех доступных источников (кабинет Ozon, кабинет WB, TS-размеры,
    карточки TS) — кто этот GTIN на каждой площадке;
  · нормализует модель/цвет/размер (views.split_vendor + model_key) и кладёт в kb_gtin;
  · строит иерархию kb_model: модель → цвета → размеры → площадки;
  · фиксирует спорное в kb_flag (один GTIN = разные модели, невалидная контрольная цифра);
  · умеет сам докачивать карточки WB (content-api /get/cards/list: nmID, vendorCode,
    sizes[].skus[] = GTIN по размеру) — по каждому активному ключу.

Никаких кнопок «собери базу»: harvest() вызывается автоматически после каждой выгрузки
кабинета/размеров и при старте сервера, если базы ещё нет.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mvdlog as LOG                       # noqa: E402
from db import connect, to_num             # noqa: E402

_lock = threading.Lock()
_state = {"running": False, "done": 0, "total": 0, "gtin": 0, "sku": 0, "error": None, "log": []}

GTIN_MIN = 13          # официальные GTIN у нас полные 13-значные
PREFIX = "4"           # российский префикс товарной номенклатуры: «баркода вида 4…»


def _say(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    with _lock:
        _state["log"] = (_state["log"] + [line])[-40:]
        _state["done"] = _state.get("done", 0)
    LOG.info("kb", msg)


def status() -> dict:
    with _lock:
        return {**_state, "log": list(_state["log"][-20:])}


def ean_ok(code: str) -> bool:
    """Контрольная цифра EAN-13: база знаний не должна принимать битый штрихкод."""
    s = re.sub(r"\D", "", str(code or ""))
    if len(s) != 13:
        return False
    d = [int(x) for x in s]
    chk = (10 - sum(d[i] * (3 if i % 2 else 1) for i in range(12)) % 10) % 10
    return chk == d[12]


def norm(code) -> str:
    """Только цифры; пустое и короткое (служебные номера Ozon) в базу знаний не идёт."""
    s = re.sub(r"\D", "", str(code or ""))
    return s if len(s) >= GTIN_MIN else ""


# ══ источники: кто этот GTIN на площадке ═══════════════════════════════════
def _put_sku(conn, gtin, mp, *, cab="", card="", size_art="", chrt="", offer="", vcode="",
             nm="", size="", brand="", subject="", src=""):
    if not gtin or not mp or not (size_art or card):
        return 0
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """INSERT INTO kb_sku(gtin, mp, cab, card_article, size_article, chrt_id, offer_id,
                              vendor_code, nm_id, size, brand, subject, source, is_current, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)
           ON CONFLICT(gtin, mp, size_article) DO UPDATE SET cab=excluded.cab,
             card_article=excluded.card_article, chrt_id=excluded.chrt_id,
             offer_id=excluded.offer_id, vendor_code=excluded.vendor_code, nm_id=excluded.nm_id,
             size=excluded.size, brand=excluded.brand, subject=excluded.subject,
             source=excluded.source, updated_at=excluded.updated_at""",
        [gtin, mp, cab, card or size_art, size_art or card, chrt, offer, vcode, nm, size,
         brand, subject, src, now])
    return 1


def harvest(conn) -> dict:
    """Собираем kb_sku из всего, что уже лежит локально (без единого внешнего запроса)."""
    import views as V
    V.learn_colors(conn)
    out = {"added": 0, "ozon_cab": 0, "wb_cab": 0, "ts_sizes": 0, "ts_products": 0}

    def split(vc):
        model, color, size = V.split_vendor(vc or "")
        return model, color, (size or "")

    # 1) кабинет Ozon: один товар = один размер = один GTIN (offer_id вида «Ивет/Фуме/58»)
    for r in conn.execute("""SELECT c.*, p.vendor_code AS ts_vc FROM cab_products c
                             LEFT JOIN ts_products p ON p.article = c.sku WHERE c.mp='Ozon'"""):
        for bc in ([r["barcode"]] + str(r["barcodes"] or "").split(","))[:1]:
            g = norm(bc)
            if not g:
                continue
            model, color, size = split(r["offer_id"] or r["name"])
            size = size or str(r["offer_id"] or "").split("/")[-1].strip()
            out["added"] += _put_sku(conn, g, "Ozon", cab=r["cab"], card=r["offer_id"] or r["sku"],
                                     size_art=r["sku"], offer=r["offer_id"], nm=r["sku"],
                                     size=size, brand=str(model or ""),
                                     subject=r["name"][:120] if r["name"] else "", src="кабинет Ozon")
            out["ozon_cab"] += 1
    # 2) кабинет WB (если уже качали): nmID + vendorCode + skus по размерам
    for r in conn.execute("""SELECT * FROM cab_products WHERE mp='WB'"""):
        g = norm(r["barcode"])
        if not g:
            continue
        model, color, size = split(r["offer_id"] or r["name"])
        out["added"] += _put_sku(conn, g, "WB", cab=r["cab"], card=str(r["sku"]), nm=str(r["sku"]),
                                 vcode=r["offer_id"], offer=r["offer_id"], size=size,
                                 brand=model, subject=r["name"][:120] if r["name"] else "",
                                 src="кабинет WB")
        out["wb_cab"] += 1
    # 3) TS-размеры: здесь GTIN есть у WB (13 знаков), у Ozon TS пишет служебный номер —
    #    его в базу знаний не пускаем, иначе он подменит настоящий штрихкод
    for r in conn.execute("""SELECT z.*, p.vendor_code AS vc, p.brand AS pbrand, p.name AS pname
                             FROM ts_sizes z
                             LEFT JOIN ts_products p ON p.article = z.nm_id
                             WHERE LENGTH(z.barcode) >= ?""", (GTIN_MIN,)):
        g = norm(r["barcode"])
        if not g:
            continue
        model, color, size = split(r["vc"] or "")
        out["added"] += _put_sku(conn, g, r["mp"] or "", cab=r["cab"], card=str(r["nm_id"] or ""),
                                 size_art=str(r["article"] or ""), nm=str(r["nm_id"] or ""),
                                 vcode=r["vc"] or "", size=r["size"] or size,
                                 brand=r["pbrand"] or "", subject=(r["pname"] or "")[:120],
                                 src="TrueStats размеры")
        out["ts_sizes"] += 1
    # 4) все штрихкоды размерной строки (у WB их бывает несколько на размер)
    for r in conn.execute("""SELECT mp, cab, nm_id, article, size, barcodes FROM ts_sizes
                             WHERE barcodes LIKE '%,%'"""):
        for bc in str(r["barcodes"] or "").split(","):
            g = norm(bc)
            if g:
                out["added"] += _put_sku(conn, g, r["mp"] or "", cab=r["cab"],
                                         card=str(r["nm_id"] or ""), size_art=str(r["article"] or ""),
                                         nm=str(r["nm_id"] or ""), size=r["size"] or "",
                                         src="TrueStats barcodes")
                out["ts_products"] += 1
    conn.commit()
    out.update(build(conn))            # harvest сразу отвечает и сколько получилось GTIN
    return out


# ══ нормализация: один GTIN = одна модель/цвет/размер ══════════════════════
def build(conn) -> dict:
    """kb_sku → kb_gtin → kb_model (иерархия) + флаги спорного."""
    import views as V
    V.learn_colors(conn)
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute("DELETE FROM kb_gtin")
    conn.execute("DELETE FROM kb_model")
    conn.execute("DELETE FROM kb_flag")
    n_g = n_m = n_conf = 0
    # предпочтение источникам: кабинет площадки точнее, чем подпись TS
    SRC_RANK = {"кабинет Ozon": 0, "кабинет WB": 0, "TrueStats размеры": 1, "TrueStats barcodes": 2}
    for g, rows in _group_by_gtin(conn):
        rs = list(rows)
        if not rs:
            continue
        best = sorted(rs, key=lambda r: (SRC_RANK.get(str(r["source"]), 9),
                                         -len(str(r["vendor_code"] or r["offer_id"] or ""))))[0]
        names, colors, sizes, brands = {}, {}, {}, {}
        for r in rs:
            model, color, size = V.split_vendor(r["vendor_code"] or r["offer_id"] or "")
            k = V.model_key(model)
            # «—», «без кода», одна буква — это не имя модели, а отсутствие данных
            if model and k and k not in ("—", "-", "безкода", "безкода", "none") and len(k) > 1:
                names[k] = names.get(k, 0) + 1
            if color:
                colors[str(color).strip().casefold()] = color
            sz = (r["size"] or size or "").strip()
            if sz:
                sizes[sz.casefold()] = sz
            if r["brand"]:
                brands[str(r["brand"]).strip().casefold()] = r["brand"]
        key = max(names, key=lambda k: (names[k], -len(k))) if names else ""
        named = next((str(r["vendor_code"] or r["offer_id"] or "") for r in rs
                      if V.model_key(V.split_vendor(r["vendor_code"] or r["offer_id"] or "")[0])), "")
        model = (named.split("/")[0].split("-")[0].strip() if named
                 else (key.upper() if key else "—"))
        conflict = len(names) > 1
        mps = sorted({str(r["mp"]) for r in rs if r["mp"]})
        cabs = sorted({str(r["cab"]) for r in rs if r["cab"]})
        conn.execute(
            """INSERT INTO kb_gtin(gtin, is_valid, model, model_key, color, size, brand, mps, cabs,
                                   n_sku, sizes_n, sources, conflict, note, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [g, 1 if ean_ok(g) else 0, model, key,
               next(iter(colors.values()), ""), next(iter(sizes.values()), ""),
               next(iter(brands.values()), ""), ",".join(mps), ",".join(cabs), len(rs),
               len(sizes), ",".join(sorted({str(r["source"]) for r in rs})),
               1 if conflict else 0,
               ("имена площадок разошлись: " + " · ".join(sorted(names))) if conflict else "", now])
        n_g += 1
        if conflict:
            n_conf += 1
            conn.execute("""INSERT OR REPLACE INTO kb_flag(key, kind, gtin, model_key, detail, updated_at)
                            VALUES(?,?,?,?,?,?)""",
                         [f"name:{g}", "имя", g, key,
                          "один GTIN носит разные имена моделей: " + " · ".join(sorted(names)), now])
        if not ean_ok(g):
            conn.execute("""INSERT OR REPLACE INTO kb_flag(key, kind, gtin, model_key, detail, updated_at)
                            VALUES(?,?,?,?,?,?)""",
                         [f"ean:{g}", "контрольная цифра", g, key,
                          f"{len(g)} знаков, контрольная цифра не сходится", now])
    # иерархия моделей
    for r in conn.execute("""SELECT model_key, MAX(model) AS model, MAX(brand) AS brand,
                                    COUNT(DISTINCT gtin) AS gtin_n, COUNT(DISTINCT color) AS colors,
                                    COUNT(DISTINCT size) AS sizes, GROUP_CONCAT(DISTINCT mps) AS mps
                             FROM kb_gtin WHERE model_key<>'' GROUP BY model_key"""):
        mps = sorted({m for x in (r["mps"] or "").split(",") for m in x.split(",") if m})
        conn.execute("""INSERT OR REPLACE INTO kb_model(model_key, model, brand, colors, sizes, gtin_n,
                                mps, cabs, mp_list, by_color, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                     [r["model_key"], r["model"], r["brand"], r["colors"], r["sizes"], r["gtin_n"],
                      ",".join(mps), "", ",".join(mps), "[]", now])
    conn.commit()
    _fill_by_color(conn)
    with _lock:
        _state.update(gtin=n_g, sku=conn.execute("SELECT COUNT(*) n FROM kb_sku").fetchone()["n"])
    out = {"gtin": n_g, "models": conn.execute("SELECT COUNT(*) n FROM kb_model").fetchone()["n"],
           "sku": conn.execute("SELECT COUNT(*) n FROM kb_sku").fetchone()["n"], "conflicts": n_conf}
    _say(f"база знаний: {out['gtin']} штрихкодов · {out['sku']} привязок · {out['models']} моделей"
         + (f" · спорных имён {n_conf}" if n_conf else ""))
    return out


def _group_by_gtin(conn):
    rows = conn.execute("SELECT * FROM kb_sku ORDER BY gtin").fetchall()
    key, buf = None, []
    for r in rows:
        if r["gtin"] != key:
            if key is not None:
                yield key, buf
            key, buf = r["gtin"], [r]
        else:
            buf.append(r)
    if key is not None:
        yield key, buf


def _fill_by_color(conn):
    """Для каждой модели — цвета → размеры → площадки (готовое дерево для витрин)."""
    for m in conn.execute("SELECT model_key FROM kb_model").fetchall():
        tree, brand = {}, ""
        for r in conn.execute("""SELECT * FROM kb_gtin WHERE model_key=? ORDER BY color, size""",
                              (m["model_key"],)):
            col = r["color"] or "—"
            sz = r["size"] or "—"
            node = tree.setdefault(col, {"color": col, "sizes": {}})
            sn = node["sizes"].setdefault(
                sz, {"size": sz, "gtins": [], "by_mp": {}})
            sn["gtins"].append(r["gtin"])
            for mp, arts in _mp_items(conn, r["gtin"]).items():
                sn["by_mp"].setdefault(mp, []).extend(arts)
            brand = brand or (r["brand"] or "")
        payload = [{"color": v["color"],
                    "sizes": [dict(x, gtins=x["gtins"][:4])
                              for x in sorted(v["sizes"].values(),
                                              key=lambda y: _size_sort(y["size"]))]}
                   for v in tree.values()]
        conn.execute("UPDATE kb_model SET by_color=?, brand=COALESCE(NULLIF(brand,''),?) WHERE model_key=?",
                     [json.dumps(payload, ensure_ascii=False), brand, m["model_key"]])
    conn.commit()


def _size_sort(s):
    try:
        from views import size_key
        return size_key(str(s or ""))
    except Exception:                                          # noqa: BLE001
        return (1, float("inf"), str(s))


def _mp_items(conn, gtin) -> dict:
    out = {}
    for r in conn.execute("SELECT * FROM kb_sku WHERE gtin=? ORDER BY mp", (gtin,)):
        out.setdefault(str(r["mp"] or "?"), []).append({
            "cab": r["cab"], "article": r["card_article"], "size_article": r["size_article"],
            "offer_id": r["offer_id"], "vendor_code": r["vendor_code"], "nm_id": r["nm_id"],
            "size": r["size"], "source": r["source"]})
    return out


# ══ WB кабинет: nmID + vendorCode + GTIN по размерам ═══════════════════════
WB_CARDS = "https://content-api.wildberries.ru/content/v2/get/cards/list"
WB_PER = 4000          # карточек за проход: хватает на весь кабинет (курсор по 100)


def pull_wb(conn, slugs=None, per_key=WB_PER, sleep=0.4, client=None) -> dict:
    """Тянем карточки WB и кладём GTIN по размерам в cab_products + kb_sku.

    Ответ WB отдаёт в `cards[]` (старшая форма) с `sizes[].skus[]` — это и есть официальные
    штрихкоды размера. Идём курсором по updatedAt, поэтому повторный вызов догружает новинки.
    """
    import keys as KY
    recs = [x for x in (KY.active_keys(conn, "WB") or [])
            if not slugs or x.get("slug") in slugs or x.get("label") in slugs]
    if not recs:
        return {"ok": False, "error": "нет активного ключа WB"}
    out = {"ok": True, "cards": 0, "sizes": 0, "gtin": 0, "keys": [], "errors": []}
    import cards as CD
    for rec in recs:
        label = _wb_label(conn, rec)          # предварительное имя, уточним по брендам карточек
        cursor = {}
        got = 0
        for _page in range(200):
            body = {"settings": {"cursor": {**cursor, "limit": 100},
                                 "filter": {"textSearch": "", "tagNames": []}}}
            hdr = {"Authorization": rec.get("api_key"), "Content-Type": "application/json"}
            code, b = CD._http(WB_CARDS, hdr, body) if hasattr(CD, "_http") else (0, {})
            if code != 200:
                out["errors"].append(f"{label}: HTTP {code}")
                break
            items = (b or {}).get("cards") or ((b or {}).get("data") or {}).get("items") or []
            if not items:
                break
            for it in items:
                got += 1
                out["cards"] += 1
                nm = str(it.get("nmID") or "")
                vc = str(it.get("vendorCode") or "")
                brand = str(it.get("brand") or "")
                bars, n_size = [], 0
                for s in it.get("sizes") or []:
                    n_size += 1
                    out["sizes"] += 1
                    for bc in s.get("skus") or []:
                        g = norm(bc)
                        if not g:
                            continue
                        bars.append(g)
                        out["gtin"] += _put_sku(
                            conn, g, "WB", cab=label, card=nm, size_art=str(s.get("chrtID") or nm),
                            chrt=str(s.get("chrtID") or ""), vcode=vc, offer=vc, nm=nm,
                            size=str(s.get("techSize") or s.get("wbSize") or ""), brand=brand,
                            subject=str(it.get("subjectName") or ""), src="кабинет WB")
                now = datetime.now().isoformat(timespec="seconds")
                conn.execute("""INSERT INTO cab_products(mp,cab,sku,product_id,offer_id,model_id,name,
                                        barcode,barcodes,fbo,fbo_reserved,fbs,is_archive,sizes,pulled_at)
                                VALUES('WB',?,?,?,?,'',?,?,?,?,?,?,?,?,?)
                                ON CONFLICT(mp,cab,sku) DO UPDATE SET offer_id=excluded.offer_id,
                                  name=excluded.name, barcode=excluded.barcode,
                                  barcodes=excluded.barcodes, sizes=excluded.sizes,
                                  pulled_at=excluded.pulled_at""",
                             [label, nm, nm, vc, str(it.get("title") or "")[:180],
                              bars[0] if bars else "", ",".join(bars), None, None, None,
                              1 if it.get("archived") else 0,
                              json.dumps(it.get("sizes") or [], ensure_ascii=False), now])
            cur = (b or {}).get("cursor") or {}
            if not cur or len(items) < 1 or got >= per_key:
                break
            cursor = {"updatedAt": cur.get("updatedAt"), "nmID": cur.get("nmID")}
            time.sleep(sleep)
        conn.commit()
        top = [x["b"] for x in conn.execute(
            """SELECT COALESCE(NULLIF(brand,''),'?') b, COUNT(*) n FROM kb_sku
               WHERE mp='WB' AND cab=? GROUP BY 1 ORDER BY n DESC LIMIT 3""", (label,))]
        label2 = _wb_label(conn, {**rec, "label": rec.get("label") or rec.get("slug")}, brands=top)
        if label2 != label:                   # переименовали: переносим строки под правильное имя
            conn.execute("UPDATE cab_products SET cab=? WHERE mp='WB' AND cab=?", (label2, label))
            conn.execute("UPDATE kb_sku SET cab=? WHERE mp='WB' AND cab=?", (label2, label))
            conn.commit()
            label = label2
        out["keys"].append({"label": label, "cards": got, "brands": top, "limited": got >= per_key})
        _say(f"WB {label}: карточек {got}, размеров {out['sizes']}, штрихкодов {out['gtin']}")
    build(conn)
    return out


# названия кабинетов в WB-ключе и в реестре TS часто разные («Детский бум» ↔ «Boom Club WB»)
ALIAS = {"детский бум": "boom club", "бум": "boom club", "виотекс": "viotex", "монилл": "monill",
         "миотекс": "viotex", "тд виотекс": "viotex", "проесто спи": "prosto spi", "кукушонок": "ym"}


def _wb_label(conn, rec, brands=()) -> str:
    """Имя кабинета WB приводим к виду реестра («Monill WB»), иначе строки не склеятся."""
    lab = str(rec.get("label") or rec.get("slug") or "WB").strip()
    want = lab.lower()
    for a, b in ALIAS.items():
        want = want.replace(a, b)
    # приоритет у строк реестра, привязанных к TS-аккаунту (marketplace='WB'): именно ими
    # размечены ts_sizes/ts_products; строки от ключа ('Wildberries') — только запасной вариант
    rows = [dict(r) for r in conn.execute(
        """SELECT label, ts_name, brand, marketplace FROM cab_registry
           WHERE marketplace IN ('WB','Wildberries')
           ORDER BY CASE marketplace WHEN 'WB' THEN 0 ELSE 1 END""")]
    for r in rows:
        if r["marketplace"] != "WB":
            continue
        if want in (str(r["label"]).lower(), str(r["ts_name"]).lower(), str(r["brand"]).lower()):
            return r["label"]
    for key in (want, lab.lower()):                      # «Monill (ИУ)» → «monill»
        base = " ".join(w for w in re.sub(r"[^a-zа-я0-9]+", " ", key).split()
                        if w not in ("иу", "wb", "wildberries", "кабинет", "api", "тм"))
        if not base:
            continue
        for r in rows:
            for f in (r["label"], r["ts_name"], r["brand"]):
                fl = str(f or "").lower()
                if base in fl or fl.split()[0] == base.split()[0] and fl:
                    return r["label"]
    for b in brands or ():                                # бренд карточек = бренд кабинета
        for r in rows:
            if str(r["brand"] or "").strip().lower() == str(b or "").strip().lower():
                return r["label"]
    conn.execute("""INSERT OR IGNORE INTO cab_registry(marketplace, ts_name, label, brand, account_id, source)
                    VALUES('WB',?,?,?,?,'ключ WB')""", (lab, lab if lab.endswith("WB") else lab + " WB",
                                                        (brands or ("",))[0], ""))
    conn.commit()
    return lab if lab.endswith("WB") else lab + " WB"


# ══ витрина ═══════════════════════════════════════════════════════════════
def stats(conn) -> dict:
    g = conn.execute("""SELECT COUNT(*) n, SUM(is_valid) ok, SUM(conflict) conf,
                               COUNT(DISTINCT model_key) models FROM kb_gtin""").fetchone()
    two = conn.execute("""SELECT COUNT(*) n FROM (SELECT gtin FROM kb_sku
                                GROUP BY gtin HAVING COUNT(DISTINCT mp) > 1)""").fetchone()["n"]
    mp = [dict(r) for r in conn.execute(
        "SELECT mp, COUNT(DISTINCT gtin) gtins, COUNT(*) rows FROM kb_sku GROUP BY mp ORDER BY 2 DESC")]
    return {"gtin": g["n"] or 0, "gtin_valid": g["ok"] or 0, "conflicts": g["conf"] or 0,
            "models": g["models"] or 0, "sku": conn.execute("SELECT COUNT(*) n FROM kb_sku").fetchone()["n"],
            "cross_mp": two, "by_mp": mp, "state": status()}


def search(conn, q="", mp="", cab="", limit=300) -> dict:
    """Строки базы знаний: штрихкод → модель/цвет/размер → артикулы площадок."""
    where, args = ["1=1"], []
    q = (q or "").strip()
    if q:
        digits = re.sub(r"\D", "", q)
        if len(digits) >= 6:
            where.append("gtin LIKE ?")
            args.append(digits + "%")
        else:
            where.append("(LOWER(model) LIKE ? OR LOWER(color) LIKE ? OR LOWER(model_key) LIKE ?)")
            args += [f"%{q.lower()}%"] * 3
    if mp:
        where.append("mps LIKE ?")
        args.append(f"%{mp}%")
    if cab:
        where.append("cabs LIKE ?")
        args.append(f"%{cab}%")
    rows = []
    for r in conn.execute(f"""SELECT * FROM kb_gtin WHERE {' AND '.join(where)}
                              ORDER BY (mps LIKE '%,%') DESC, n_sku DESC, model, color, size
                              LIMIT ?""", args + [int(limit)]):
        rows.append({**dict(r), "items": _mp_items(conn, r["gtin"]),
                     "cross": "," in (r["mps"] or "")})
    return {"rows": rows, "n": len(rows), "stats": stats(conn), "q": q}


def model_tree(conn, key="") -> dict:
    """Дерево Модель → Цвет → Размер → площадки (то, что просил показать пользователь)."""
    if key:
        m = conn.execute("SELECT * FROM kb_model WHERE model_key=?", (key.lower(),)).fetchone()
        if not m:
            return {"error": "нет такой модели в базе знаний"}
        return {"model": dict(m), "tree": json.loads(m["by_color"] or "[]")}
    out = []
    for m in conn.execute("""SELECT * FROM kb_model ORDER BY gtin_n DESC, model LIMIT 400"""):
        out.append({**dict(m), "tree": json.loads(m["by_color"] or "[]")})
    return {"models": out, "stats": stats(conn)}


def gtin_of(conn, mp="", article="") -> list:
    """Все GTIN размерной строки/карточки площадки (для подстановки в отгрузку и дрилл)."""
    if not article:
        return []
    return [r["gtin"] for r in conn.execute(
        """SELECT DISTINCT gtin FROM kb_sku WHERE (?='' OR mp=?) AND
           (card_article=? OR size_article=? OR nm_id=? OR offer_id=? OR vendor_code=?)""",
        (mp or "", mp or "", str(article), str(article), str(article), str(article), str(article)))]


def model_key_for(conn, mp="", article="") -> str | None:
    """Нормализованная модель по баркоду — то, чем склеиваем витрины вместо имени."""
    for g in gtin_of(conn, mp, article):
        r = conn.execute("SELECT model_key FROM kb_gtin WHERE gtin=?", (g,)).fetchone()
        if r and r["model_key"]:
            return r["model_key"]
    return None


_GTIN_MAP = None


def gtin_map(conn, refresh=False) -> dict:
    """{(площадка, любой артикул): [GTIN…]} — один проход по базе вместо запроса на строку.
    Без этого витрины тормозят: 3000 строк × запрос = десятки секунд."""
    global _GTIN_MAP
    if _GTIN_MAP is None or refresh:
        m = {}
        for r in conn.execute("SELECT mp, card_article, size_article, nm_id, offer_id, vendor_code, gtin "
                              "FROM kb_sku"):
            for key in (r["card_article"], r["size_article"], r["nm_id"], r["offer_id"],
                        r["vendor_code"]):
                if key:
                    s = m.setdefault((str(r["mp"] or ""), str(key)), [])
                    if r["gtin"] not in s:
                        s.append(r["gtin"])
        _GTIN_MAP = m
    return _GTIN_MAP


def article_map(conn) -> dict:
    """{(mp, article): model_key} — один проход для витрин (склейка моделей по GTIN)."""
    out = {}
    for r in conn.execute("""SELECT s.mp AS mp, s.card_article AS a, g.model_key AS k
                             FROM kb_sku s JOIN kb_gtin g ON g.gtin=s.gtin WHERE g.model_key<>''
                             UNION SELECT s.mp, s.size_article, g.model_key
                             FROM kb_sku s JOIN kb_gtin g ON g.gtin=s.gtin WHERE g.model_key<>''
                             UNION SELECT s.mp, s.nm_id, g.model_key
                             FROM kb_sku s JOIN kb_gtin g ON g.gtin=s.gtin WHERE g.model_key<>''
                             UNION SELECT s.mp, s.offer_id, g.model_key
                             FROM kb_sku s JOIN kb_gtin g ON g.gtin=s.gtin WHERE g.model_key<>''"""):
        if r["a"] and r["k"]:
            out[(str(r["mp"]), str(r["a"]))] = r["k"]
    return out


def csv_bytes(rows) -> bytes:
    head = ["GTIN", "валидный", "Модель", "Цвет", "Размер", "Бренд", "Площадки", "Кабинеты",
            "Ozon offer_id", "Ozon SKU", "WB nmID", "WB vendorCode", "Источник", "спорное"]
    lines = ["#MVD · база знаний по штрихкодам (GTIN) · " + datetime.now().isoformat(timespec="seconds")]
    q = lambda v: '"' + str("" if v is None else v).replace('"', "'").replace(";", ",") + '"'  # noqa: E731
    lines.append(";".join(q(x) for x in head))
    for r in rows:
        it = r.get("items") or {}
        oz = (it.get("Ozon") or [{}])[0]
        wb = (it.get("WB") or [{}])[0]
        lines.append(";".join(q(x) for x in [
            r.get("gtin"), "да" if r.get("is_valid") else "нет", r.get("model"), r.get("color"),
            r.get("size"), r.get("brand"), r.get("mps"), r.get("cabs"), oz.get("offer_id"),
            oz.get("nm_id"), wb.get("nm_id"), wb.get("vendor_code"), r.get("sources"),
            r.get("note")]))
    return ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")


def auto(conn, deep=False) -> dict:
    """Автоход: собрать из локального, а если просят глубоко — докачать кабинет WB."""
    with _lock:
        if _state["running"]:
            return {"ok": True, "skipped": "уже идёт"}
        _state.update(running=True, error=None, done=0, total=0)
    try:
        res = harvest(conn)
        if deep:
            res["wb"] = pull_wb(conn)
        with _lock:
            _state.update(running=False)
        return {"ok": True, **res}
    except Exception as e:                                      # noqa: BLE001
        LOG.error("kb", "база знаний не собралась", exc=e)
        with _lock:
            _state.update(running=False, error=f"{type(e).__name__}: {str(e)[:200]}")
        return {"ok": False, "error": str(e)[:300]}
