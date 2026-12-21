# -*- coding: utf-8 -*-
"""MVD · L1 — кабинетные API: то, чего не даёт TrueStats.

TS — про деньги и склад. Поведение карточки (показы, переходы, корзины, позиция) живёт
только в API самой площадки, поэтому здесь:
  · реестр кабинетов: ярлык, бренд, ЮРЛИЦО — сверено с seller-info площадки (не на глаз);
  · cab_funnel: исторический ряд по метрикам карточек, одна строка = день × SKU × метрика.

Только read-only ручки. Ключи — из dop/.env, никогда не печатаются. Ответы складываем
в data/raw/cab/ как доказательство происхождения (правило агента №7, №10).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode
from datetime import date, datetime, timedelta

OZON_URL = "https://api-seller.ozon.ru"
WB_COMMON = "https://common-api.wildberries.ru"
RAW_DIR = os.environ.get("MVD_RAW_DIR") or "data/raw/cab"

# метрика Ozon → наше имя. Подтверждено живым зондом 07.12: эти четыре + revenue отдают
# числа; position_index / position_gmv / put_items / basket_count API отвергает (400).
OZON_ANALYTICS = [
    ("hits_view", "views"),                     # показы карточки
    ("session_view", "sessions"),               # переходы в карточку
    ("session_view_search", "sessions_search"),  # переходы из поиска
    ("hits_tocart", "tocart"),                   # добавления в корзину
    ("ordered_units", "orders_units"),           # заказы (шт) — сверяется с TS, не заменяет его
    ("revenue", "analytics_revenue"),            # выручка по данным кабинета
    ("returns", "returns_units"),
]
OZON_CABINETS = [      # slug, client_id TS-аккаунт, бренд
    ("monill", "2321984", "10314", "Monill"),
    ("detsky_boom", "331444", "10720", "Boom Club"),
    ("vioteks", "2262664", "10721", "Viotex"),
]


def env_keys(path="dop/.env"):
    """Ключи площадок из файла проекта. Пустой файл → пустой словарь, падения нет."""
    if not os.path.exists(path):
        return {}
    txt = open(path, encoding="utf-8").read()
    d = {m.group(1): m.group(2).strip().strip('"') for m in
         re.finditer(r"^([A-Z0-9_]+)=(.*)$", txt, re.M)}
    return {k: v for k, v in d.items() if v}


def _http(url, headers, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        raw = e.read()[:600].decode("utf-8", "ignore")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"message": raw}
    except Exception as e:                                    # сеть/таймаут — статус, не исключение
        return 0, {"message": f"{type(e).__name__}: {e}"}


def _save_raw(kind, name, payload):
    d = os.path.join(RAW_DIR, kind)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f"{datetime.now():%Y%m%d_%H%M%S}_{name}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    return p


# ══ реестр кабинетов ══════════════════════════════════════════════════════
def verify_wb(path="dop/.env", conn=None):
    """ООО и товарный знак каждого WB-кабинета — из seller-info (первоисточник).
    Это единственный честный способ назвать кабинет: имена в TS («Boom Сlub» с кириллической
    «С») сами по себе не доказывают юрлицо."""
    kv = env_keys(path)
    out = []
    for i in ("1", "2", "3"):
        tk = kv.get(f"WB_TOKEN_{i}")
        nm = kv.get(f"WB_NAME_{i}")
        if not tk or not nm:
            continue
        code, body = _http(WB_COMMON + "/api/v1/seller-info", {"Authorization": tk})
        # товарный знак из seller-info — то, что связывает токен с аккаунтом TS:
        # «МОНИЛ»→Monill, «Boom Club»→Boom Club, «Торговый Дом Виотекс»→Viotex
        rec = {"marketplace": "WB", "env_name": nm, "legal_entity": None, "tin": None,
               "trademark": None, "sid": None, "http": code, "checked_at": datetime.now().isoformat(timespec="seconds")}
        if code == 200 and isinstance(body, dict):
            rec.update(legal_entity=body.get("name"), tin=str(body.get("tin") or ""),
                       trademark=body.get("tradeMark"), sid=body.get("sid"))
        else:
            rec["error"] = str(body.get("message") or body)[:160]
        out.append(rec)
        if conn is not None:
            import views as _V
            brand = _V.cabinet_brand(rec["trademark"] or nm)
            rec["brand"] = brand
            hit = None
            for a in conn.execute("SELECT id, name FROM ts_accounts WHERE marketplace='WB'"):
                if _V.cabinet_brand(a["name"]) == brand:
                    hit = a
                    break
            rec["account_id"] = str(hit["id"]) if hit else None
            rec["ts_name"] = hit["name"] if hit else None
            if hit:                       # строка уже создана ensure_registry из фасетов TS
                _registry_upsert(conn, {"marketplace": "WB", "ts_name": hit["name"],
                                        "label": _V.cabinet_label(brand, "WB"), "brand": brand,
                                        "account_id": rec["account_id"],
                                        "legal_entity": rec["legal_entity"], "tin": rec["tin"],
                                        "trademark": rec["trademark"],
                                        "source": ("WB seller-info · имя токена: %s" % nm)
                                                  if rec["http"] == 200 else "проверка не удалась",
                                        "note": rec.get("error")})
        time.sleep(0.6)
    return out


def _registry_upsert(conn, rec):
    conn.execute("""INSERT INTO cab_registry(marketplace, ts_name, label, brand, legal_entity, tin,
                        trademark, account_id, source, note, updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(marketplace, ts_name) DO UPDATE SET
                      label=COALESCE(NULLIF(excluded.label,''), cab_registry.label),
                      brand=COALESCE(NULLIF(excluded.brand,''), cab_registry.brand),
                      account_id=COALESCE(NULLIF(excluded.account_id,''), cab_registry.account_id),
                      legal_entity=COALESCE(NULLIF(excluded.legal_entity,''), cab_registry.legal_entity),
                      tin=COALESCE(NULLIF(excluded.tin,''), cab_registry.tin),
                      trademark=COALESCE(NULLIF(excluded.trademark,''), cab_registry.trademark),
                      source=excluded.source, note=excluded.note, updated_at=excluded.updated_at""",
                 (rec["marketplace"], rec.get("ts_name"), rec.get("label"), rec.get("brand"),
                  rec.get("legal_entity") or "", rec.get("tin") or "", rec.get("trademark") or "",
                  str(rec.get("account_id") or ""), rec.get("source"), rec.get("note"),
                  datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def seed_registry(conn, ts_accounts, mp_of):
    """Заполнить реестр из фасетов TS: ts_name, ярлык, бренд, account_id.
    Юрлицо остаётся пустым, пока его не подтвердит API кабинета (verify_wb)."""
    import views as _V
    for a in ts_accounts:
        _registry_upsert(conn, {"marketplace": mp_of.get(str(a["id"]), a.get("marketplace")),
                                "ts_name": a["name"],
                                "label": _V.cabinet_label(a["name"], mp_of.get(str(a["id"]), a.get("marketplace"))),
                                "brand": _V.cabinet_brand(a["name"]),
                                "account_id": str(a["id"]), "source": "TrueStats facets + ярлык MVD"})
    return registry(conn)


def unverified_markets(conn):
    """Что проверить не удалось и почему — показываем прямо в интерфейсе, а не молчим."""
    out = []
    kv = env_keys()
    if not kv.get("YM_API_KEY"):
        out.append("Яндекс Маркет: ключа нет в dop/.env")
    else:
        code, body = _http("https://api.partner.market.yandex.ru/v2/campaigns",
                           {"Authorization": "Bearer " + kv["YM_API_KEY"]})
        if code != 200:
            out.append(f"Яндекс Маркет: токен не принят (HTTP {code}: {str(body.get('errors') or body.get('message'))[:70]})")
    empty = [dict(zip([d[0] for d in cur.description], r))
             for cur in [conn.execute("SELECT marketplace, ts_name, label, account_id FROM cab_registry "
                                      "WHERE COALESCE(legal_entity,'')=''")] for r in cur.fetchall()]
    for x in empty:
        if x["marketplace"] == "Ozon":
            out.append(f'Ozon · {x["label"] or x["ts_name"]}: юрлицо не подтверждено — '
                       f'/v2/company/info и /v1/company/info отдают 404 на этом ключе')
        elif x["marketplace"] == "YM":
            out.append(f'Яндекс Маркет · {x["label"] or x["ts_name"]}: токен не принят — юрлицо не подтверждено')
        else:
            out.append(f'WB · {x["label"] or x["ts_name"]}: токена этого кабинета в dop/.env нет')
    return sorted(set(out))


def ensure_registry(conn):
    """Засеять/обновить реестр по фасетам TS. Юрлица, подтверждённые verify_wb, не затираются
    (upsert бережёт непустые legal_entity/tin/trademark)."""
    acc = [dict(zip([d[0] for d in cur.description], r))
           for cur in [conn.execute("SELECT id, name, marketplace FROM ts_accounts")] for r in cur.fetchall()]
    if not acc:
        return registry(conn)
    return seed_registry(conn, acc, {a["id"]: a["marketplace"] for a in acc})


def registry(conn):
    rows = [dict(zip([d[0] for d in cur.description], r))
            for cur in [conn.execute("SELECT * FROM cab_registry ORDER BY marketplace, brand, ts_name")]
            for r in cur.fetchall()]
    return {"rows": rows, "n": len(rows)}


# ══ Ozon: исторический ряд по карточкам ════════════════════════════════════
def ozon_pull(client_id, api_key, date_from, date_to, max_pages=40, sleep=1.15,
              metrics=None, conn=None):
    """Одна страница за раз, offset-пагинация (взято из вашего ozon_api.analytics_data).
    Ответ каждой страницы — в data/raw/cab/ozon/. Строки кладём в cab_funnel в длинном виде."""
    metrics = metrics or OZON_ANALYTICS
    import oauth as OV
    hdr = OV.headers(conn, client_id, api_key) if conn else \
        {"Client-Id": str(client_id), "Api-Key": api_key, "Content-Type": "application/json"}
    names = [m[0] for m in metrics]
    rows, offset, pages, stopped = [], 0, 0, None
    while pages < max_pages:
        pages += 1
        for attempt in range(4):                      # 429 у Ozon бывает на ровном месте
            code, body = _http(OZON_URL + "/v1/analytics/data", hdr, {
                "date_from": date_from, "date_to": date_to, "metrics": names,
                "dimension": ["sku", "day"], "limit": 1000, "offset": offset})
            if code != 429:
                break
            time.sleep(4 + 4 * attempt)
        _save_raw("ozon", f"{client_id}_p{pages}_{offset}", {"http": code, "body": body})
        if code != 200:
            stopped = f"HTTP {code}: {str(body)[:140]}"
            break
        data = (body.get("result") or {}).get("data") or []
        for r in data:
            dims = r.get("dimensions") or []
            if len(dims) < 2:
                continue
            sku, day = str(dims[0].get("id")), str(dims[1].get("id"))[:10]
            vals = r.get("metrics") or []
            for i, (_m, key) in enumerate(metrics):
                v = vals[i] if i < len(vals) else None
                rows.append((day, "Ozon", str(client_id), sku, key,
                             float(v) if v not in (None, "") else None, dims[0].get("name")))
        if len(data) < 1000:
            break
        offset += 1000
        time.sleep(sleep)
    ins = 0
    if conn is not None and rows:
        conn.executemany("""INSERT INTO cab_funnel(day, marketplace, account_id, nm_id, metric, value, name)
                           VALUES(?,?,?,?,?,?,?) ON CONFLICT(day, marketplace, account_id, nm_id, metric)
                           DO UPDATE SET value=excluded.value, name=excluded.name""", rows)
        conn.commit()
        ins = len(rows)
    return {"client_id": client_id, "rows_raw": len(data) if rows else 0, "values": ins,
            "pages": pages, "window": [date_from, date_to], "stopped": stopped}


def sync_cards(conn, days=14, path="dop/.env", sleep=1.15):
    """Прогулка по Ozon-кабинетам окнами по 7 дней (дальше 30 дней API не отдаёт одним
    запросом). Возвращает протокол: сколько строк, где встали."""
    kv = env_keys(path)
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=max(1, days) - 1)
    log, total = [], 0
    for slug, cid, acc, brand in OZON_CABINETS:
        key = kv.get(f"OZON_{slug.upper()}_API_KEY")
        if not key:
            log.append({"client_id": cid, "brand": brand, "skipped": "ключа нет в dop/.env"})
            continue
        d0 = start
        while d0 <= end:
            d1 = min(d0 + timedelta(days=6), end)
            r = ozon_pull(cid, key, d0.isoformat(), d1.isoformat(), sleep=sleep, conn=conn)
            r["brand"] = brand
            r["account_id"] = acc
            log.append(r)
            total += r["values"]
            d0 = d1 + timedelta(days=1)
        conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('ozon_last_run',?)",
                     (datetime.now().isoformat(timespec="seconds"),))
        conn.commit()
    return {"rows": total, "calls": len(log), "window": [start.isoformat(), end.isoformat()],
            "log": log}



def forecast(series, key, horizon=7):
    """Линейный тренд × коэффициент дня недели по загруженному ряду (оценка, не факт)."""
    pts = [(i, r.get(key)) for i, r in enumerate(series) if r.get(key) is not None]
    if len(pts) < 4:
        return None
    n = len(pts)
    sx = sum(p[0] for p in pts) / n
    sy = sum(p[1] for p in pts) / n
    den = sum((p[0] - sx) ** 2 for p in pts)
    b = sum((p[0] - sx) * (p[1] - sy) for p in pts) / den if den else 0.0
    a = sy - b * sx
    ratio = {}
    for i, v in pts:
        t = a + b * i
        if t > 0:
            wd = datetime.strptime(series[i]["day"], "%Y-%m-%d").weekday()
            ratio.setdefault(wd, []).append(v / t)
    last_i, last_day = pts[-1][0], datetime.strptime(series[-1]["day"], "%Y-%m-%d").date()
    out = []
    for h in range(1, horizon + 1):
        day = last_day + timedelta(days=h)
        base = a + b * (last_i + h)
        rs = ratio.get(day.weekday())
        k = sum(rs) / len(rs) if rs else 1.0
        out.append({"day": day.isoformat(), "value": round(max(base * min(max(k, 0.5), 2.0), 0), 2)})
    return {"points": out, "slope": round(b, 2)}


# ══ витрина: что набралось ════════════════════════════════════════════════
# ══ Wildberries: воронка продаж карточки (Контент-аналитика) ═══════════════
# WB отдаёт по карточке: visits (показы карточки), cartSum (добавления в корзину),
# orderCount (заказано шт), vol (заказано ₽). Отдельной метрики «переходы из поиска»
# в свободном доступе нет — её не выдумываем. Ответы складываем в data/raw/cab/wb/.
WB_METRICS = [("visits", "views"), ("cartSum", "tocart"), ("orderCount", "orders_units"),
              ("vol", "analytics_revenue")]
WB_PERIODS = [(7, "last7"), (14, "last14"), (30, "last30"), (60, "last60"), (90, "last90")]


def _wb_period(frm, to):
    n = (date.fromisoformat(to) - date.fromisoformat(frm)).days + 1
    for lim, name in WB_PERIODS:
        if n <= lim:
            return name
    return "last90"


def _wb_rows(payload):
    """Толергентный разбор: v1/v2 отдают либо item с details[] по дням, либо плоский item."""
    data = payload.get("data") or payload.get("result") or payload.get("items") or []
    if isinstance(data, dict):
        data = data.get("items") or data.get("data") or []
    for it in data or []:
        if not isinstance(it, dict):
            continue
        sku = str(it.get("nmID") or it.get("nm_id") or it.get("id") or "").strip()
        name = it.get("subjectName") or it.get("brandName") or it.get("name") or ""
        days = it.get("details") or it.get("history") or [it]
        for d in days or []:
            if not isinstance(d, dict):
                continue
            day = str(d.get("date") or d.get("day") or it.get("date") or "")[:10]
            for src, dst in WB_METRICS:
                v = d.get(src, it.get(src))
                if v not in (None, ""):
                    yield day, sku, dst, float(v), name


WB_API = "https://seller-analytics-api.wildberries.ru"
WB_V3_MAP = {"openCount": "sessions", "cartCount": "tocart", "orderCount": "orders_units",
             "orderSum": "analytics_revenue"}          # v3 не отдаёт показы — не выдумываем их


def _wb_accounts(conn, rec):
    """Ключ WB → TS-аккаунты кабинета. Ищем по ИНН из реестра (он приходит из seller-info),
    иначе — по названию. Ничего не угадываем: если не нашли, тянем все WB-артикулы."""
    tin = str(rec.get("tin") or rec.get("secret") or "").strip()
    label = str(rec.get("label") or "").strip().lower()
    acc = [str(r[0]) for r in conn.execute(
        "SELECT account_id FROM cab_registry WHERE marketplace='WB' AND account_id<>'' "
        "AND (?<>'' AND tin=?) UNION SELECT account_id FROM cab_registry WHERE marketplace='WB' "
        "AND account_id<>'' AND lower(label)=?", (tin, tin, label)) if r[0] not in (None, "", "-")]
    return sorted(set(acc))


def wb_pull_v3(conn, rec, date_from, date_to, top=100, sleep=21.0):
    """Воронка WB по v3 (seller-analytics-api): /sales-funnel/products/history — по дням.

    Ограничения площадки, они же в протоколе: history отдаёт не больше последней недели,
    в одном запросе не больше 20 nmID, а токен — 3 запроса в минуту. Поэтому берём
    топ-N карточек по реализации из TS и идём пачками по 20.
    """
    key = rec.get("api_key") or ""
    slug = rec.get("slug") or "wb"
    account = str(rec.get("client_id") or f"wb:{slug}")
    if not key:
        return {"ok": False, "values": 0, "note": "ключа нет", "routes": []}
    accs = _wb_accounts(conn, rec)
    if accs:
        qm = ",".join("?" * len(accs))
        nm = [str(r[0]) for r in conn.execute(
            f"SELECT article FROM ts_products WHERE marketplace='WB' AND account_id IN ({qm}) "
            f"AND CAST(article AS INTEGER) > 0 ORDER BY realisation DESC LIMIT ?", accs + [top])]
    else:
        nm = [str(r[0]) for r in conn.execute(
            "SELECT article FROM ts_products WHERE marketplace='WB' AND CAST(article AS INTEGER) > 0 "
            "ORDER BY realisation DESC LIMIT ?", (top,))]
    if not nm:
        return {"ok": False, "values": 0, "note": "в TS нет WB-артикулов, чтобы запросить воронку",
                "routes": [], "accounts": accs}
    hdr = {"Authorization": key, "Content-Type": "application/json"}
    # history: WB отдаёт только последнюю неделю ОТ СЕГОДНЯ — окно режем честно
    today = date.today()
    d_to = min(date.fromisoformat(date_to), today)
    d_from = max(date.fromisoformat(date_from), today - timedelta(days=6))
    if d_from > d_to:
        return {"ok": False, "values": 0, "days": [], "skus": len(nm), "accounts": accs,
                "note": f"WB отдаёт дневную воронку только за последние 7 дней: {date_from}→{date_to} "
                        f"вне окна {str(today - timedelta(days=6))}→{today}",
                "routes": ["v3 history не запрашивалась: период глубже недели"]}
    asked_wider = d_from.isoformat() != date_from or d_to.isoformat() != date_to
    wrote, days, tried = 0, set(), []
    for i in range(0, len(nm), 20):
        batch = [int(x) for x in nm[i:i + 20]]
        body = {"selectedPeriod": {"start": d_from.isoformat(), "end": d_to.isoformat()},
                "nmIds": batch, "aggregationLevel": "day"}
        code, resp = _http(WB_API + "/api/analytics/v3/sales-funnel/products/history", hdr, body)
        _save_raw("wb", f"{slug}_v3_history_{code}_{i}", {"http": code, "request": body,
                                                          "answer": resp if code != 200 else "…"})
        if code != 200:
            tried.append(f"v3 history → HTTP {code} · {str(resp)[:140]}")
            break
        rows = []
        for item in (resp or []):
            prod = item.get("product") or {}
            sku = str(prod.get("nmId") or "")
            name = prod.get("vendorCode") or prod.get("title") or ""
            for h in item.get("history") or []:
                day = str(h.get("date") or "")[:10]
                if len(day) != 10:
                    continue
                days.add(day)
                for src, dst in WB_V3_MAP.items():
                    v = h.get(src)
                    if v is None:
                        continue
                    rows.append((day, "Wildberries", account, sku, dst, float(v), name))
        if rows:
            conn.executemany("""INSERT INTO cab_funnel(day, marketplace, account_id, nm_id, metric, value, name)
                                VALUES(?,?,?,?,?,?,?) ON CONFLICT(day, marketplace, account_id, nm_id, metric)
                                DO UPDATE SET value=excluded.value, name=excluded.name""", rows)
            conn.commit()
            wrote += len(rows)
        if i + 20 < len(nm):
            time.sleep(sleep)                       # 3 запроса в минуту на личный токен
    tried.append(f"v3 history {d_from}→{d_to} · карточек {len(nm)} · значений {wrote}"
                 + (" · окно ограничено последней неделей (лимит API)" if asked_wider else ""))
    return {"ok": wrote > 0, "values": wrote, "days": sorted(days), "skus": len(nm),
            "accounts": accs, "note": tried[-1], "routes": tried}


def wb_pull(conn, rec, date_from, date_to, max_pages=10, sleep=1.2):
    """Проба дневной ручки (detail/history), при отказе — агрегат за период (detail).
    Ничего не додумываем: какой ответ такой и protokol."""
    import keys as K
    key = rec.get("api_key") or ""
    slug = rec.get("slug") or "wb"
    account = str(rec.get("client_id") or f"wb:{slug}")
    if not key:
        return {"marketplace": "Wildberries", "account": slug, "values": 0,
                "stopped": "ключа нет", "routes": []}
    v3 = wb_pull_v3(conn, rec, date_from, date_to)
    if v3.get("values"):
        conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('wb_last_run',?)",
                     (datetime.now().isoformat(timespec="seconds"),))
        conn.commit()
        return {"marketplace": "Wildberries", "account": slug, "values": v3["values"],
                "days": v3.get("days"), "skus": v3.get("skus"), "stopped": "",
                "routes": v3["routes"] + ["старые nm-report не понадобились"]}
    hdr = {"Authorization": key, "Content-Type": "application/json"}
    fields = ["nmID", "subjectName", "brandName"] + [m[0] for m in WB_METRICS]
    routes = [("/api/v2/nm-report/detail/history",
               {"fields": ["date"] + fields,
                "filters": {"dateFrom": date_from, "dateTo": date_to,
                            "pg": {"limit": 100, "page": 1}}}, "day"),
              ("/api/v2/nm-report/detail",
               {"fields": fields,
                "filters": {"period": _wb_period(date_from, date_to),
                            "pg": {"limit": 100, "page": 1}}}, "period")]
    tried, wrote, pages = [], 0, 0
    for path, body, grain in routes:
        page = 0
        while page < max_pages:
            page += 1
            body = json.loads(json.dumps(body))            # копия: правим pg.page
            body["filters"]["pg"]["page"] = page
            code, resp = _http(WB_CONTENT + path, hdr, body)
            _save_raw("wb", f"{slug}_{path.rsplit('/', 1)[-1]}_{code}",
                      {"http": code, "request": body, "answer": resp})
            note = f"{path} → HTTP {code}"
            if code != 200:
                tried.append(note + (f" · {str(resp)[:120]}" if page == 1 else ""))
                break
            rows = []
            for day, sku, metric, val, name in _wb_rows(resp if isinstance(resp, dict) else {}):
                if not sku or not day or len(day) != 10:
                    continue
                if grain == "period":
                    day = date_to                          # агрегат за период — день неизвестен
                rows.append((day, "Wildberries", account, sku, metric, val, name))
            if rows:
                conn.executemany("""INSERT INTO cab_funnel(day, marketplace, account_id, nm_id,
                                    metric, value, name) VALUES(?,?,?,?,?,?,?)
                                    ON CONFLICT(day, marketplace, account_id, nm_id, metric)
                                    DO UPDATE SET value=excluded.value, name=excluded.name""", rows)
                conn.commit()
                wrote += len(rows)
            pages += page
            got = len(resp.get("data") or resp.get("result") or []) if isinstance(resp, dict) else 0
            if grain == "period" or got < 100:
                tried.append(note + (f" · {got} карточек" if got else ""))
                break
            time.sleep(sleep)
        if wrote:
            break                                          # дневная ручка сработала — агрегат не нужен
    conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('wb_last_run',?)",
                 (datetime.now().isoformat(timespec="seconds"),))
    conn.commit()
    return {"marketplace": "Wildberries", "account": slug, "label": rec.get("label") or slug,
            "values": wrote, "pages": pages, "window": [date_from, date_to],
            "routes": tried, "stopped": None if wrote else (tried[-1] if tried else "пусто")}


# ══ Яндекс Маркет: отчёт «Аналитика продаж» (asink-задача + выгрузка) ═══════
# Метрики отчёта: shows (показы моих товаров), clicks (клики), toCart (в корзину),
# orderItems (заказано шт). Ручка асинхронная: generate → info → download,
# лимит без подписки: 1 отчёт за 10 минут.
YM_URL = "https://api.partner.market.yandex.ru"      # раньше константы не было → NameError, ЯМ не качался
YM_METRICS = [("shows", "views"), ("clicks", "sessions"), ("toCart", "tocart"),
              ("orderItems", "orders_units"), ("orderItemsTotalAmount", "analytics_revenue")]


def _ym_hdr(rec):
    key = (rec.get("api_key") or "").strip()
    if key.startswith("y0") or "." in key:                 # OAuth-токен Яндекса
        return {"Authorization": "OAuth " + key, "Content-Type": "application/json"}
    return {"Api-Key": key, "Content-Type": "application/json"}


def ym_pull(conn, rec, date_from, date_to, poll_sleep=6, max_polls=15, quiet=False):
    import keys as K
    key = rec.get("api_key") or ""
    slug = rec.get("slug") or "ym"
    bid = str(rec.get("secret") or "").strip()
    cid = str(rec.get("client_id") or "").strip()
    account = cid or f"ym:{slug}"
    if not key:
        return {"marketplace": "Яндекс Маркет", "account": slug, "values": 0, "stopped": "ключа нет"}
    last = (conn.execute("SELECT value FROM cab_sync_state WHERE key='ym_last_generate'")
            .fetchone() or [None])[0]
    if last:
        try:
            age = (datetime.now() - datetime.fromisoformat(last)).total_seconds()
            if age < 600 and not quiet:
                return {"marketplace": "Яндекс Маркет", "account": slug, "values": 0,
                        "stopped": f"отчёт уже запрашивали {int(age / 60)} мин назад: "
                                   "лимит Яндекса 1 отчёт / 10 мин"}
        except ValueError:
            pass
    hdr = _ym_hdr(rec)
    # grouping=OFFERS — строки по товарам (нам нужен offerId × день), format=JSON — ZIP с
    # JSON-листами. Регистр важен: format=json даёт 400 «expected type ReportFormatType».
    body = {"dateFrom": date_from, "dateTo": date_to, "grouping": "OFFERS"}
    # ЯМ требует РОВНО ОДИН идентификатор: «Both businessId and campaignId are specified» → 400.
    # Бизнес (кабинет) предпочтительнее: покрывает все магазины кабинета.
    if bid:
        body["businessId"] = int(bid) if bid.isdigit() else bid
    elif cid:
        body["campaignId"] = int(cid) if cid.isdigit() else cid
    code, gen = _http(YM_URL + "/v2/reports/shows-sales/generate?format=JSON", hdr, body)
    _save_raw("ym", f"{slug}_generate_{code}", {"http": code, "request": body, "answer": gen})
    rid = (gen or {}).get("reportId") or ((gen or {}).get("result") or {}).get("reportId")
    if code != 200 or not rid:
        return {"marketplace": "Яндекс Маркет", "account": slug, "values": 0,
                "stopped": f"generate → HTTP {code}: {str(gen)[:150]}"}
    conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('ym_last_generate',?)",
                 (datetime.now().isoformat(timespec="seconds"),))
    conn.commit()
    # статус и ссылка: POST /v3/businesses/{businessId}/reports/info, тело {"reportIds":[…]}
    url, status, sub = None, None, None
    for _ in range(max_polls):
        time.sleep(poll_sleep)
        if bid:
            code, info = _http(f"{YM_URL}/v3/businesses/{bid}/reports/info", hdr, {"reportIds": [rid]})
            reps = ((info or {}).get("result") or {}).get("reports") or []
            r = (reps[0].get("report") if reps else {}) or {}
        else:
            code, info = _http(f"{YM_URL}/v2/reports/info/{rid}", hdr, {})
            r = (info or {}).get("result") or {}
        status, sub = r.get("status"), r.get("subStatus")
        url = r.get("file") or r.get("url")
        if url or (status or "").upper() in ("DONE", "FAILED"):
            break
    if not url:
        return {"marketplace": "Яндекс Маркет", "account": slug, "values": 0,
                "stopped": f"отчёт не готов (status={status or '—'}, subStatus={sub or '—'}) — ссылка не выдана"}
    blob = _download_bytes(url)
    zp = os.path.join(RAW_DIR, "ym", f"{datetime.now():%Y%m%d_%H%M%S}_{slug}_report.zip")
    os.makedirs(os.path.dirname(zp), exist_ok=True)
    with open(zp, "wb") as f:
        f.write(blob)
    rows = _ym_rows_from_report(blob, date_to, account)
    if rows:
        conn.executemany("""INSERT INTO cab_funnel(day, marketplace, account_id, nm_id, metric, value, name)
                           VALUES(?,?,?,?,?,?,?) ON CONFLICT(day, marketplace, account_id, nm_id, metric)
                           DO UPDATE SET value=excluded.value, name=excluded.name""", rows)
        conn.commit()
    conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('ym_last_run',?)",
                 (datetime.now().isoformat(timespec="seconds"),))
    conn.commit()
    return {"marketplace": "Яндекс Маркет", "account": slug, "label": rec.get("label") or slug,
            "values": len(rows), "report_id": rid, "window": [date_from, date_to],
            "raw": zp, "stopped": None if rows else f"отчёт пришёл пустым (status={status}, subStatus={sub})"}


def _download_bytes(url: str, timeout: int = 90) -> bytes:
    """Ссылка на готовый отчёт живёт 60 минут — качаем сразу и сохраняем байты."""
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def _ym_day(value, fallback: str) -> str:
    """ЯМ отдаёт день как ДД-ММ-ГГГГ (реже ГГГГ-ММ-ДД или ДД.ММ.ГГГГ).

    В базе день обязан быть ISO ГГГГ-ММ-ДД: иначе подневные суммы и графики за период
    не сойдутся — строки просто не попадут в выбранный диапазон.
    """
    s = str(value or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    for sep in ("-", "."):
        parts = s.split(sep)
        if len(parts) == 3 and len(parts[0]) == 2 and len(parts[2]) == 4:
            d, m, y = parts
            if d.isdigit() and m.isdigit() and y.isdigit():
                return f"{y}-{m}-{d}"
    return fallback


def _ym_rows_from_report(blob: bytes, date_to: str, account: str) -> list:
    """Отчёт ЯМ приходит ZIP-архивом (JSON/CSV) или XLSX. Достаём строки день × offerId."""
    import io
    import zipfile
    objs = []
    if zipfile.is_zipfile(io.BytesIO(blob)):
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            for nm in z.namelist():
                if nm.lower().endswith(".json"):
                    try:
                        objs.append(json.loads(z.read(nm).decode("utf-8", "ignore")))
                    except json.JSONDecodeError:
                        continue
    else:
        try:
            objs.append(json.loads(blob.decode("utf-8", "ignore")))
        except json.JSONDecodeError:
            return []
    found = []

    def walk(x):
        if isinstance(x, dict):
            if "offerId" in x:
                found.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for o in objs:
        walk(o)
    rows = []
    for ln in found:
        day = _ym_day(ln.get("day") or ln.get("date"), date_to)
        sku = str(ln.get("offerId") or "").strip()
        if not sku:
            continue
        for src, dst in YM_METRICS:
            v = ln.get(src)
            if v not in (None, ""):
                try:
                    rows.append((day if len(day) == 10 else date_to, "Яндекс Маркет", account, sku,
                                 dst, float(v), str(ln.get("offerName") or "")[:180]))
                except (TypeError, ValueError):
                    continue
    return rows


# ══ окно синхронизации по всем активным ключам ═════════════════════════════
def windows(start, end, size=7):
    """Дробим окно: Ozon отдаёт не больше 30 дней одним запросом, дробим по 7."""
    d0 = start
    while d0 <= end:
        d1 = min(d0 + timedelta(days=size - 1), end)
        yield d0, d1
        d0 = d1 + timedelta(days=1)


def sync_window(conn, frm, to, mps=None, sleep=1.15, log=None):
    """Тянем карточную историю по всем активным ключам площадок (или только mps)."""
    import keys as K
    out, total, calls = [], 0, 0
    start, end = date.fromisoformat(frm), date.fromisoformat(to)
    for rec in K.active_keys(conn):
        mp = K.norm_mp(rec["marketplace"])
        if mps and mp not in {K.norm_mp(m) for m in mps}:
            continue
        if mp == "Ozon":
            d0 = start
            while d0 <= end:
                d1 = min(d0 + timedelta(days=6), end)
                r = ozon_pull(rec.get("client_id"), rec.get("api_key"), d0.isoformat(),
                              d1.isoformat(), sleep=sleep, conn=conn)
                r.update(marketplace="Ozon", label=rec.get("label") or rec.get("slug"))
                calls += r["pages"]
                d0 = d1 + timedelta(days=1)
                out.append(r)
                total += r["values"]
                if log is not None:
                    log.append(f"Ozon {r['label']} {r['window'][0]}→{r['window'][1]}: "
                               f"{r['values']} значений" + (f" · {r['stopped']}" if r["stopped"] else ""))
        elif mp == "Wildberries":
            r = wb_pull(conn, rec, frm, to, sleep=sleep)
            out.append(r)
            total += r["values"]
            calls += max(1, r.get("pages", 1))
            if log is not None:
                log.append(f"WB {r['label']}: {r['values']} значений · " +
                           ("; ".join(r.get("routes") or []) or "ok"))
        else:
            r = ym_pull(conn, rec, frm, to)
            out.append(r)
            total += r["values"]
            calls += 2
            if log is not None:
                log.append(f"ЯМ {r['label']}: {r['values']} значений" +
                           (f" · {r['stopped']}" if r["stopped"] else ""))
    conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('cards_last_run',?)",
                 (datetime.now().isoformat(timespec="seconds"),))
    conn.commit()
    return {"rows": total, "calls": calls, "window": [frm, to], "log": out}


# ══ витрина: что набралось (окно = выбранный период) ═══════════════════════
SERIES_KEYS = ("views", "sessions", "sessions_search", "tocart", "orders_units",
               "analytics_revenue", "returns_units")


def _pivot(conn, mp, days, account=None):
    if not days:
        return []
    qm = ",".join("?" * len(days))
    where, p = "marketplace=? AND day IN (" + qm + ")", [mp] + list(days)
    if account:
        where, p = where + " AND account_id=?", p + [str(account)]
    piv = {}
    for day, nm, metric, val, name in conn.execute(
            f"SELECT day, nm_id, metric, value, name FROM cab_funnel WHERE {where}", p):
        r = piv.setdefault((day, nm), {"day": day, "sku": nm, "name": name})
        r[metric] = val
    return list(piv.values())


def _aggregate(rows):
    daily, per_sku = {}, {}
    for r in rows:
        d = daily.setdefault(r["day"], {k: None for k in SERIES_KEYS})
        s = per_sku.setdefault(r["sku"], {"sku": r["sku"], "name": r["name"], "days": set()})
        for k in SERIES_KEYS:
            if r.get(k) is not None:
                d[k] = (d[k] or 0) + r[k]
                s[k] = (s.get(k) or 0) + r[k]
        s["days"].add(r["day"])
    series = [{"day": k, **v,
               "ctr": round(v["sessions"] / v["views"] * 100, 2) if v.get("views") and v.get("sessions") else None,
               "cart_rate": round(v["tocart"] / v["sessions"] * 100, 2) if v.get("sessions") and v.get("tocart") else None}
              for k, v in sorted(daily.items())]
    sums = {k: sum((x.get(k) or 0) for x in daily.values()) for k in SERIES_KEYS}
    sums["ctr"] = round(sums["sessions"] / sums["views"] * 100, 2) if sums["views"] else None
    sums["cart_rate"] = round(sums["tocart"] / sums["sessions"] * 100, 2) if sums["sessions"] else None
    sums["order_rate"] = round(sums["orders_units"] / sums["tocart"] * 100, 2) if sums["tocart"] else None
    top = []
    for s in per_sku.values():
        s["days"] = len(s["days"])
        s["ctr"] = round(s["sessions"] / s["views"] * 100, 2) if s.get("views") and s.get("sessions") else None
        s["cart_rate"] = round(s["tocart"] / s["sessions"] * 100, 2) if s.get("sessions") and s.get("tocart") else None
        s["order_rate"] = round(s["orders_units"] / s["sessions"] * 100, 2) if s.get("sessions") and s.get("orders_units") else None
        top.append(s)
    top.sort(key=lambda x: -(x.get("views") or 0))
    return series, sums, top


MP_IN = {"Ozon": "Ozon", "WB": "Wildberries", "Wildberries": "Wildberries",
         "YM": "Яндекс Маркет", "Yandex": "Яндекс Маркет", "Яндекс Маркет": "Яндекс Маркет"}


def cards_view(conn, flt, days=14, group="sku", limit=150, frm=None, to=None):
    """Окно: frm/to (календарь) иначе последние `days` загруженных дней.
    Рядом всегда отдаём предыдущий период равной длины — чтобы сравнивать, а не гадать."""
    mp = MP_IN.get((flt.get("marketplace") or "Ozon").strip(), flt.get("marketplace") or "Ozon")
    account = flt.get("account_id") or None
    all_days = [r[0] for r in conn.execute(
        "SELECT DISTINCT day FROM cab_funnel WHERE marketplace=? ORDER BY day", (mp,))]
    a, b = (all_days[0], all_days[-1]) if all_days else (None, None)
    skus = conn.execute("SELECT COUNT(DISTINCT nm_id) FROM cab_funnel WHERE marketplace=?",
                        (mp,)).fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM cab_funnel WHERE marketplace=?", (mp,)).fetchone()[0]
    if not n:
        return {"empty": True, "marketplace": mp, "skus": 0, "rows": 0, "series": [], "top": [],
                "totals": {}, "stored_days": 0, "window": [None, None], "gaps": [],
                "how": f"у {mp} истории карточек нет: добавьте ключ кабинета в «Синхронизация» → "
                       f"«Ключи кабинетов площадок», проверьте связь и нажмите «Загрузить "
                       f"аналитику карточек за период»"}
    if frm and to:
        use = [d for d in all_days if frm <= d <= to]
    else:
        use = all_days[-int(days or 14):]
    if not use:
        return {"empty": True, "marketplace": mp, "skus": skus, "rows": n, "stored_days": len(all_days),
                "window": [frm, to], "asked": [frm, to], "have": [a, b],
                "how": f"за {frm}→{to} карточных данных нет; загружено {len(all_days)} дней "
                       f"({a}→{b}) — расширьте окно или нажмите «Загрузить период»"}
    rows = _pivot(conn, mp, use, account)
    series, sums, top = _aggregate(rows)
    # предыдущий период равной длины
    span = (date.fromisoformat(use[-1]) - date.fromisoformat(use[0])).days + 1
    p_to = date.fromisoformat(use[0]) - timedelta(days=1)
    p_frm = p_to - timedelta(days=span - 1)
    pdays = [d for d in all_days if p_frm.isoformat() <= d <= p_to.isoformat()]
    p_series, p_sums, _ = _aggregate(_pivot(conn, mp, pdays, account)) if pdays else ([], {}, [])
    metrics = [r[0] for r in conn.execute(
        "SELECT DISTINCT metric FROM cab_funnel WHERE marketplace=? ORDER BY metric", (mp,))]
    return {"empty": False, "marketplace": mp, "account": account or "все кабинеты",
            "skus": skus, "rows": len(rows), "window": [use[0], use[-1]],
            "asked": [frm, to], "stored_days": len(all_days), "stored_window": [a, b],
            "days_present": len(use), "days_expected": span,
            "gaps": sorted({(date.fromisoformat(use[0]) + timedelta(days=i)).isoformat()
                           for i in range(span)} - set(use)),
            "metrics": metrics, "series": series, "totals": sums,
            "prev_window": [pdays[0], pdays[-1]] if pdays else None,
            "prev_series": p_series, "prev_totals": p_sums or None,
            "delta": ({k: round((sums.get(k) or 0) - (p_sums.get(k) or 0), 2) for k in SERIES_KEYS}
                      if p_sums else None),
            "forecast": ({k: forecast(series, k) for k in
                          ("views", "sessions", "tocart", "orders_units")
                          if forecast(series, k)} if len(series) >= 4 else None),
            "top": top[:limit],
            "last_run": (conn.execute("SELECT value FROM cab_sync_state WHERE key='cards_last_run'")
                         .fetchone() or [None])[0],
            "note": "числа из API площадок (Ozon analytics/data, WB nm-report, ЯМ shows-sales), "
                    "не из TrueStats: это поведение карточки — показы/корзины в штуках, "
                    "заказы здесь не равны заказам TS"}


# ══ фоновый прогон (по образцу live.sync: поток + состояние, UI опрашивает статус) ══
_JOB = {"running": False, "done": 0, "total": 0, "calls": 0, "rows": 0,
        "started": None, "finished": None, "error": None, "log": [], "window": None}
_LOCK = __import__("threading").Lock()


def job_status():
    return dict(_JOB, log=list(_JOB["log"][-40:]))


def start_sync(days=14, path="dop/.env", frm=None, to=None, mps=None):
    """Запуск загрузки истории в отдельном потоке: окно × кабинеты — это минуты,
    вешать на HTTP-запрос нельзя."""
    end = date.fromisoformat(to) if to else date.today() - timedelta(days=1)
    start = date.fromisoformat(frm) if frm else end - timedelta(days=max(1, int(days or 14)) - 1)
    with _LOCK:
        if _JOB["running"]:
            return dict(_JOB)
        _JOB.update(running=True, done=0, total=0, calls=0, rows=0, error=None, log=[],
                    window=[start.isoformat(), end.isoformat()],
                    started=datetime.now().isoformat(timespec="seconds"), finished=None)
    t = __import__("threading").Thread(target=_run, args=(start.isoformat(), end.isoformat(), mps),
                                       daemon=True)
    t.start()
    return dict(_JOB, log=list(_JOB["log"]))


def _run(frm, to, mps=None):
    import db as _db
    conn = _db.connect()
    try:
        r = sync_window(conn, frm, to, mps=mps, log=_JOB["log"])
        _JOB["rows"] = r["rows"]
        _JOB["calls"] = r["calls"]
        _JOB["done"] = max(1, len(r["log"]))
        _JOB["total"] = max(1, len(r["log"]))
        bad = [x for x in r["log"] if x.get("stopped")]
        if bad:
            _JOB["error"] = " · ".join(f"{x.get('label', x.get('account'))}: {x['stopped']}" for x in bad[:3])
    except Exception as e:
        _JOB["error"] = f"{type(e).__name__}: {e}"
    finally:
        _JOB["running"] = False
        _JOB["finished"] = datetime.now().isoformat(timespec="seconds")
        _JOB["log"].append(f"итог: {_JOB['rows']} значений за {frm}→{to}")
        cards_status_reset()
        conn.close()


def sync_cards(conn, days=14, path="dop/.env", sleep=1.15):
    """Совместимость со старым вызовом: окно в `days` дней по всем активным ключам."""
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=max(1, days) - 1)
    return sync_window(conn, start.isoformat(), end.isoformat(), sleep=sleep)


_CS = {"t": 0.0, "val": None}          # GROUP BY по cab_funnel стоит ~1.6 с: не чаще раза в 20 с
_CS_TTL = 20.0


def cards_status_reset():
    _CS.update(t=0.0, val=None)


def cards_status(conn):
    import time as _t
    job = job_status()
    if _CS["val"] is not None and _t.time() - _CS["t"] < _CS_TTL and not job.get("running"):
        return {**_CS["val"], "job": job}
    out = _cards_status_slow(conn)
    _CS.update(t=_t.time(), val=out)
    return {**out, "job": job}


def _cards_status_slow(conn):
    rows = [dict(zip([d[0] for d in cur.description], r))
            for cur in [conn.execute("""SELECT marketplace, account_id, COUNT(DISTINCT nm_id) skus,
                              COUNT(DISTINCT day) days, MIN(day) a, MAX(day) b, COUNT(*) n
                              FROM cab_funnel GROUP BY marketplace, account_id""")]
            for r in cur.fetchall()]
    last = {r["key"]: r["value"] for r in
            [dict(zip([d[0] for d in c.description], x))
             for c in [conn.execute("SELECT key, value FROM cab_sync_state")] for x in c.fetchall()]}
    return {"by_marketplace": rows, "last_run": last}
