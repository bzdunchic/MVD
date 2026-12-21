# -*- coding: utf-8 -*-
"""Ozon Seller API через OAuth частного приложения (v0.7.4).

Смысл: вместо отдельного Api-Key на каждый магазин — одно разрешение продавца.
Продавец один раз жмёт «Разрешить» в окне Ozon, MVD получает JWT-токен и ходит в
Seller API с заголовком `Authorization: Bearer <токен>`.

Как это устроено у Ozon (официальный ответ команды, dev.ozon.ru/community/1801):

1. Частное приложение создаётся на https://dev.ozon.ru/apps/private/ : выбираются
   Scope (права), заполняется Redirect URL, оттуда же копируются client_id и client_secret.
   В кабинете продавца этому пункту соответствует меню
   «Настройки → API интеграции → Управление частными приложениями».
2. Ссылка авторизации продавца:
   https://seller.ozon.ru/app/appstore/oauth/authorize?response_type=code
      &access_type=offline&state=<unique>&prompt=select_company
      &client_id=<>&redirect_uri=<>&scope=<s1 s2 ...>
   access_type=offline нужен, чтобы вместе с токеном пришёл refresh_token.
3. Обмен кода на токен: POST oauth/token (Applications API, база https://api.ozon.ru)
   с grant_type=authorization_code, client_id, client_secret, redirect_uri, code.
   Ответ — JWT access_token (+ refresh_token).
4. Дальше каждый запрос в Seller API идёт с Authorization: Bearer <токен>.

Раздел «OAuth-доступы» в кабинете (выдача доступа сервисам из магазина приложений) —
ДРУГОЕ: туда MVD не подключается и настраивать там ничего не нужно.

Токен-эндпоинт из песочницы проверить нельзя (Ozon отдаёт анти-бот редирект 307),
поэтому варианты перебираются по очереди и какой ответил — тот и запоминается.
"""
from __future__ import annotations

import base64
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

import db as D

AUTH_HOST = "https://seller.ozon.ru"
AUTH_PATH = "/app/appstore/oauth/authorize"
TOKEN_CANDIDATES = (
    "https://api.ozon.ru/connect/token",
    "https://api.ozon.ru/oauth/token",
    "https://api-seller.ozon.ru/oauth/token",
)
DEFAULT_SCOPES = ("seller-api.product seller-api.analytics seller-api.statistic "
                  "seller-api.warehouse seller-api.finance seller-api.orders")
REDIRECT_DEFAULT = "http://localhost:8788/oauth/ozon/callback"
CFG_KEYS = ("client_id", "client_secret", "redirect_uri", "scopes", "token_url", "state")

UA = "Mozilla/5.0 (compatible; MVD/0.7)"


def now() -> int:
    return int(time.time())


