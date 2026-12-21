# -*- coding: utf-8 -*-
"""MVD · L2-представления — витрины под страницы нового интерфейса.

Принципы (договор 07.12):
  · TrueStats — источник истины по деньгам и складу: ничего не пересчитываем «с нуля»,
    только суммируем его же готовые значения по строкам и показываем как есть.
  · Одна метка — одна база. Если число агрегировано по таблице артикулов — так и написано.
  · Отсутствие = прочерк (None), никогда не 0.
  · Модель = первый сегмент vendorCode («Ивет/Кофейный/58» → Ивет). Цвет/размер — остальные.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
import re
import sqlite3
from collections import defaultdict

from db import acc_ids                              # мультивыбор кабинета

MP_NAME = {0: "WB", 1: "Ozon", 2: "YM"}


def _rows(conn, sql, args=()):
    """dict-строки, независимо от row_factory соединения."""
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _num(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# Словарь цветов: учимся на кодах Ozon/ЯМ («Модель/Цвет/Размер») и на offer_id кабинета.
# Нужен, чтобы WB-код «ФРИДА3-красный» разложился на модель «Фрида-3» + цвет «красный»,
# а «Фрида-2» остался моделью (хвост «2» — не цвет).
_BASE_COLORS = {
    "черный", "белый", "серый", "синий", "голубой", "зеленый", "красный", "бордовый", "бежевый",
    "коричневый", "шоколадный", "графитовый", "молочный", "розовый", "желтый", "оранжевый",
    "фиолетовый", "сиреневый", "изумрудный", "хаки", "капучино", "кофейный", "фуме", "индиго",
    "стальной", "пыльная роза", "темно-синий", "темно-серый", "светло-бежевый", "серо-коричневый",
    "винный", "сливовый", "пудровый", "оливковый", "мятный", "небесный", "джинсовый", "мрамор",
}
_COLORS = set()


def learn_colors(conn):
    """Собрать словарь цветов из своих данных (один раз на процесс)."""
    global _COLORS
    if _COLORS:
        return _COLORS
    s = set(_BASE_COLORS)
    for sql in ("SELECT DISTINCT vendor_code v FROM ts_products WHERE vendor_code LIKE '%/%/%'",
                "SELECT DISTINCT vendor_code v FROM ts_products_daily WHERE vendor_code LIKE '%/%/%'",
                "SELECT DISTINCT offer_id v FROM cab_products WHERE offer_id LIKE '%/%/%'"):
        try:
            for r in conn.execute(sql):
                parts = str(r["v"] or "").split("/")
                if len(parts) > 2 and parts[1].strip():
                    s.add(parts[1].strip().casefold())
        except Exception:                                        # noqa: BLE001
            continue
    _COLORS = s
    return s


def colors_vocab():
    return _COLORS or _BASE_COLORS


_KB_MAP = None


def kb_map(conn, refresh=False):
    """{(площадка, артикул): model_key} из базы знаний по GTIN. Кэш на процесс: база
    пересобирается редко, а витрины дёргают её на каждый запрос."""
    global _KB_MAP
    if _KB_MAP is None or refresh:
        try:
            import kb as KB
            _KB_MAP = KB.article_map(conn)
        except Exception:                                          # noqa: BLE001
            _KB_MAP = {}
    return _KB_MAP


def kb_refresh():
    global _KB_MAP
    _KB_MAP = None
    try:
        import kb as KB
        KB._GTIN_MAP = None
    except Exception:                                              # noqa: BLE001
        pass


def _gtins(conn, mp, article, vcode):
    """Штрихкоды строки из базы знаний — из кэшированной карты (один проход на процесс)."""
    try:
        import kb as KB
        gm = KB.gtin_map(conn)
        return gm.get((str(mp or ""), str(article or ""))) or \
            gm.get((str(mp or ""), str(vcode or ""))) or []
    except Exception:                                              # noqa: BLE001
        return []


def art_key(r, kmap=None):
    """Ключ модели для строки артикула: сначала баркод (GTIN един для всех площадок),
    только если его нет в базе знаний — имя модели."""
    km = kmap if kmap is not None else (_KB_MAP or {})
    mp, art = str(r.get("marketplace") or ""), str(r.get("article") or "")
    k = km.get((mp, art)) or km.get((mp, str(r.get("vendor_code") or "")))
    return k or model_key(r.get("model"))


def model_key(model):
    """Ключ модели: регистр, пробелы и дефисы не значимы — «ФРИДА3» (WB) и «Фрида-3» (Ozon)
    это одна модель. «Ивет» и «Ивет-светло» при этом остаются разными (ивет ≠ иветсветло)."""
    s = str(model or "").strip().casefold().replace("ё", "е")
    s = re.sub(r"[\s\u00a0\-_]+", "", s)
    return s


def split_vendor(vendor_code: str):
    """«Ивет/Кофейный/58» → (Ивет, Кофейный, 58).

    У WB часть кодов写成 «Модель-цвет» («ФРИДА3-красный») или через обратный слэш
    («Тэмми\\изумрудный»). Такие коды раскладываем по словарю цветов, иначе одна и та же
    модель выглядит на WB как набор разных моделей — именно это ломало сверку с Ozon.
    """
    raw = str(vendor_code or "").replace("\\", "/").strip()
    parts = [p.strip() for p in raw.split("/") if p.strip()]
    if not parts:
        return ("— без кода —", None, None)
    if len(parts) == 1 and "-" in parts[0]:
        head, _, tail = parts[0].rpartition("-")
        tl = tail.strip().casefold()
        # хвост-число («Фрида-3», «Дени-1») — это часть имени модели, а не цвет
        if (head.strip() and tl in colors_vocab() and len(tl) > 2
                and not re.fullmatch(r"[\d.,\s]+", tl)):
            return (head.strip(), tail.strip(), None)
    model = parts[0]
    color = parts[1] if len(parts) > 1 else None
    size = parts[2] if len(parts) > 2 else None
    return (model, color, size)


def _clean_brand(raw):
    base = re.sub(r"\s*(ozon|wb|вб|ym|маркет|club)\s*$", "", str(raw or ""), flags=re.I).strip()
    low = base.lower().replace("\u0441", "c")
    # ключи — и имена кабинетов TS, и товарные знаки из seller-info («МОНИЛ», «Торговый Дом Виотекс»)
    norm = [("монил", "Monill"), ("monill", "Monill"), ("boom", "Boom Club"),
            ("viotex", "Viotex"), ("виотек", "Viotex"), ("vv viola", "VV Viola"),
            ("прошто спрай", "Prosto Spi"), ("prosto spi", "Prosto Spi")]
    return next((v for k, v in norm if k in low or k in base.lower()), base or raw)


def cabinet_brand(raw):
    return _clean_brand(raw)


def cabinet_label(raw, mp):
    return f"{_clean_brand(raw)} {mp}"


def cabinets(conn):
    """Реестр кабинетов: аккаунт TS → человекочитаемое имя «Monill Ozon» и юрлицо.

    Имя аккаунта в TS («Boom Сlub» с заглавной С — опечатка поставщика) не используем как
    ярлык: ярлык собираем из бренда + площадки, чтобы «Monill WB / Monill Ozon / Monill YM»
    читались как один бренд на трёх площадках.
    """
    out = []
    for r in _rows(conn, "SELECT id, name, account_type, marketplace FROM ts_accounts"):
        mp = MP_NAME.get(int(r["account_type"] or -1), r["marketplace"] or "?")
        raw = (r["name"] or "").strip()
        # в TS имена кабинетов уже содержат хвост площадки, записанный по-разному
        # («MONILL WB», «Viotex ozon», «VV Viola ВБ», «ТД Виотекс») — срезаем, иначе
        # получится «VV Viola Ozon Ozon»
        brand = _clean_brand(raw)
        out.append({"account_id": r["id"], "label": f"{brand} {mp}", "brand": brand,
                    "marketplace": mp, "ts_name": raw, "account_type": r["account_type"]})
    out.sort(key=lambda x: (x["brand"], x["marketplace"]))
    return out


# Метрики, которые перезаписываем данными из размерной таблицы (это те же факты TS,
# но снятые ровно за запрошенный период, а не «как пришлось»).
_SIZE_METRICS = {"orders_count": "o", "sales_count": "s", "realisation": "real", "profit": "prof",
                 "commission": "comm", "logistics": "logi", "storage": "sto", "advertising": "adv",
                 "returns": "ret", "returns_count": "retn", "cost_of_sales": "cs",
                 "fbo_wh": "fbo", "fbs_stock": "fbs", "stock_balance": "sb",
                 "in_way_to": "iwt", "in_way_from": "iwf", "own_wh": "own"}
_SIZE_SQL = """SELECT nm_id, SUM(ordersCount) o, SUM(salesCount) s, SUM(realisation) real,
                      SUM(profit) prof, SUM(commission) comm, SUM(logistics) logi, SUM(storage) sto,
                      SUM(advertisingExpense) adv, SUM(returns) ret, SUM(returnsCount) retn,
                      SUM(costOfSales) cs, MAX(stockBalanceInWh) fbo, MAX(fbsStockBalance) fbs,
                      MAX(stockBalance) sb, MAX(stockBalanceInWayToClient) iwt,
                      MAX(stockBalanceInWayFromClient) iwf, MAX(userWarehouseStockBalance) own
               FROM ts_sizes WHERE mp=? AND frm=? AND to_d=? GROUP BY nm_id"""
_SIZE_ROWS = """SELECT nm_id, article, size, barcode, cab, ordersCount o, salesCount s, realisation real,
                       profit prof, stockBalanceInWh fbo, fbsStockBalance fbs, stockBalance sb,
                       cost, commission, logistics
                FROM ts_sizes WHERE mp=? AND frm=? AND to_d=? ORDER BY nm_id, size"""


def _size_period(conn, flt):
    """Окно размеров под запрошенный период + агрегаты по артикулам. None, если окна нет."""
    if not (flt.get("frm") and flt.get("to")):
        return None
    try:
        import sizes as SZ
    except ImportError:
        return None
    mps = [x for x in str(flt.get("marketplace") or "").split(",") if x.strip()] or ["Ozon", "WB", "YM"]
    wins, agg, szs = [], {}, {}
    for mp in mps:
        pw = SZ.pick_window(conn, mp, flt["frm"], flt["to"])
        if not pw["frm"]:
            continue
        wins.append({"mp": mp, "window": [pw["frm"], pw["to"]], "exact": pw["exact"],
                     "cover_days": pw["cover_days"], "asked": pw["asked"]})
        try:
            rs = list(conn.execute(_SIZE_SQL, (mp, pw["frm"], pw["to"])))
            rs2 = list(conn.execute(_SIZE_ROWS, (mp, pw["frm"], pw["to"])))
        except Exception:                          # нет таблицы/окна — работаем по снимку
            continue
        for r in rs:
            agg[str(r["nm_id"])] = {k: r[val] for k, val in _SIZE_METRICS.items()}
            agg[str(r["nm_id"])]["_mp"] = mp
        for r in rs2:
            szs.setdefault(str(r["nm_id"]), []).append(dict(r))
    if not wins:
        return None
    exact = all(w["exact"] for w in wins)
    return {"agg": agg, "sizes": szs, "windows": wins, "exact": exact,
            "asked": [flt["frm"], flt["to"]], "mp": mps}


def _apply_sizes(rows, ov, flows=True):
    """Пересчёт витрин от периода + настоящие размеры у строки.

    Пока цифры брались из одного снимка main/products, смена календаря ничего не меняла —
    это и был баг «данные не пересчитываются». Размерные строки TS приходят именно за окно.
    """
    if not ov:
        return rows, None
    hit = 0
    for r in rows:
        a = ov["agg"].get(str(r.get("article") or ""))
        if not a:
            continue
        hit += 1
        if flows:                      # подневная база уже посчитана за период — не перетираем
            for k in _SIZE_METRICS:
                if a.get(k) is not None:
                    r[k] = _num(a.get(k))
            o, s = r.get("orders_count") or 0, r.get("sales_count") or 0
            r["buyout_pct"] = round(s / o, 4) if o else None
            # в TS stockBalance = весь ФБО (склад + пути), им и остаёмся
            if a.get("sb") is not None:
                r["fbo_total"] = _num(a.get("sb"))
        r["sizes"] = [{"size": str(x["size"] or ""), "barcode": x["barcode"] or "",
                       "sku": x["article"] or "", "cab": x["cab"] or "",
                       "orders": int(_num(x["o"]) or 0), "sales": int(_num(x["s"]) or 0),
                       "realisation": _num(x["real"]), "profit": _num(x["prof"]),
                       "fbo": int(_num(x["fbo"]) or 0), "fbs": int(_num(x["fbs"]) or 0),
                       "stock": int(_num(x["sb"]) or 0), "cost": _num(x["cost"])}
                      for x in ov["sizes"].get(str(r.get("article") or ""), [])]
        if r["sizes"]:
            r["sizes_count"] = len(r["sizes"])
        r["period_recalc"] = True
        r["stock_all"] = _total_stock([r])
    meta = {"recalc": hit > 0, "matched": hit, "asked": ov["asked"], "exact": ov["exact"],
            "windows": ov["windows"],
            "how": "артикулы пересчитаны по размерным строкам TS за " + " · ".join(
                [f"{w['mp']} {w['window'][0]}…{w['window'][1]}" + ("" if w["exact"] else " (ближайшее окно)")
                 for w in ov["windows"]])}
    return rows, meta


def _load_articles(conn, flt, want_meta=False):
    """Строки таблицы артикулов + разобранные поля. Фильтры: marketplace / account / brand /
    legal-entity / поиск по модели. Возвращает list[dict] — по ним дальше считают все витрины."""
    where, args = ["1=1"], []
    mps = [x for x in str(flt.get("marketplace") or "").split(",") if x.strip()]
    if mps:
        where.append("p.marketplace IN (" + ",".join("?" * len(mps)) + ")")
        args += mps
    ids = acc_ids(flt)
    if ids:
        where.append(f"p.account_id IN ({','.join('?' * len(ids))})")
        args += ids
    if flt.get("brand"):
        where.append("COALESCE(NULLIF(TRIM(p.brand),''), '—') = ?")
        args.append(flt["brand"])
    g = "COALESCE(NULLIF(TRIM(m.group_name), ''), NULLIF(TRIM(p.group_name), ''))"
    sql = (f"SELECT p.*, {g} AS group_effective FROM ts_products p "
           f"LEFT JOIN map_article_group m ON m.article=p.article "
           f"AND (m.account_id=p.account_id OR m.account_id=0) WHERE " + " AND ".join(where))
    learn_colors(conn)
    cab = {r["account_id"]: r for r in cabinets(conn)}
    # ── источник №1: своя подневная база (сумма за выбранные дни) ──
    # Снимок ts_products остаётся запасным вариантом и честно помечается в бейдже.
    try:
        import daily as DL
        drows, dmeta = DL.articles(conn, flt)
    except Exception:                                       # noqa: BLE001  (старая база без таблицы)
        drows, dmeta = [], None
    src_rows = drows if drows else _rows(conn, sql, args)
    rows = []
    for d in src_rows:
        try:
            ex = json.loads(d.get("extra") or "{}")
        except json.JSONDecodeError:
            ex = {}
        model, color, size = split_vendor(d.get("vendor_code"))
        c = cab.get(str(d.get("account_id")), {})
        km = kb_map(conn)
        kb_key = km.get((str(d.get("marketplace") or ""), str(d.get("article") or ""))) \
            or km.get((str(d.get("marketplace") or ""), str(d.get("vendor_code") or "")))
        row = {
            "article": d.get("article"), "account_id": d.get("account_id"),
            "cabinet": c.get("label") or d.get("account_id"), "brand_acc": c.get("brand"),
            "marketplace": d.get("marketplace"), "model": model, "color": color, "size": size,
            "kb_key": kb_key, "linked": "GTIN" if kb_key else "имя",
            "gtins": _gtins(conn, d.get("marketplace"), d.get("article"), d.get("vendor_code")),
            "name": d.get("name"), "vendor_code": d.get("vendor_code"),
            "brand": d.get("brand"), "category": d.get("category"),
            "group": d.get("group_effective"), "sizes_count": d.get("sizes_count"),
            "realisation": _num(d.get("realisation")), "sales": _num(d.get("sales")),
            "profit": _num(d.get("profit")), "orders_count": _num(d.get("orders_count")),
            "sales_count": _num(d.get("sales_count")),
            "cost_of_sales": _num(d.get("cost_of_sales")), "commission": _num(d.get("commission")),
            "logistics": _num(d.get("logistics")), "storage": _num(d.get("storage")),
            "advertising": _num(d.get("advertising")), "returns": _num(d.get("returns")),
            "stock_balance": _num(d.get("stock_balance")),
            "in_way_to": _num(ex.get("stockBalanceInWayToClient")),
            "in_way_from": _num(ex.get("stockBalanceInWayFromClient")),
            "own_wh": _num(ex.get("userWarehouseStockBalance")),
            # ingest выносит stockBalance в колонку, в extra живёт Overall (они равны на всех
            # 3041 строках) — берём по цепочке, иначе ФБО теряется
            "fbo_total": _num(ex.get("stockBalance") if ex.get("stockBalance") is not None
                              else (ex.get("stockBalanceOverall")
                                    if ex.get("stockBalanceOverall") is not None
                                    else d.get("stock_balance"))),
            "fbo_wh": _num(ex.get("stockBalanceInWh")),
            "fbs_stock": _num(ex.get("fbsStockBalance")),
            "price_before_spp": _num(ex.get("averagePriceBeforeSPP")),
            "price_after_spp": _num(ex.get("averagePriceAfterSPP")),
            "order_price": _num(ex.get("orderPrice")),
            # Себестоимость на штуку: TS держит её в КОЛОНКЕ cost (₽/шт), а не в extra.
            # Если колонки нет — выводим среднюю по себестоимости продаж и честно помечаем источник.
            "cost_per_piece": (_num(d.get("cost")) or _num(ex.get("cost"))
                               or (round(_num(d.get("cost_of_sales")) / _num(d.get("sales_count")), 2)
                                   if d.get("cost_of_sales") and d.get("sales_count") else None)),
            "cost_src": ("TS cost" if (d.get("cost") or ex.get("cost"))
                         else ("себестоимость продаж ÷ выкуп" if d.get("cost_of_sales") and d.get("sales_count")
                               else "нет в TS")),
            "cost_filled": bool(d.get("cost") or ex.get("cost")),
            "buyout_pct": _num(ex.get("averageRedemption")),
            "turnover_days": _num(ex.get("salesTurnover")),
            "profit_per_piece": _num(ex.get("averageProfitPerPiece")),
            "drr": _num(d.get("drr")), "drr_after_spp": _num(ex.get("drrz")),
            # ── поля TS, которые мы раньше не показывали (см. docs/09) ──
            "cap_cost": _num(ex.get("capitalizationByCost")),        # деньги в остатке по себестоимости
            "cap_price": _num(ex.get("capitalizationByPrice")),      # …по цене продажи
            "fbs_cap_cost": _num(ex.get("fbsCapitalizationByCost")),
            "cum_realisation": _num(ex.get("cumulative_realisation")),   # нарастающий итог за всё время
            "cum_profit": _num(ex.get("cumulative_profit")),
            "orders_per_day": _num(ex.get("averageNumberOfOrdersPerDay")),
            "sales_per_day": _num(ex.get("averageNumberOfSalesPerDay")),
            "abc_profit": (ex.get("profitAbc") or None),             # ABC-класс от самого TS
            "abc_realisation": (ex.get("realisationAbc") or None),
            "roi": _num(ex.get("roi")), "profit_wo_exp": _num(ex.get("profitWithoutExpense")),
            "returns_count": _num(ex.get("returnsCount")),
            "rejected": _num(ex.get("rejectionsAndReturns")),
            "nominal_commission": _num(ex.get("nominalCommission")),
            "acquiring": _num(ex.get("acquiring")), "tax": _num(ex.get("tax")),
            "share_profit": _num(ex.get("shareInTotalProfit")),
            "is_linkable": ex.get("isLinkable"),
            "marginality": _num(ex.get("marginality")),
        }
        # ── главные величины пользователя: продажи (после СПП), к выводу, % вывода,
        #    прибыль и рентабельность = прибыль / к выводу (а не / реализация) ──
        row["to_transfer"] = _num(d.get("to_transfer"))
        row["profit_fin"] = _num(d.get("profit_fin"))
        row["days"] = d.get("days")
        row["src"] = d.get("src") or "snapshot"
        sales_sum = row.get("sales") or 0
        tt = row.get("to_transfer") or 0
        row["payout_pct"] = round(tt / sales_sum * 100, 2) if sales_sum else None
        row["profitability"] = round((row.get("profit") or 0) / tt * 100, 2) if tt else None
        row["stock_all"] = _total_stock([row])
        # доля комиссии в реализации — коэффициент для что-if планировщика цены
        rc = row["realisation"]
        row["commission_share"] = round(row["commission"] / rc * 100, 2) if rc else None
        if flt.get("q"):
            s = flt["q"].lower()
            if s not in (model or "").lower() and s not in (d.get("name") or "").lower() \
               and s not in (d.get("vendor_code") or "").lower():
                continue
        rows.append(row)
    ov = _size_period(conn, flt)
    rows, smeta = _apply_sizes(rows, ov, flows=not bool(drows))
    if dmeta:
        meta = {"source": "daily", "recalc": True, "matched": len(rows),
                "asked": dmeta["asked"], "exact": dmeta["full"],
                "days_have": dmeta["days_have"], "days_asked": dmeta["days_asked"],
                "missing": dmeta["missing"], "last_day": dmeta.get("last_day"),
                "windows": (smeta or {}).get("windows") or [],
                "how": (f"сумма подневных строк TS за {dmeta['days_have']} из {dmeta['days_asked']} дней "
                        f"({dmeta['asked'][0]} → {dmeta['asked'][1]}); остатки и цены — снимок "
                        f"последнего дня окна" +
                        (f"; не хватает дней: {', '.join(dmeta['missing'][:6])}"
                         + (" …" if len(dmeta["missing"]) > 6 else "") if dmeta["missing"] else ""))}
    else:
        meta = dict(smeta or {})
        meta["source"] = "snapshot"
        meta.setdefault("how", "за выбранные дни подневных строк нет — показан последний снимок TS")
        if not meta.get("asked"):
            meta["asked"] = [flt.get("frm"), flt.get("to")]
    if want_meta:
        return rows, meta
    return rows


def _money_block(rs):
    """Главные величины пользователя в любом агрегате: продажи (после СПП), сумма к выводу,
    % вывода и рентабельность = прибыль / к выводу. Реализация остаётся справочной."""
    sale, tt, prof = _sum(rs, "sales"), _sum(rs, "to_transfer"), _sum(rs, "profit")
    return {"sales": sale, "to_transfer": tt,
            "payout_pct": round((tt or 0) / sale * 100, 2) if sale else None,
            "profitability": round((prof or 0) / tt * 100, 2) if tt else None}


def _sum(rows, key):
    vals = [r[key] for r in rows if r[key] is not None]
    return sum(vals) if vals else None


def _fbo(rows):
    """ФБО целиком (поле stockBalance). Проверено на всех 3041 строках: в TS
    stockBalanceOverall == stockBalance == «на складе» + «в пути к клиенту» + «в пути обратно»,
    а ФБС хранится ОТДЕЛЬНО и в общий остаток не входит. Значит «всего на руках» =
    ФБО + ФБС + свой склад — это сумма трёх независимых баз, а не поле TS."""
    vals = [r["fbo_total"] for r in rows if r["fbo_total"] is not None]
    return sum(vals) if vals else None


def _sum2(rows, *keys):
    """Σ нескольких независимых баз; None только если ни одна не заполнена."""
    tot, got = 0.0, False
    for r in rows:
        for k in keys:
            if r.get(k) is not None:
                tot += r[k]; got = True
    return round(tot, 2) if got else None


def _avail(rows):
    """Доступно к продаже = ФБО на складе + ФБС + свой склад. «В пути» НЕ входит:
    товар уже продан или возвращается, продать его второй раз нельзя."""
    vals, got = [], False
    for r in rows:
        parts = [r.get(k) for k in ("fbo_wh", "fbs_stock", "own_wh")]
        parts = [p for p in parts if p is not None]
        if parts:
            vals.append(sum(parts)); got = True
    return sum(vals) if got else None


def _total_stock(rows):
    """Всего = ФБО + ФБС + свой склад (None только если ни одна из трёх баз не заполнена)."""
    vals, got = 0.0, False
    for r in rows:
        for k in ("fbo_total", "fbs_stock", "own_wh"):
            if r[k] is not None:
                vals += r[k]
                got = True
    return vals if got else None


# ══ ДАШБОРД ══════════════════════════════════════════════════════════════
# строки P&L-водопада TS, у которых в таблице артикулов нет колонки-аналога:
# их TS показывает только итогом по кабинету, поэтому Σ по SKU их априори не содержит
WATERFALL_UNATTRIBUTED = ("Компенсации без баллов", "Разница расчёта", "Коррекции продаж")


def _waterfall(conn):
    """P&L-водопад из main/stats widget TS: Σ строк == KPI profit (проверено, копейка в копейку)."""
    try:
        return [(r["title"], r["amount"]) for r in
                _rows(conn, "SELECT title, amount FROM ts_waterfall ORDER BY idx")]
    except Exception:                       # таблицы нет (пустая поставка) — молча без моста
        return []


def profit_bridge(conn, articles, kpi_profit):
    """Мост «Σ прибыли по артикулам → прибыль KPI». Нужен, чтобы расхождение не выглядело
    ошибкой витрины: TS часть строк не раскладывает по SKU."""
    wf = _waterfall(conn)
    if not wf:
        return None
    wsum = round(sum(a or 0 for _, a in wf), 2)
    unattr = [(t, round(a or 0, 2)) for t, a in wf if t in WATERFALL_UNATTRIBUTED and abs(a or 0) > 0.005]
    step = round(sum(v for _, v in unattr), 2)
    return {"lines": [{"title": t, "amount": round(a or 0, 2), "attributed": t not in WATERFALL_UNATTRIBUTED}
                      for t, a in wf if abs(a or 0) > 0.005],
            "waterfall_sum": wsum, "kpi_profit": kpi_profit, "articles_profit": articles,
            "unattributed": unattr, "unattributed_sum": step,
            "residual": round((kpi_profit or 0) - (articles or 0) - step, 2)}


DAILY_METRICS = [("realisation", "Реализация", "money"), ("profit", "Прибыль", "money"),
                 ("sales", "Продажи", "money"), ("ordersCount", "Заказы", "count"),
                 ("salesCount", "Выкупы", "count"), ("commission", "Комиссия", "money"),
                 ("costOfSales", "Себестоимость продаж", "money"),
                 ("logistics", "Логистика", "money"), ("storage", "Хранение", "money"),
                 ("advertisingExpenseSum", "Реклама", "money"), ("returns", "Возвраты", "money"),
                 ("toTransfer", "К переводу", "money"), ("stockBalance", "Остаток ФБО", "count"),
                 ("marginality", "Маржа", "pct"), ("drr", "ДРР", "pct"),
                 ("averageRedemption", "% выкупа", "pct"), ("gmroi", "GMROI", "pct"),
                 ("orders", "Оборот заказов", "money")]
DAILY_SQL = ",".join("'" + m + "'" for m, _t, _k in DAILY_METRICS)


def daily(conn, flt=None, frm=None, to=None, mps=None):
    """Суционный ряд из ts_facts_daily (агрегаты TS по дням) за произвольный период
    + такой же предыдущий период рядом и линейный прогноз на следующие дни."""
    flt = flt or {}
    md = {r["key"]: r["value"] for r in _rows(conn, "SELECT key, value FROM ts_meta")}
    have = [r["day"] for r in _rows(conn, "SELECT DISTINCT day FROM ts_facts_daily ORDER BY day")]
    if not have:
        return {"empty": True, "how": "суточные агрегаты TS не загружены — «Синхронизация» → «Загрузить период»"}
    if frm is None:
        frm = have[-14]
    if to is None:
        to = have[-1]
    span = max(1, (_d(to) - _d(frm)).days + 1)
    use = [x for x in have if frm <= x <= to]
    p_to = _d(frm) - timedelta(days=1)
    p_frm = p_to - timedelta(days=span - 1)
    prev = [x for x in have if p_frm.isoformat() <= x <= p_to.isoformat()]
    names = {m: t for m, t, _k in DAILY_METRICS}
    kinds = {m: k for m, _t, k in DAILY_METRICS}

    def series_of(days):
        piv = {}
        if days:
            qm = ",".join("?" * len(days))
            for d, metric, v in conn.execute(
                    f"SELECT day, metric, value FROM ts_facts_daily WHERE day IN ({qm}) "
                    f"AND metric IN ({DAILY_SQL})", list(days)):
                piv.setdefault(str(d), {})[metric] = _num(v)
        out = []
        for x in sorted(piv):
            r = piv[x]
            out.append({"day": x, "metrics": r,
                        "margin": round(r["profit"] / r["realisation"] * 100, 2)
                                  if r.get("realisation") and r.get("profit") is not None else None,
                        "buyout": round(r["salesCount"] / r["ordersCount"] * 100, 2)
                                  if r.get("ordersCount") and r.get("salesCount") is not None else None})
        return out

    ser, pser = series_of(use), series_of(prev)

    def agg(rows, metric, kind):
        vals = [r["metrics"].get(metric) for r in rows if r["metrics"].get(metric) is not None]
        if not vals:
            return None
        if kind == "pct":                          # проценты не суммируем — средневзвешенно
            if metric in ("marginality",) and rows:
                num = sum(r["metrics"].get("profit") or 0 for r in rows)
                den = sum(r["metrics"].get("realisation") or 0 for r in rows)
                return round(num / den * 100, 2) if den else None
            return round(sum(vals) / len(vals), 2)
        return round(sum(vals), 2)

    totals = {m: agg(ser, m, k) for m, _t, k in DAILY_METRICS}
    prev_totals = {m: agg(pser, m, k) for m, _t, k in DAILY_METRICS}
    # прогноз: линейный тренд по загруженным дням × коэффициент дня недели (оценка, не обещание)
    def forecast(metric, kind, horizon=7):
        if kind == "pct":
            return None
        pts = [(i, r["metrics"].get(metric)) for i, r in enumerate(ser)
               if r["metrics"].get(metric) is not None]
        if len(pts) < 4:
            return None
        n = len(pts)
        sx = sum(p[0] for p in pts) / n
        sy = sum(p[1] for p in pts) / n
        den = sum((p[0] - sx) ** 2 for p in pts)
        bcoef = sum((p[0] - sx) * (p[1] - sy) for p in pts) / den if den else 0.0
        acoef = sy - bcoef * sx
        ratio = {}
        for i, v in pts:                            # факт / тренд — чем живёт конкретный день недели
            t = acoef + bcoef * i
            if t > 0:
                ratio.setdefault(_d(ser[i]["day"]).weekday(), []).append(v / t)
        last_i, last_day = pts[-1][0], _d(ser[-1]["day"])
        out = []
        for h in range(1, horizon + 1):
            x = last_i + h
            day = last_day + timedelta(days=h)
            base = acoef + bcoef * x
            rs = ratio.get(day.weekday())
            k = sum(rs) / len(rs) if rs else 1.0
            out.append({"day": day.isoformat(), "value": round(max(base * min(max(k, 0.5), 2.0), 0), 2)})
        return {"points": out, "slope": round(bcoef, 2),
                "method": "линейный тренд × коэффициент дня недели; оценка на 7 дней вперёд"}

    return {"empty": not use,
            "how": ("" if use else f"за {frm}…{to} суточных фактов TS не загружено; "
                                   f"в базе {have[0]}…{have[-1]} — выберите этот период или подгрузите дни"),
            "window": [frm, to], "asked": [frm, to], "days": len(use),
            "expected": span, "gaps": sorted(set((_d(frm) + timedelta(days=i)).isoformat()
                                                 for i in range(span)) - set(use)),
            "stored": [have[0], have[-1]], "snapshot": [md.get("period_from"), md.get("period_to")],
            "daily": {"metrics": [{"key": m, "title": t, "kind": k} for m, t, k in DAILY_METRICS],
                      "series": ser, "prev_series": pser,
                      "totals": totals, "prev_totals": prev_totals,
                      "delta": {m: round((totals[m] or 0) - (prev_totals.get(m) or 0), 2)
                                for m in totals if totals[m] is not None},
                      "forecast": {m: f for m, _t, k in DAILY_METRICS
                                   if (f := forecast(m, k))},
                      "prev_window": [prev[0], prev[-1]] if prev else None},
            "note": "суточные метрики TS отдаёт по всему профилю кабинета, без разбивки по "
                    "площадке и артикулу: это база графиков, а не фильтр срезов"}


def _d(x):
    return date.fromisoformat(str(x)[:10])


def _day_series(conn, flt):
    """Ряд по дням из своей подневной базы (для графика над «Где деньги»)."""
    try:
        import daily as DL
        return DL.day_series(conn, flt)
    except Exception:                                        # noqa: BLE001
        return []


def dashboard(conn, flt):
    rows, meta_p = _load_articles(conn, flt, want_meta=True)
    real, prof = _sum(rows, "realisation"), _sum(rows, "profit")
    k = {r["metric"]: r["value"] for r in _rows(conn, "SELECT metric, value FROM ts_kpi")}
    md = {r["key"]: r["value"] for r in _rows(conn, "SELECT key, value FROM ts_meta")}
    dd = daily(conn, flt, flt.get("frm"), flt.get("to"))
    dmeta = {kk: dd.get(kk) for kk in ("window", "days", "expected", "gaps", "stored", "snapshot", "empty", "how")}
    out = {
        "period": {"from": md.get("period_from"), "to": md.get("period_to")},
        "period_sizes": meta_p or {},
        "filters": flt,
        "articles": len(rows),
        "basis": ("сумма подневных строк TS за выбранные дни (поток) + снимок последнего дня (остатки)"
                  if (meta_p or {}).get("source") == "daily"
                  else "последний снимок TS main/products — подневных строк за окно нет"),
        "totals": {
            "articles": len(rows), "realisation": real, "sales": _sum(rows, "sales"),
            # главные величины: продажи после СПП → к выводу → % вывода → прибыль → рентабельность
            "to_transfer": _sum(rows, "to_transfer"),
            "payout_pct": (round((_sum(rows, "to_transfer") or 0) / _sum(rows, "sales") * 100, 2)
                           if _sum(rows, "sales") else None),
            "profitability": (round((prof or 0) / _sum(rows, "to_transfer") * 100, 2)
                              if _sum(rows, "to_transfer") else None),
            "profit": prof, "orders_count": _sum(rows, "orders_count"),
            "sales_count": _sum(rows, "sales_count"),
            "margin": round(prof / real * 100, 2) if real else None,
            "advertising": _sum(rows, "advertising"),
            "drr": round(_sum(rows, "advertising") / real * 100, 2) if real else None,
            "commission": _sum(rows, "commission"), "logistics": _sum(rows, "logistics"),
            "cost_of_sales": _sum(rows, "cost_of_sales"), "returns": _sum(rows, "returns"),
            "stock_all": _sum(rows, "stock_all"), "fbo": _fbo(rows),
            "fbo_wh": _sum(rows, "fbo_wh"), "available": _avail(rows),
            "cap_cost": _sum(rows, "cap_cost"), "cap_price": _sum(rows, "cap_price"),
            "fbs_cap_cost": _sum(rows, "fbs_cap_cost"),
            # cum_* НЕ суммируем: это нарастающий итог TS по строкам таблицы
            # (Σ дало бы 229 млрд вместо 121,8 млн). Показываем только построчно.
            "cum_note": "нарастающий итог TS — суммированию не подлежит",
            "orders_per_day": _sum(rows, "orders_per_day"), "sales_per_day": _sum(rows, "sales_per_day"),
            "abc": _abc(rows), "unlinked": len([r for r in rows if r["is_linkable"] is False]),
            "fbs": _sum(rows, "fbs_stock"), "in_way_to": _sum(rows, "in_way_to"),
            "in_way_from": _sum(rows, "in_way_from"), "own_wh": _sum(rows, "own_wh"),
        },
        "kpi_cabinet": {kk: k.get(kk) for kk in
                        ("realisation", "sales", "profit", "drr", "averageRedemption",
                         "stockBalance", "ordersCount", "salesCount", "GMROI",
                         "salesTurnover", "advertisingExpenses")},
        "delta_kpi": {"realisation": round((real or 0) - (k.get("realisation") or 0), 2),
                      "profit": round((prof or 0) - (k.get("profit") or 0), 2)},
        "profit_bridge": profit_bridge(conn, prof, k.get("profit")),
        "daily": dd.get("daily"), "daily_meta": dmeta,
        "daily_products": _day_series(conn, flt),
        "period_asked": [flt.get("frm"), flt.get("to")],
        "by_cabinet": _group(rows, "cabinet"),
        "by_marketplace": _group(rows, "marketplace"),
        "by_brand": _group(rows, "brand"),
        "by_category": _group(rows, "category"),
        "by_group": _group(rows, "group", blank="— не опознан —"),
        "top_models": top_models(rows),
        "top_articles": [{"article": r["article"], "vendor_code": r["vendor_code"],
                          "model": r["model"], "cabinet": r["cabinet"],
                          "marketplace": r["marketplace"], "orders_count": r["orders_count"],
                          "sales": r["sales"], "to_transfer": r.get("to_transfer"),
                          "payout_pct": r.get("payout_pct"), "profitability": r.get("profitability"),
                          "realisation": r["realisation"], "profit": r["profit"]}
                         for r in sorted(rows, key=lambda x: -(x["sales"] or 0))[:12]],
    }
    return out


def _disp(rs):
    """Самое частое написание модели — его и показываем, группы при этом по model_key."""
    seen = {}
    for r in rs:
        seen[r["model"]] = seen.get(r["model"], 0) + 1
    return max(seen, key=seen.get)


def top_models(rows, limit=12):
    """Топ моделей по ПРОДАЖАМ (₽ после СПП). Реализация осталась в строке, но не сортирует:
    пользователю нужны продажи, к выводу и рентабельность, а не выручка до СПП."""
    acc = {}
    for r in rows:
        m = acc.setdefault(model_key(r["model"]), {"n": 0, "spell": {}, "cabs": set(),
                                                   "oc": 0, "sc": 0, "real": None, "prof": None,
                                                   "adv": None, "sale": None, "tt": None})
        m["n"] += 1
        m["spell"][r["model"]] = m["spell"].get(r["model"], 0) + 1
        if r["cabinet"]:
            m["cabs"].add(r["cabinet"])
        m["oc"] += r["orders_count"] or 0
        m["sc"] += r["sales_count"] or 0
        for k, key in (("real", "realisation"), ("prof", "profit"), ("adv", "advertising"),
                       ("sale", "sales"), ("tt", "to_transfer")):
            if r[key] is not None:
                m[k] = (m[k] or 0) + r[key]
    out = [{"model": max(m["spell"], key=m["spell"].get),      # показ = самое частое написание
            "variants": len(m["spell"]),
            "articles": m["n"], "cabinets": len(m["cabs"]), "cab_list": sorted(m["cabs"]),
            "orders_count": m["oc"], "sales_count": m["sc"],
            "buyout_pct": round(m["sc"] / m["oc"] * 100, 1) if m["oc"] else None,
            "realisation": m["real"], "profit": m["prof"], "advertising": m["adv"],
            "sales": m["sale"], "to_transfer": m["tt"],
            "payout_pct": round(m["tt"] / m["sale"] * 100, 1) if m["sale"] and m["tt"] is not None else None,
            "profitability": round(m["prof"] / m["tt"] * 100, 1) if m["tt"] and m["prof"] is not None else None,
            "margin": round(m["prof"] / m["real"] * 100, 1) if m["real"] and m["prof"] is not None else None}
           for k, m in acc.items()]
    out.sort(key=lambda x: -(x["sales"] or 0))
    return out[:limit]


def _cost_avg(rs):
    """Себестоимость на штуку по модели: средневзвешенная по выкупам (не просто среднее ариф.)"""
    pairs = [(r["cost_per_piece"], r["sales_count"] or 0) for r in rs if r["cost_per_piece"]]
    if pairs and sum(w for _v, w in pairs):
        return round(sum(v * w for v, w in pairs) / sum(w for _v, w in pairs), 2)
    vals = [r["cost_per_piece"] for r in rs if r["cost_per_piece"]]
    return round(sum(vals) / len(vals), 2) if vals else None


def _cost_src(rs):
    for want in ("TS cost", "себестоимость продаж ÷ выкуп"):
        if any(r.get("cost_src") == want for r in rs):
            return want
    return "нет в TS"


def _abc(rows):
    """ABC-класс от TrueStats (поля profitAbc/realisationAbc): распределение артикулов
    по классам. Мы ничего не переклассифицируем — показываем как дал TS."""
    out = {}
    for r in rows:
        k = (r.get("abc_profit") or "—").strip().upper()[:1] or "—"
        d = out.setdefault(k, {"articles": 0, "realisation": 0.0, "profit": 0.0})
        d["articles"] += 1
        d["realisation"] += r["realisation"] or 0
        d["profit"] += r["profit"] or 0
    return [{"cls": k, **{x: round(y, 2) for x, y in v.items()}} for k, v in sorted(out.items())]


def _group(rows, key, blank="—"):
    acc = defaultdict(list)
    for r in rows:
        acc[r[key] or blank].append(r)
    out = []
    for name, rs in acc.items():
        real, prof = _sum(rs, "realisation"), _sum(rs, "profit")
        out.append({"name": name, "articles": len(rs), "realisation": real,
                    "marketplace": next((r.get("marketplace") for r in rs
                                         if r.get("marketplace") and str(name).lower().endswith(
                                             str(r["marketplace"]).lower())), None),
                    "sales": _sum(rs, "sales"), "profit": prof,
                    "to_transfer": _sum(rs, "to_transfer"),
                    "payout_pct": (round((_sum(rs, "to_transfer") or 0) / _sum(rs, "sales") * 100, 2)
                                   if _sum(rs, "sales") else None),
                    "profitability": (round((prof or 0) / _sum(rs, "to_transfer") * 100, 2)
                                      if _sum(rs, "to_transfer") else None),
                    "orders_count": _sum(rs, "orders_count"), "sales_count": _sum(rs, "sales_count"),
                    "advertising": _sum(rs, "advertising"),
                    "margin": round(prof / real * 100, 2) if real else None,
                    "drr": round(_sum(rs, "advertising") / real * 100, 2) if real else None,
                    "stock_all": _sum(rs, "stock_all"), "fbo": _fbo(rs),
                    "fbo_wh": _sum(rs, "fbo_wh"), "available": _avail(rs),
                    "fbs": _sum(rs, "fbs_stock"), "in_way_to": _sum(rs, "in_way_to"),
                    "in_way_from": _sum(rs, "in_way_from")})
    out.sort(key=lambda x: -(x["sales"] or 0))
    return out


# ══ ОСТАТКИ ══════════════════════════════════════════════════════════════
def stocks(conn, flt, sort="stock_all", limit=200):
    _arts, meta_p = _load_articles(conn, flt, want_meta=True)
    rows = [r for r in _arts
            if any(r[x] is not None for x in ("fbo_total", "fbs_stock", "in_way_to", "own_wh"))]
    for r in rows:
        r["fbo"] = r["fbo_total"]
        r["available"] = _avail([r])
        # скорость продаж: сначала averageNumberOfSalesPerDay из TS (это его средний темп),
        # только если TS её не дал — считаем выкуп/дни окна и подписываем это
        r["rate_src"] = "TS averageNumberOfSalesPerDay"
        day = r["sales_per_day"]
        if day is None:
            day = (r["sales_count"] or 0) / 14.0
            r["rate_src"] = "выкуп / 14 дней окна"
        r["days_cover"] = round((r["available"] or 0) / day, 1) if day and day > 0 else None
    allowed = {"stock_all", "fbo", "fbo_wh", "available", "fbs", "in_way_to", "in_way_from",
               "own_wh", "days_cover", "cap_cost", "cap_price", "realisation", "profit",
               "sales_count", "model"}
    if sort not in allowed:
        sort = "stock_all"
    rows.sort(key=lambda x: (x[sort] is None, -(x[sort] or 0) if sort != "model" else 0))
    tot = {"stock_all": _sum(rows, "stock_all"), "fbo": _fbo(rows),
           "fbo_wh": _sum(rows, "fbo_wh"), "available": _avail(rows),
           "cap_cost": _sum(rows, "cap_cost"), "cap_price": _sum(rows, "cap_price"),
           "fbs_cap_cost": _sum(rows, "fbs_cap_cost"),
           "fbs": _sum(rows, "fbs_stock"), "in_way_to": _sum(rows, "in_way_to"),
           "in_way_from": _sum(rows, "in_way_from"), "own_wh": _sum(rows, "own_wh")}
    dead = [r for r in rows if (r["stock_all"] or 0) > 0 and (r["sales_count"] or 0) == 0]
    tot["dead_cap_cost"] = _sum(dead, "cap_cost")
    return {"totals": tot, "rows": rows[:limit], "n": len(rows), "sort": sort,
            "period_sizes": meta_p or {},
            "deficit": [r for r in rows if r["days_cover"] is not None and r["days_cover"] < 7],
            "dead": {"articles": len(dead), "stock": _sum(dead, "stock_all")},
            "by_cabinet": _group(rows, "cabinet")}


# ══ МОДЕЛИ (свод по кабинетам) ════════════════════════════════════════════
def models(conn, flt, search="", min_orders=0, limit=120):
    """Ивет → строка ИТОГО + по строке на кабинет. Это НЕ юнит-экономика Ozon:
    тут только то, что нужно для решения «что делать с моделью в целом»."""
    rows, meta_p = _load_articles(conn, flt, want_meta=True)
    by_model = defaultdict(list)
    for r in rows:
        by_model[art_key(r)].append(r)
    out = []
    for mkey, rs in by_model.items():
        model = _disp(rs)
        oc = _sum(rs, "orders_count") or 0
        if oc < min_orders:
            continue
        if search and search.lower() not in mkey and search.lower() not in model.lower():
            continue
        real, prof = _sum(rs, "realisation"), _sum(rs, "profit")
        cab_rows = []
        for c in _group(rs, "cabinet"):
            cab_rows.append({"cabinet": c["name"],
                             **_money_block([r for r in rs if r["cabinet"] == c["name"]]),
                             "marketplace": next((r["marketplace"] for r in rs
                                                  if r["cabinet"] == c["name"]), None),
                             "orders_count": c["orders_count"], "sales_count": c["sales_count"],
                             "buyout_pct": round(c["sales_count"] / c["orders_count"] * 100, 1)
                             if c["orders_count"] else None,
                             "realisation": c["realisation"], "profit": c["profit"],
                             "margin": c["margin"], "advertising": c["advertising"],
                             "stock_all": c["stock_all"], "fbo": c["fbo"], "fbs": c["fbs"],
                             "cost_per_piece": _cost_avg([r for r in rs if r["cabinet"] == c["name"]]),
                             "cost_src": _cost_src([r for r in rs if r["cabinet"] == c["name"]]),
                             "in_way_to": c["in_way_to"], "in_way_from": c["in_way_from"]})
        linked = sorted({r.get("linked") or "имя" for r in rs})
        gtins = sorted({g for r in rs for g in (r.get("gtins") or [])})[:6]
        total = {"label": "ИТОГО", **_money_block(rs), "linked": "+".join(linked),
                 "gtins": gtins, "orders_count": _sum(rs, "orders_count"),
                 "sales_count": _sum(rs, "sales_count"),
                 "buyout_pct": round(_sum(rs, "sales_count") / _sum(rs, "orders_count") * 100, 1)
                 if _sum(rs, "orders_count") else None,
                 "realisation": real, "profit": prof,
                 "margin": round(prof / real * 100, 2) if real else None,
                 "advertising": _sum(rs, "advertising"),
                 "stock_all": _sum(rs, "stock_all"), "fbo": _fbo(rs), "fbo_wh": _sum(rs, "fbo_wh"),
                 "cap_cost": _sum(rs, "cap_cost"),
                 "cost_per_piece": _cost_avg(rs), "cost_src": _cost_src(rs),
                 "cost_articles": len([r for r in rs if r["cost_per_piece"]]),
                 "cost_no": len(rs) - len([r for r in rs if r["cost_per_piece"]]),
                 "cost_bought": round(sum((r["cost_per_piece"] or 0) * (r["sales_count"] or 0)
                                          for r in rs if r["cost_per_piece"]), 2),
                 "cost_of_sales": _sum(rs, "cost_of_sales"),
                 "cum_profit_last": max([r["cum_profit"] for r in rs if r["cum_profit"] is not None] or [None])
                 if any(r["cum_profit"] is not None for r in rs) else None,
                 "orders_per_day": _sum(rs, "orders_per_day"), "sales_per_day": _sum(rs, "sales_per_day"),
                 "abc": "/".join(sorted({(r["abc_profit"] or "?") for r in rs})),
                 "fbs": _sum(rs, "fbs_stock"), "available": _avail(rs),
                 "in_way_to": _sum(rs, "in_way_to"), "in_way_from": _sum(rs, "in_way_from"),
                 "colors": len({r["color"] for r in rs if r["color"]}),
                 "sizes": len({s for r in rs for s in ([x["size"] for x in (r.get("sizes") or [])]
                           or ([r["size"]] if r.get("size") else []))}),
                 "articles": len(rs), "variants": len({r["model"] for r in rs})}
        out.append({"model": model, "total": total, "by_cabinet": cab_rows,
                    "brand": next((r["brand"] for r in rs if r["brand"]), None)})
    out.sort(key=lambda x: -(x["total"]["realisation"] or 0))
    return {"n": len(out), "rows": out[:limit], "search": search, "period_sizes": meta_p or {},
            "note": "строка ИТОГО — модель по всем кабинетам; ниже — та же модель по каждому кабинету"}


# ══ ЮНИТ-ЭКОНОМИКА (Ozon) ═════════════════════════════════════════════════
SIZE_ORDER = {"onesize": -1, "": -1, "xxxs": 0, "xs": 1, "s": 2, "m": 3, "l": 4, "xl": 5,
              "xxl": 6, "2xl": 6, "xxxl": 7, "3xl": 7, "4xl": 8, "5xl": 9, "6xl": 10}


def size_key(sz):
    """Порядок размеров: безразмерный → числа по возрастанию → буквенная шкала → прочие.
    Нужен, чтобы «от меньшего к большему» не превращалось в 100, 110, 42, 44."""
    t = (sz or "").strip().lower()
    if not t or t in ("onesize", "универсальный", "один размер", "one size"):
        return (0, -1e9, "")
    if t in SIZE_ORDER:
        return (2, float(SIZE_ORDER[t]), t)
    m = re.fullmatch(r"(\d*)(xxxs|xxxl|xxl|2xl|3xl|4xl|5xl|6xl|xs|xl|s|m|l)", t)
    if m and m.group(2) in SIZE_ORDER:
        return (2, float(SIZE_ORDER[m.group(2)]), t)
    num = re.match(r"^(\d+(?:[.,]\d+)?)", t)
    if num:
        return (1, float(num.group(1).replace(",", ".")), t)
    return (3, 0, t)


def drill(conn, flt, model, cabinet=None):
    """Развертка модели: по ЦВЕТАМ, внутри цвета — по РАЗМЕРАМ (всегда по возрастанию).
    Только то, что есть в TS по строкам артикулов."""
    if not model:
        return {"error": "нужна модель"}
    mk = model_key(model).lower()
    rows, meta = _load_articles(conn, flt, want_meta=True)
    rows = [r for r in rows
            if (r["model"] or "").lower() == model.lower()
            or model_key(r["model"]).lower() == mk or (r.get("kb_key") or "") == mk]
    if cabinet:
        rows = [r for r in rows if str(r["cabinet"]) == str(cabinet)]
    if not rows:
        return {"empty": True, "model": model, "colors": [], "totals": None,
                "how": "нет строк TS с такой моделью в этом разрезе"}

    def agg(rs):
        oc, sc = _sum(rs, "orders_count"), _sum(rs, "sales_count")
        real, prof = _sum(rs, "realisation"), _sum(rs, "profit")
        adv = _sum(rs, "advertising")
        return {"articles": len(rs), **_money_block(rs), "orders_count": oc, "sales_count": sc,
                "buyout_pct": round(sc / oc * 100, 1) if oc else None,
                "realisation": real, "profit": prof,
                "margin": round(prof / real * 100, 2) if real else None,
                "commission_share": round((_sum(rs, "commission") or 0) / real * 100, 2) if real else None,
                "advertising": adv, "drr": round(adv / real * 100, 2) if real else None,
                "cost_per_piece": _cost_avg(rs), "cost_src": _cost_src(rs),
                "revenue_per_piece": round(real / sc, 2) if real and sc else None,
                "profit_per_piece": round(prof / sc, 2) if prof is not None and sc else None,
                "stock_all": _sum(rs, "stock_all"), "fbo": _fbo(rs), "fbs": _sum(rs, "fbs_stock"),
                "available": _avail(rs), "cap_cost": _sum(rs, "cap_cost"),
                "sizes_n": len({r["size"] for r in rs if r["size"]})}

    by_color, spell = defaultdict(list), defaultdict(lambda: defaultdict(int))
    for r in rows:                                       # «Темно-серый» и «темно-серый» — один цвет
        ck = (r["color"] or "—").strip().lower()
        by_color[ck].append(r)
        spell[ck][r["color"] or "—"] += 1
    colors = []
    for ck, rs in by_color.items():
        c = max(spell[ck], key=spell[ck].get)            # показ = самое частое написание
        d = {"color": c, "spellings": len(spell[ck]), **agg(rs)}
        by_size = defaultdict(list)
        for r in rs:
            by_size[r["size"] or "—"].append(r)
        d["sizes"] = sorted([dict({"size": k,
                                   "article": next((x["article"] for x in v if x["article"]), ""),
                                   "vendor_code": next((x["vendor_code"] for x in v if x["vendor_code"]), ""),
                                   "cabinet": next((x["cabinet"] for x in v if x["cabinet"]), ""),
                                   "marketplace": next((x["marketplace"] for x in v if x["marketplace"]), "")},
                                  **agg(v))
                             for k, v in by_size.items()], key=lambda x: size_key(x["size"]))
        # Настоящий разрез по размерам — из размерной таблицы TS (одно измерение = один штрихкод).
        # По vendorCode у карточки размер один, оттого и было «виден только 1 размер».
        real = defaultdict(list)
        for r in rs:
            for s in (r.get("sizes") or []):
                real[str(s["size"] or "—")].append(s)
        if real:
            d["sizes"] = sorted([{"size": k,
                                  "article": " / ".join(sorted({x["sku"] for x in v if x.get("sku")})),
                                  "vendor_code": (next((x["vendor_code"] for x in rs if x.get("vendor_code")), "") or ""),
                                  "cabinet": next((x["cab"] for x in v if x.get("cab")), "") or
                                             next((x["cabinet"] for x in rs if x.get("cabinet")), ""),
                                  "marketplace": next((x["marketplace"] for x in rs if x.get("marketplace")), ""),
                                  "barcode": next((x["barcode"] for x in v if x.get("barcode")), ""),
                                  "orders_count": sum(x["orders"] for x in v),
                                  "sales_count": sum(x["sales"] for x in v),
                                  "buyout_pct": round(sum(x["sales"] for x in v) /
                                                      max(1, sum(x["orders"] for x in v)) * 100, 1),
                                  "realisation": sum(x["realisation"] or 0 for x in v) or None,
                                  "profit": sum(x["profit"] or 0 for x in v) or None,
                                  "fbo": sum(x["fbo"] for x in v), "fbs": sum(x["fbs"] for x in v),
                                  "stock_all": sum(x["stock"] for x in v),
                                  "cost_per_piece": (sum((x["cost"] or 0) * (x["sales"] or 0) for x in v) /
                                                     sum(x["sales"] for x in v)) if sum(x["sales"] for x in v) else None,
                                  }
                                 for k, v in real.items()], key=lambda x: size_key(x["size"]))
            d["sizes_src"] = "размерные строки TS (products/sizes)"
        else:
            d["sizes_src"] = "из vendorCode артикула — карточка не разложена по размерам в этом окне"
        d["n_sizes"] = len(d["sizes"])
        colors.append(d)
    colors.sort(key=lambda x: (-(x["realisation"] or 0), -(x["sales_count"] or 0)))
    note_common = ("написания цвета, отличающиеся регистром, свёрнуты в одну строку; "
                   "размеры всегда по возрастанию: безразмерный → числа → буквенная шкала")
    if meta and any(x.get("sizes") for x in rows):
        note = (f"размеры и цифры взяты из размерных строк TrueStats за период "
                f"{meta['asked'][0]}…{meta['asked'][1]}; {note_common}")
    else:
        note = (f"размерных строк TS за {meta['asked'][0]}…{meta['asked'][1]} в базе нет — "
                f"размер достанут из vendorCode артикула (по одному на карточку); {note_common}"
                if meta else f"цвет и размер — из vendorCode артикула TS; {note_common}")
    return {"model": _disp(rows), "cabinet": cabinet or "все кабинеты", "n_articles": len(rows),
            "total": agg(rows), "colors": colors, "period_sizes": meta or {}, "note": note}


def unit_economics(conn, flt, search="", limit=300):
    """Таблица для решения «какую цену ставить». Всё из TS, ничего не выводим заново:
    цена до/после СПП, себестоимость (если задана в TS), прибыль/шт, ДРР, оборачиваемость."""
    f = dict(flt)
    f["marketplace"] = f.get("marketplace") or "Ozon"
    rows, meta_p = _load_articles(conn, f, want_meta=True)
    by_model = defaultdict(list)
    for r in rows:
        by_model[art_key(r)].append(r)
    out = []
    for mkey, rs in by_model.items():
        model = _disp(rs)
        if search and search.lower() not in mkey and search.lower() not in model.lower():
            continue
        real, prof = _sum(rs, "realisation"), _sum(rs, "profit")
        oc, sc = _sum(rs, "orders_count"), _sum(rs, "sales_count")
        adv = _sum(rs, "advertising")
        cost_pcs = _sum(rs, "cost_of_sales")
        stock_all = _sum(rs, "stock_all")
        available = _avail(rs)
        sold_days = (sc or 0) / 14.0
        prices_b = [r["price_before_spp"] for r in rs if r["price_before_spp"]]
        prices_a = [r["price_after_spp"] for r in rs if r["price_after_spp"]]
        cost_per = [r["cost_per_piece"] for r in rs if r["cost_per_piece"]]
        cost_w = [(r["cost_per_piece"], r["sales_count"] or 0) for r in rs if r["cost_per_piece"]]
        cost_src = next((r["cost_src"] for r in rs if r.get("cost_src") == "TS cost"), None) or \
            (next((r["cost_src"] for r in rs if r.get("cost_src")), None) or "нет в TS")
        out.append({
            "model": model, "variants": len({r["model"] for r in rs}),
            "colors": len({r["color"] for r in rs if r["color"]}),
            "sizes": len({s for r in rs for s in ([x["size"] for x in (r.get("sizes") or [])]
                      or ([r["size"]] if r.get("size") else []))}), "articles": len(rs),
            "brand": next((r["brand"] for r in rs if r["brand"]), None),
            "group": next((r["group"] for r in rs if r["group"]), None),
            "orders_count": oc, "realisation": real, "sales": _sum(rs, "sales"),
            "sales_count": sc,
            "buyout_pct": round(sc / oc * 100, 1) if oc else None,
            "payout_like": prof, "advertising": adv,
            "drr": round(adv / real * 100, 2) if real else None,
            "commission": _sum(rs, "commission"),
            "commission_share": round((_sum(rs, "commission") or 0) / real * 100, 2) if real else None,
            "price_before_spp": round(sum(prices_b) / len(prices_b), 2) if prices_b else None,
            "price_after_spp": round(sum(prices_a) / len(prices_a), 2) if prices_a else None,
            "cost_per_piece": (round(sum(v * w for v, w in cost_w) / sum(w for _v, w in cost_w), 2)
                               if cost_w and sum(w for _v, w in cost_w) else
                               (round(sum(cost_per) / len(cost_per), 2) if cost_per else None)),
            "cost_src": cost_src,                     # откуда число: колонка TS или производное
            "cost_articles": len(cost_per), "cost_no": len(rs) - len(cost_per),
            "cost_bought": round(sum(v * w for v, w in cost_w), 2) if cost_w else None,
            "cost_of_sales": cost_pcs,
            "profit_per_piece": round(prof / sc, 2) if (prof is not None and sc) else None,
            # база планировщика: выручка на выкупленную штуку = та самая ЦЕНА ДО СПП,
            # по которой TS считает реализацию (глоссарий analytics.py), а не цена после СПП
            "revenue_per_piece": round(real / sc, 2) if (real and sc) else None,
            "margin": round(prof / real * 100, 2) if real else None,
            "cap_cost": _sum(rs, "cap_cost"), "roi": _sum(rs, "roi"),
            "orders_per_day": _sum(rs, "orders_per_day"),
            "abc": "/".join(sorted({(r["abc_profit"] or "?") for r in rs})),
            "unlinked": len([r for r in rs if r["is_linkable"] is False]),
            "stock_all": stock_all, "fbo": _fbo(rs), "fbo_wh": _sum(rows, "fbo_wh") if False else _sum(rs, "fbo_wh"),
            "fbs": _sum(rs, "fbs_stock"), "available": available,
            "in_way_to": _sum(rs, "in_way_to"), "in_way_from": _sum(rs, "in_way_from"),
            "own_wh": _sum(rs, "own_wh"),
            "days_cover": round((available or 0) / sold_days, 1) if sold_days > 0 and available is not None else None,
            "turnover_days": round(sum(r["turnover_days"] for r in rs
                                        if r["turnover_days"] is not None) /
                                   max(1, len([r for r in rs if r["turnover_days"] is not None])), 1)
            if any(r["turnover_days"] is not None for r in rs) else None,
        })
    out.sort(key=lambda x: -(x["realisation"] or 0))
    tot = {k: _sum(out, k) for k in ("orders_count", "realisation", "sales", "sales_count",
                                     "advertising", "payout_like", "stock_all", "fbs",
                                     "in_way_to", "in_way_from", "own_wh")}
    tot["fbo"] = _fbo(rows)
    tot["fbo_wh"] = _sum(rows, "fbo_wh")
    tot["available"] = _avail(rows)
    tot["buyout_pct"] = round(tot["sales_count"] / tot["orders_count"] * 100, 1) if tot["orders_count"] else None
    tot["drr"] = round(tot["advertising"] / tot["realisation"] * 100, 2) if tot["realisation"] else None
    return {"rows": out[:limit], "n": len(out), "totals": tot, "period_sizes": meta_p or {},
            "marketplace": f["marketplace"],
            "note": "себестоимость берём из TS (поле cost строки артикула): если в TS она не "
                    "заполнена — здесь прочерк, а не ноль. Инструмента ведения себестоимости в MVD нет."}


def filters_view(conn):
    cabs = cabinets(conn)
    br = [r["brand"] for r in _rows(conn,
         "SELECT DISTINCT brand FROM ts_products WHERE TRIM(COALESCE(brand,''))<>''")]
    gr = [r["group_effective"] for r in _rows(conn,
         "SELECT DISTINCT COALESCE(NULLIF(TRIM(m.group_name),''),NULLIF(TRIM(p.group_name),''))"
         " AS group_effective FROM ts_products p LEFT JOIN map_article_group m ON m.article=p.article"
         " AND (m.account_id=p.account_id OR m.account_id=0)"
         " WHERE group_effective IS NOT NULL")]
    return {"cabinets": cabs,
            "marketplaces": sorted({c["marketplace"] for c in cabs}),
            "brands_acc": sorted({c["brand"] for c in cabs}),
            "brands_product": sorted(br), "groups": sorted(gr)}
