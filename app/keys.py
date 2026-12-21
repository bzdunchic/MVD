# -*- coding: utf-8 -*-
"""MVD · ключи кабинетов площадок: где хранятся, как их добавить и проверить.

Проблема, которую это закрывает: аналитика карточек (показы/корзины/позиция) есть ТОЛЬКО
в API самой площадки. TrueStats их не отдаёт. Значит приложению нужны ключи Ozon / WB /
Яндекс.Маркета по каждому кабинету, и раньше они читались молча из dop/.env — если ключа
нет, страница просто пустая и непонятно почему.

Здесь:
  · таблица cab_keys — список кабинетов и ключей (ключи живут локально: БД + dop/.env);
  · посев из dop/.env, чтобы уже заведённые ключи появились в интерфейсе сами;
  · запись обратно в dop/.env по нашему же Соглашению об именах переменных
    (OZON_<SLUG>_API_KEY, WB_TOKEN_i, YM_API_KEY) — файл остаётся источником;
  · наружу (в API и на экран) отдаётся только МАСКА токена;
  · check() — один живой read-only запрос к площадке, чтобы кнопка «Проверить»
    показала настоящий ответ (200/403/404), а не «что-то пошло не так».

Никаких записей в личные кабинеты: только методы чтения.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime

OZON_URL = "https://api-seller.ozon.ru"
WB_COMMON = "https://common-api.wildberries.ru"
WB_CONTENT = "https://content-analytics-api.wildberries.ru"      # старый хост, его больше нет в DNS
WB_ANALYTICS = "https://seller-analytics-api.wildberries.ru"      # действующий хост аналитики (v3)
YM_URL = "https://api.partner.market.yandex.ru"

MARKETS = {"Ozon": "Ozon", "WB": "Wildberries", "Wildberries": "Wildberries",
           "YM": "Яндекс Маркет", "Яндекс Маркет": "Яндекс Маркет", "Yandex": "Яндекс Маркет"}

# имена переменных в dop/.env, соответствующие нашему же формату хранения
OZON_CABINETS = [("monill", "2321984", "10314", "Monill"),
                 ("detsky_boom", "331444", "10720", "Boom Club"),
                 ("vioteks", "2262664", "10721", "Viotex")]

DDL = """
CREATE TABLE IF NOT EXISTS cab_keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  marketplace TEXT NOT NULL, slug TEXT NOT NULL, label TEXT,
  client_id TEXT, api_key TEXT, secret TEXT,
  active INTEGER NOT NULL DEFAULT 1, note TEXT,
  last_check TEXT, last_status TEXT,
  UNIQUE (marketplace, slug)
);
"""


def as_dict(cur, row):
    """Строка курсора → dict и при row_factory=Row, и при голых кортежах (тесты)."""
    if row is None:
        return {}
    if hasattr(row, "keys"):
        return dict(row)
    return dict(zip([d[0] for d in cur.description], row))


def norm_mp(mp: str) -> str:
    return MARKETS.get((mp or "").strip(), (mp or "").strip() or "Ozon")


def mask(v: str | None) -> str:
    """Токен наружу не показываем: первые 4, последние 3 и длину."""
    v = (v or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return "•" * len(v)
    return f"{v[:4]}{'•' * 6}{v[-3:]} · {len(v)} симв."


def env_keys(path: str = "dop/.env") -> dict:
    if not os.path.exists(path):
        return {}
    txt = open(path, encoding="utf-8").read()
    d = {m.group(1): m.group(2).strip().strip('"') for m in re.finditer(r"^([A-Z0-9_]+)=(.*)$", txt, re.M)}
    return {k: v for k, v in d.items() if v}


def env_name(rec: dict, taken: dict | None = None) -> str:
    """Как будет называться переменная этого кабинета в dop/.env."""
    mp, slug = norm_mp(rec.get("marketplace")), (rec.get("slug") or "cabinet").strip().upper()
    slug = re.sub(r"[^A-Z0-9_]", "_", slug)
    if mp == "Ozon":
        return f"OZON_{slug}_API_KEY"
    if mp == "Wildberries":
        m = re.match(r"^WB(\d+)$", slug)            # wb1 → WB_TOKEN_1, как в seed
        if m:
            return f"WB_TOKEN_{m.group(1)}"
        return f"WB_TOKEN_{slug[3:] if slug.startswith('TOKEN_') else slug}"
    return f"{mp[:2].upper()}_{slug}_API_KEY" if mp != "Яндекс Маркет" else "YM_API_KEY"


def write_env(path: str, name: str, value: str) -> bool:
    """Обновить/добавить одну переменную в .env, сохранив комментарии и порядок."""
    if not os.path.exists(path):
        open(path, "w", encoding="utf-8").write("")
    txt = open(path, encoding="utf-8").read()
    line = f"{name}={value}"
    if re.search(rf"^{re.escape(name)}=", txt, re.M):
        txt = re.sub(rf"^{re.escape(name)}=.*$", line, txt, flags=re.M)
    else:
        txt = txt.rstrip("\n") + ("\n" if txt.strip() else "") + line + "\n"
    open(path, "w", encoding="utf-8").write(txt)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return True


def seed(conn, env_path: str = "dop/.env") -> int:
    """Посев кабинеты+ключи из dop/.env. Существующие правки интерфейса не перетираем."""
    import ozonperf as OP
    OP.ensure_schema(conn)        # поле perf_client_id может отсутствовать в свежей базе
    kv = env_keys(env_path)
    n = 0
    have = {(r[0], r[1]): r[2] for r in conn.execute("SELECT marketplace, slug, api_key FROM cab_keys")}

    def put(mp, slug, label, key, cid="", secret=""):
        nonlocal n
        if not key:
            return
        if (mp, slug) in have and have[(mp, slug)]:
            return                                      # значение уже задано руками — не трогаем
        conn.execute("""INSERT INTO cab_keys(marketplace,slug,label,client_id,api_key,secret,active,note)
                        VALUES(?,?,?,?,?,?,1,'из dop/.env')
                        ON CONFLICT(marketplace,slug) DO UPDATE SET
                          api_key=excluded.api_key, label=COALESCE(NULLIF(excluded.label,''),cab_keys.label),
                          client_id=COALESCE(NULLIF(excluded.client_id,''),cab_keys.client_id)""",
                     (mp, slug, label, cid, key, secret))
        n += 1

    for slug, cid, _acc, brand in OZON_CABINETS:
        put("Ozon", slug, brand, kv.get(f"OZON_{slug.upper()}_API_KEY"), cid=cid,
            secret=kv.get(f"OZON_{slug.upper()}_PERF_SECRET", ""))
        # Performance: client_id РЕКЛАМНОГО кабинета — отдельный от Client-Id продавца.
        # Досеиваем из dop/.env, но не перетираем введённое руками в интерфейсе.
        pcid = (kv.get(f"OZON_{slug.upper()}_PERF_CLIENT_ID") or "").strip()
        if pcid:
            conn.execute("UPDATE cab_keys SET perf_client_id=? WHERE marketplace='Ozon' AND slug=?"
                         " AND COALESCE(perf_client_id,'')=''", (pcid, slug))
    for i in (1, 2, 3, 4, 5):
        if kv.get(f"WB_TOKEN_{i}"):
            put("Wildberries", f"wb{i}", kv.get(f"WB_NAME_{i}", f"WB #{i}"), kv[f"WB_TOKEN_{i}"])
    if kv.get("YM_API_KEY"):
        put("Яндекс Маркет", "ym", kv.get("YM_NAME", "Яндекс Маркет"), kv["YM_API_KEY"],
            cid=kv.get("YM_CAMPAIGN_ID", ""), secret=kv.get("YM_BUSINESS_ID", ""))
    conn.commit()
    return n


def save(conn, rec: dict, env_path: str = "dop/.env") -> dict:
    """Добавить/изменить кабинет. Пустой api_key при правке = оставить прежний ключ."""
    mp = norm_mp(rec.get("marketplace"))
    slug = re.sub(r"[^a-zA-Z0-9_\-]", "_", (rec.get("slug") or "").strip()) or \
        re.sub(r"[^a-zA-Z0-9_\-]", "_", (rec.get("label") or mp).strip()).lower()
    old = conn.execute("SELECT api_key FROM cab_keys WHERE marketplace=? AND slug=?", (mp, slug)).fetchone()
    key = (rec.get("api_key") or "").strip() or (old[0] if old else "")
    conn.execute("""INSERT INTO cab_keys(marketplace,slug,label,client_id,api_key,secret,active,note)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(marketplace,slug) DO UPDATE SET
                      label=excluded.label, client_id=excluded.client_id, api_key=excluded.api_key,
                      secret=CASE WHEN excluded.secret<>'' THEN excluded.secret ELSE cab_keys.secret END,
                      active=excluded.active, note=excluded.note""",
                 (mp, slug, (rec.get("label") or slug).strip(), (rec.get("client_id") or "").strip(),
                  key, (rec.get("secret") or "").strip(), 1 if rec.get("active", 1) else 0,
                  (rec.get("note") or "").strip()))
    conn.commit()
    cur = conn.execute("SELECT * FROM cab_keys WHERE marketplace=? AND slug=?", (mp, slug))
    row = cur.fetchone()
    key_id = as_dict(cur, row).get("id")
    if key:
        name = rec.get("env_name") or env_name({"marketplace": mp, "slug": slug})
        try:
            write_env(env_path, name, key)
        except OSError:
            pass                                        # файл только для чтения — живём в БД
    return public_row(conn, key_id)


def remove(conn, key_id: int) -> bool:
    conn.execute("DELETE FROM cab_keys WHERE id=?", (int(key_id),))
    conn.commit()
    return True


def public_row(conn, key_id: int) -> dict:
    cur = conn.execute("SELECT * FROM cab_keys WHERE id=?", (int(key_id),))
    return _shape(conn, as_dict(cur, cur.fetchone()))


def _shape(conn, d: dict) -> dict:
    if not d:
        return {}
    cov = conn.execute("""SELECT COUNT(DISTINCT day) dd, COUNT(DISTINCT nm_id) sk, COUNT(*) n,
                          MIN(day) a, MAX(day) b FROM cab_funnel
                          WHERE marketplace=? AND account_id=?""",
                       (norm_mp(d.get("marketplace")), d.get("client_id") or "")).fetchone()
    return {"id": d.get("id"), "marketplace": d.get("marketplace"), "slug": d.get("slug"),
            "label": d.get("label") or d.get("slug"), "client_id": d.get("client_id") or "",
            "key_mask": mask(d.get("api_key")), "has_key": bool(d.get("api_key")),
            "has_secret": bool(d.get("secret")), "active": bool(d.get("active", 1)),
            "note": d.get("note") or "", "env_name": env_name(d),
            "last_check": d.get("last_check") or "", "last_status": d.get("last_status") or "",
            "funnel": {"days": cov[0] or 0, "skus": cov[1] or 0, "values": cov[2] or 0,
                       "from": cov[3] or "", "to": cov[4] or ""}}


def seed_once(conn, env_path: str = "dop/.env", force: bool = False) -> int:
    """Посев из .env ровно один раз: иначе удалённый пользователем ключ воскресал бы при каждом открытии.
    force=True — явная пересканка (кнопка «Найти в .env»)."""
    if not force and conn.execute("SELECT value FROM cab_sync_state WHERE key='keys_seeded'").fetchone():
        return 0
    n = seed(conn, env_path)
    conn.execute("""INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES('keys_seeded',?)""",
                 (datetime.now().strftime("%Y-%m-%d %H:%M"),))
    conn.commit()
    return n


def public(conn, env_path: str = "dop/.env", rescan: bool = False) -> dict:
    seed_once(conn, env_path, force=rescan)
    cur = conn.execute("SELECT * FROM cab_keys ORDER BY marketplace, slug")
    out = [_shape(conn, as_dict(cur, r)) for r in cur.fetchall()]
    return {"keys": out, "n": len(out),
            "with_key": len([x for x in out if x["has_key"]]),
            "env_path": os.path.abspath(env_path),
            "seeded": bool(conn.execute("SELECT value FROM cab_sync_state WHERE key='keys_seeded'")
                           .fetchone())}


def _http(url: str, headers: dict, body=None, timeout=25):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()[:4000].decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, (e.read()[:400].decode("utf-8", "ignore") or str(e))
    except Exception as e:                                # DNS, таймаут, сеть
        return "NET", f"{type(e).__name__}: {str(e)[:160]}"


def _json_of(txt: str) -> dict:
    try:
        return json.loads(txt)
    except Exception:
        return {}


def probe(rec: dict) -> dict:
    """Один живой read-only запрос к площадке. Возвращает статус и человекочитаемо описывает."""
    mp = norm_mp(rec.get("marketplace"))
    key = (rec.get("api_key") or "").strip()
    cid = str(rec.get("client_id") or "").strip()
    if not key:
        return {"ok": False, "status": "нет ключа", "detail": "введите токен кабинета"}
    if mp == "Ozon":
        if not cid:
            return {"ok": False, "status": "нет Client-Id",
                    "detail": "Ozon требует заголовок Client-Id (идёт в паре с ключом)"}
        st, txt = _http(f"{OZON_URL}/v3/product/list",
                        {"Client-Id": cid, "Api-Key": key, "Content-Type": "application/json"},
                        {"filter": {}, "limit": 1, "last_id": ""})
        j = _json_of(txt)
        tot = ((j.get("result") or {}).get("total") or len((j.get("result") or {}).get("items") or []))
        ok = st == 200
        return {"ok": ok, "status": f"HTTP {st}",
                "detail": (f"кабинет живой, товаров в листинге: {tot}" if ok
                           else (j.get("message") or txt)[:200])}
    if mp == "Wildberries":
        st, txt = _http(f"{WB_COMMON}/api/v1/seller-info", {"Authorization": key})
        j = _json_of(txt)
        legal = f'{j.get("name")} · ИНН {j.get("tin")}' if j.get("tin") else ""
        from datetime import date as _dt, timedelta as _td
        t = _dt.today()
        st2, txt2 = _http(f"{WB_ANALYTICS}/api/analytics/v3/sales-funnel/products",
                          {"Authorization": key, "Content-Type": "application/json"},
                          {"selectedPeriod": {"start": str(t - _td(days=6)), "end": str(t)},
                           "pastPeriod": {"start": str(t - _td(days=13)), "end": str(t - _td(days=7))},
                           "nmIds": [], "limit": 1})
        j2 = _json_of(txt2)
        got = len(((j2.get("data") or {}).get("products")) or [])
        cards_ok = st2 == 200
        return {"ok": st == 200, "status": f"seller-info HTTP {st} · воронка v3 HTTP {st2}",
                "detail": (f"юрлицо: {legal}. " if legal else "") +
                          (f"воронка v3 жива, карточек в выборке: {got}. Дневной ряд площадка даёт "
                           "только за последние 7 дней, показов в v3 нет — берём переходы/корзины/заказы."
                           if cards_ok else
                           f"воронка продаж недоступна этим токеном: "
                           f"{(j2.get('detail') or j2.get('title') or txt2)[:120]}"),
                "legal": j}
    # Яндекс Маркет
    hdr = {"Api-Key": key, "Content-Type": "application/json"} if not key.startswith("y0") else \
          {"Authorization": f"OAuth {key}", "Content-Type": "application/json"}
    st, txt = _http(f"{YM_URL}/v2/businesses?limit=1", hdr)
    j = _json_of(txt)
    biz = (j.get("businesses") or [{}])[0].get("id") if j.get("businesses") else ""
    extra = ""
    if str(rec.get("secret") or "") or biz:
        bid = rec.get("secret") or biz
        st2, txt2 = _http(f"{YM_URL}/v2/businesses/{bid}/campaigns?limit=1", hdr)
        extra = f" · кампании HTTP {st2}"
    return {"ok": st == 200, "status": f"HTTP {st}{extra}",
            "detail": ("бизнес найден: " + str(biz)) if st == 200 else (j.get("message") or txt)[:200]}


def check(conn, key_id: int) -> dict:
    cur = conn.execute("SELECT * FROM cab_keys WHERE id=?", (int(key_id),))
    rec = as_dict(cur, cur.fetchone())
    if not rec:
        return {"ok": False, "status": "нет такой записи", "detail": ""}
    res = probe(rec)
    conn.execute("UPDATE cab_keys SET last_check=?, last_status=? WHERE id=?",
                 (datetime.now().isoformat(timespec="seconds"), res["status"], int(key_id)))
    conn.commit()
    # WB-проба заодно подтверждает юрлицо: кладём в реестр, если пришло
    if res.get("legal") and norm_mp(rec["marketplace"]) == "Wildberries":
        lg = res["legal"]
        conn.execute("""INSERT INTO cab_registry(marketplace,ts_name,label,brand,legal_entity,tin,
                        trademark,account_id,source,note,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(marketplace,ts_name) DO UPDATE SET
                          legal_entity=excluded.legal_entity, tin=excluded.tin,
                          trademark=excluded.trademark, source='ключ кабинета (seller-info)'""",
                     ("Wildberries", rec.get("label") or rec.get("slug"), rec.get("label") or rec.get("slug"),
                      "", lg.get("name"), str(lg.get("tin") or ""), lg.get("tradeMark") or "",
                      rec.get("client_id") or "", "ключ кабинета (seller-info)", "",
                      datetime.now().isoformat(timespec="seconds")))
        conn.commit()
    res["row"] = public_row(conn, key_id)
    return res


def active_keys(conn, marketplace: str | None = None, env_path: str = "dop/.env") -> list:
    """Внимание: возвращает ПОЛНЫЕ ключи — только для внутреннего хода к API площадки."""
    """Полные записи с ключами — только для внутреннего использования (запросы к API)."""
    if not conn.execute("SELECT COUNT(*) FROM cab_keys").fetchone()[0]:
        seed(conn, env_path)
    q = "SELECT * FROM cab_keys WHERE active=1"
    p: list = []
    if marketplace:
        q += " AND marketplace=?"
        p = [norm_mp(marketplace)]
    cur = conn.execute(q + " ORDER BY slug", p)
    return [as_dict(cur, r) for r in cur.fetchall()]