def ensure_schema(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS ozon_oauth(
        cid TEXT PRIMARY KEY, label TEXT, company TEXT, scope TEXT,
        access TEXT, refresh TEXT, exp INTEGER, token_url TEXT,
        updated_at TEXT, note TEXT)""")
    conn.commit()


def _cfg_get(conn, name: str, default: str = "") -> str:
    r = conn.execute("SELECT value FROM cab_sync_state WHERE key=?", (f"ozon_oauth_{name}",)).fetchone()
    return (r["value"] if r else "") or default


def _cfg_set(conn, name: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO cab_sync_state(key,value) VALUES(?,?)",
                 (f"ozon_oauth_{name}", str(value or "")))
    conn.commit()


def cfg(conn) -> dict:
    """Настройки приватного приложения (секрет наружу не отдаём — только признак)."""
    ensure_schema(conn)
    return {"client_id": _cfg_get(conn, "client_id"),
            "redirect_uri": _cfg_get(conn, "redirect_uri", REDIRECT_DEFAULT),
            "scopes": _cfg_get(conn, "scopes", DEFAULT_SCOPES),
            "token_url": _cfg_get(conn, "token_url", TOKEN_CANDIDATES[0]),
            "has_secret": bool(_cfg_get(conn, "client_secret"))}


def set_cfg(conn, **kv) -> dict:
    ensure_schema(conn)
    for k, v in kv.items():
        if k in CFG_KEYS and v is not None and str(v).strip() != "":
            _cfg_set(conn, k, str(v).strip())
    return cfg(conn)


def authorize_url(conn, for_label: str = "") -> tuple:
    """Собрать ссылку, по которой продавец даёт доступ. state проверяем на возврате кода."""
    c = cfg(conn)
    if not c["client_id"]:
        return "", "нужен client_id частного приложения (dev.ozon.ru/apps/private)"
    state = secrets.token_urlsafe(12) + ("|" + for_label if for_label else "")
    _cfg_set(conn, "state", state)
    q = urllib.parse.urlencode({"response_type": "code", "access_type": "offline",
                                "state": state, "prompt": "select_company",
                                "client_id": c["client_id"], "redirect_uri": c["redirect_uri"],
                                "scope": c["scopes"]})
    return f"{AUTH_HOST}{AUTH_PATH}?{q}", ""


def jwt_claims(token: str) -> dict:
    """Читать содержимое JWT без проверки подписи — нужно только для атрибутов."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part).decode("utf-8", "ignore"))
    except Exception:                                          # noqa: BLE001
        return {}


def post_form(url: str, form: dict) -> tuple:
    """hook для тестов: возвращает (status, dict|str)."""
    body = urllib.parse.urlencode(form).encode()
    rq = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA,
        "Accept": "application/json"})
    try:
        with urllib.request.urlopen(rq, timeout=45) as r:
            raw = r.read().decode("utf-8", "ignore")
            try:
                return r.status, json.loads(raw)
            except json.JSONDecodeError:
                return r.status, raw[:400]
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw[:400]
    except Exception as e:                                     # noqa: BLE001
        return 0, f"{type(e).__name__}: {str(e)[:200]}"


def exchange(conn, code: str, state: str = "", for_label: str = "") -> dict:
    """Меняем авторизационный код на пару токенов. Пробуем все известные ручки."""
    ensure_schema(conn)
    if not code:
        return {"ok": False, "error": "нет code"}
    exp_state = _cfg_get(conn, "state")
    if state:
        if not exp_state:
            return {"ok": False, "error": "state не найден: код уже обменян либо ссылку собирали "
                                          "в другом запуске — соберите ссылку заново"}
        if state.split("|")[0] != exp_state.split("|")[0]:
            return {"ok": False, "error": "state не совпал (защита от подмены) — "
                                          "соберите ссылку заново"}
    c = cfg(conn)
    form = {"grant_type": "authorization_code", "code": code,
            "client_id": c["client_id"], "client_secret": _cfg_get(conn, "client_secret"),
            "redirect_uri": c["redirect_uri"]}
    urls = [c["token_url"]] + [u for u in TOKEN_CANDIDATES if u != c["token_url"]]
    last = ""
    for url in urls:
        st, body = post_form(url, form)
        if isinstance(body, dict) and (body.get("access_token") or body.get("accessToken")):
            tok = body.get("access_token") or body.get("accessToken")
            ref = body.get("refresh_token") or body.get("refreshToken") or ""
            claims = jwt_claims(tok)
            cid = str(claims.get("client_id") or claims.get("cid") or c["client_id"] or "")
            comp = str(claims.get("company") or claims.get("rid") or "")[:120]
            conn.execute("""INSERT OR REPLACE INTO ozon_oauth(cid,label,company,scope,access,
                              refresh,exp,token_url,updated_at,note)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",
                         (cid, for_label or (state.split("|")[1] if "|" in state else ""),
                          comp, str(body.get("scope") or c["scopes"]), tok, ref,
                          now() + int(body.get("expires_in") or 1209600), url,
                          datetime.now().isoformat(timespec="seconds"), "ok"))
            conn.commit()
            _cfg_set(conn, "token_url", url)
            _cfg_set(conn, "state", "")
            return {"ok": True, "cid": cid, "company": comp, "token_url": url,
                    "expires_in": body.get("expires_in"), "has_refresh": bool(ref),
                    "scope": body.get("scope") or ""}
        last = f"{url} → HTTP {st}: {str(body)[:160]}"
    return {"ok": False, "error": "ни одна ручка не выдала токен: " + last}


def refresh(conn, cid: str) -> dict:
    ensure_schema(conn)
    r = conn.execute("SELECT * FROM ozon_oauth WHERE cid=?", (cid,)).fetchone()
    if not r or not r["refresh"]:
        return {"ok": False, "error": "нет refresh_token — переподключите доступ"}
    c = cfg(conn)
    st, body = post_form(r["token_url"] or TOKEN_CANDIDATES[0], {
        "grant_type": "refresh_token", "refresh_token": r["refresh"],
        "client_id": c["client_id"] or r["cid"], "client_secret": _cfg_get(conn, "client_secret")})
    if isinstance(body, dict) and body.get("access_token"):
        conn.execute("UPDATE ozon_oauth SET access=?, refresh=?, exp=?, updated_at=?, note=? WHERE cid=?",
                     (body["access_token"], body.get("refresh_token") or r["refresh"],
                      now() + int(body.get("expires_in") or 1209600),
                      datetime.now().isoformat(timespec="seconds"), "refreshed", cid))
        conn.commit()
        return {"ok": True}
    return {"ok": False, "error": f"HTTP {st}: {str(body)[:160]}"}


def bearer(conn, cid: str) -> str:
    """Живой токен для client_id ("" если его нет). Просроченный — обновляем."""
    ensure_schema(conn)
    r = conn.execute("SELECT * FROM ozon_oauth WHERE cid=?", (str(cid or ""),)).fetchone()
    if not r:
        rows = conn.execute("SELECT * FROM ozon_oauth ORDER BY updated_at DESC LIMIT 1").fetchall()
        if not rows:
            return ""
        r = rows[0]
    if int(r["exp"] or 0) - 120 > now():
        return r["access"] or ""
    if r["refresh"]:
        if refresh(conn, r["cid"]).get("ok"):
            return conn.execute("SELECT access FROM ozon_oauth WHERE cid=?", (r["cid"],)).fetchone()["access"]
    return r["access"] or ""            # отдаём как есть — пусть Ozon скажет точно


def headers(conn, client_id, api_key: str) -> dict:
    """Заголовки Seller API: OAuth, если подключён; иначе привычная пара ключей."""
    tk = bearer(conn, str(client_id or ""))
    if tk:
        return {"Authorization": f"Bearer {tk}", "Content-Type": "application/json"}
    return {"Client-Id": str(client_id or ""), "Api-Key": api_key or "",
            "Content-Type": "application/json"}


def seller_call(conn, path: str, body: dict | None = None) -> tuple:
    """Запрос к Seller API тем способом, который есть у кабинета (для теста доступа)."""
    import cards as CD
    cid = cfg(conn)["client_id"]
    tk = bearer(conn, cid) or bearer(conn, "")
    hdr = ({"Authorization": f"Bearer {tk}", "Content-Type": "application/json"} if tk
           else {"Client-Id": str(cid), "Api-Key": "", "Content-Type": "application/json"})
    return CD._http(CD.OZON_URL + path, hdr, body or {})


def status(conn) -> dict:
    """Что показать в интерфейсе: настройки + список полученных доступов (без токенов)."""
    ensure_schema(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT cid,label,company,scope,exp,token_url,updated_at,note FROM ozon_oauth "
        "ORDER BY updated_at DESC")]
    for r in rows:
        r["live"] = int(r.get("exp") or 0) > now()
        r["exp_left_h"] = round((int(r.get("exp") or 0) - now()) / 3600.0, 1)
    return {"cfg": cfg(conn), "grants": rows, "ready": bool(rows and any(r["live"] for r in rows))}


def forget(conn, cid: str) -> None:
    ensure_schema(conn)
    conn.execute("DELETE FROM ozon_oauth WHERE cid=?", (cid,))
    conn.commit()
