# -*- coding: utf-8 -*-
"""Ozon Performance (рекламный кабинет) — OAuth2 client_credentials.

Зачем отдельно от Seller API: у Ozon ДВА разных доступа.
  · Seller API (api-seller.ozon.ru) — заголовок Client-Id + Api-Key, без OAuth.
    Карточки, остатки, аналитика, финансы. Ключи уже есть и работают (проверено живьём).
  · Performance API (api-performance.ozon.ru) — OAuth: client_id + client_secret
    рекламного кабинета → Bearer-токен на 30 минут. Только так видно расход по кампаниям.

Важно: client_id рекламного кабинета — НЕ тот же номер, что Client-Id продавца.
Поэтому в cab_keys есть отдельное поле perf_client_id, а секрет берётся из
OZON_<SLUG>_PERF_SECRET (dop/.env). Если client_id не задан — честно говорим
«нужен client_id рекламного кабинета», а не делаем вид, что данные есть.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request as U
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mvdlog as LOG                                                  # noqa: E402

BASE = "https://api-performance.ozon.ru"
_TOKENS: dict = {}          # key_id → (token, expires_at)


def _http(url: str, body=None, headers=None, method="POST", timeout=45):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = U.Request(url, data=data, method=method,
                    headers={"Content-Type": "application/json", "Accept": "application/json",
                             **(headers or {})})
    try:
        with U.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw)
            except Exception:                                      # noqa: BLE001
                return r.status, raw[:4000].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:                                          # noqa: BLE001
            return e.code, raw[:400].decode("utf-8", "replace")
    except Exception as e:                                         # noqa: BLE001
        return 0, f"{type(e).__name__}: {str(e)[:200]}"


def ensure_schema(conn) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(cab_keys)")]
    if "perf_client_id" not in cols:
        conn.execute("ALTER TABLE cab_keys ADD COLUMN perf_client_id TEXT DEFAULT ''")
    if "perf_status" not in cols:
        conn.execute("ALTER TABLE cab_keys ADD COLUMN perf_status TEXT DEFAULT ''")
    conn.commit()


ENV_PATH = ROOT / "dop" / ".env"      # вынесено отдельно: тесты подменяют своим файлом


def _env_perf_id(slug: str) -> str:
    """client_id рекламного кабинета из dop/.env — запасной источник, если в БД пусто."""
    try:
        import keys as K
        return (K.env_keys(str(ENV_PATH)).get(
            f"OZON_{str(slug or '').upper()}_PERF_CLIENT_ID") or "").strip()
    except Exception:                                              # noqa: BLE001
        return ""


def cabinets(conn) -> list:
    ensure_schema(conn)
    out = []
    for r in conn.execute("SELECT id,label,slug,client_id,api_key,secret,perf_client_id,perf_status"
                          " FROM cab_keys WHERE marketplace='Ozon' AND active=1 ORDER BY label"):
        d = dict(r)
        d["has_secret"] = bool(d.get("secret"))
        d["has_key"] = bool(d.get("api_key"))
        d["perf_client_id"] = d.get("perf_client_id") or ""
        if not d["perf_client_id"]:
            d["perf_client_id"] = _env_perf_id(d.get("slug"))
        d["ready"] = bool(d["has_secret"] and d["perf_client_id"])
        d["format_ok"] = (not d["perf_client_id"]) or d["perf_client_id"].endswith(PERF_SUFFIX)
        d.pop("secret", None)
        d.pop("api_key", None)
        out.append(d)
    return out


PERF_SUFFIX = "@advertising.performance.ozon.ru"


def set_perf_client_id(conn, key_id: int, value: str, secret: str = "") -> dict:
    """Пара ключей рекламного кабинета: Client ID + Client Secret.

    Где взять: Ozon Seller → Настройки → API интеграции → **Performance API**
    (seller.ozon.ru/app/settings/performance-api): создать сервисный аккаунт →
    «Добавить ключ». Client ID оканчивается на @advertising.performance.ozon.ru.
    Раздел «OAuth-доступы» в том же меню — для сервисов из магазина приложений,
    MVD он не нужен.
    """
    ensure_schema(conn)
    v = str(value or "").strip()
    sec = str(secret or "").strip()
    conn.execute("UPDATE cab_keys SET perf_client_id=? WHERE id=?", (v, key_id))
    if sec:
        conn.execute("UPDATE cab_keys SET secret=? WHERE id=?", (sec, key_id))
    conn.commit()
    row = conn.execute("SELECT slug FROM cab_keys WHERE id=?", (key_id,)).fetchone()
    if row:
        try:
            import keys as K
            if v:
                K.write_env(str(ROOT / "dop" / ".env"),
                            f"OZON_{str(row['slug']).upper()}_PERF_CLIENT_ID", v)
            if sec:
                K.write_env(str(ROOT / "dop" / ".env"),
                            f"OZON_{str(row['slug']).upper()}_PERF_SECRET", sec)
        except Exception as e:                                     # noqa: BLE001
            LOG.warn("ozonperf", "не записался в dop/.env", error=str(e)[:120])
    _TOKENS.pop(key_id, None)
    LOG.info("ozonperf", f"ключи рекламного кабинета обновлены (id={key_id})")
    return {"ok": True, "id": key_id, "perf_client_id": v, "secret_saved": bool(sec),
            "format_ok": (not v) or v.endswith(PERF_SUFFIX),
            "format_hint": f"Client ID рекламного API оканчивается на {PERF_SUFFIX}"}


def token(conn, rec: dict) -> tuple:
    """Bearer-токен OAuth. Возвращает (token, error). Кэш на срок жизни токена."""
    kid = rec.get("id")
    hit = _TOKENS.get(kid)
    if hit and hit[1] > time.time() + 30:
        return hit[0], ""
    cid = rec.get("perf_client_id") or _env_perf_id(rec.get("slug"))
    secret = rec.get("secret") or ""
    if not secret:
        return "", "нет client_secret рекламного кабинета (OZON_<SLUG>_PERF_SECRET в dop/.env)"
    if not cid:
        return "", ("нужен client_id рекламного кабинета (Реклама): Ozon Seller → Настройки → "
                    "API интеграции → Performance API → сервисный аккаунт → «Добавить ключ». "
                    "Client ID оканчивается на @advertising.performance.ozon.ru; "
                    "Client-Id продавца и раздел «OAuth-доступы» не подходят")
    st, body = _http(BASE + "/api/client/token",
                     {"client_id": str(cid), "client_secret": secret,
                      "grant_type": "client_credentials"})
    if st == 200 and isinstance(body, dict) and body.get("access_token"):
        tk = body["access_token"]
        _TOKENS[kid] = (tk, time.time() + float(body.get("expires_in") or 1800))
        conn.execute("UPDATE cab_keys SET perf_status=? WHERE id=?",
                     (f"OAuth OK {datetime.now().isoformat(timespec='seconds')}", kid))
        conn.commit()
        return tk, ""
    msg = body.get("error_description") or body.get("error") if isinstance(body, dict) else str(body)
    err = f"HTTP {st}: {str(msg)[:160]}"
    if st == 401:
        err += (" — пара Client ID / Client Secret не подошла. Возьмите ОБА значения из одного "
                "ключа: Настройки → API интеграции → Performance API → сервисный аккаунт → "
                "«Добавить ключ». Client ID оканчивается на @advertising.performance.ozon.ru, "
                "секрет показывается один раз. «OAuth-доступы» — другой раздел, он не нужен.")
    conn.execute("UPDATE cab_keys SET perf_status=? WHERE id=?", (err, kid))
    conn.commit()
    return "", err


def campaigns(conn, rec: dict) -> tuple:
    tk, err = token(conn, rec)
    if not tk:
        return [], err
    h = {"Authorization": "Bearer " + tk}
    for path in ("/api/client/campaign?limit=100", "/api/client/campaign/list?limit=100"):
        st, body = _http(BASE + path, headers=h, method="GET")
        if st == 200:
            rows = body.get("list") or body.get("campaigns") or body.get("result") or []
            if isinstance(rows, dict):
                rows = rows.get("list") or []
            return rows, ""
    return [], f"HTTP {st}: {str(body)[:160]}"


def daily(conn, rec: dict, frm: str, to: str, ids=None) -> tuple:
    """Подневная статистика кампаний. Пробуем актуальный json-метод, потом суточный."""
    tk, err = token(conn, rec)
    if not tk:
        return [], err
    h = {"Authorization": "Bearer " + tk}
    body = {"dateFrom": frm, "dateTo": to, "campaign": ids or [], "groupBy": "DATE"}
    for path in ("/api/client/statistics/daily/json", "/api/client/statistics/json"):
        st, res = _http(BASE + path, body=body, headers=h)
        if st == 200:
            rows = res.get("rows") or res.get("result") or res.get("data") or []
            if isinstance(res, list):
                rows = res
            return rows, ""
    return [], f"HTTP {st}: {str(res)[:200]}"


def pull(conn, frm: str, to: str, key_id: int = 0) -> dict:
    """Качаем расход/показы/клики/заказы по дням в hub_day(source='ozon_perf')."""
    import hub as H
    H.ensure(conn)
    out, errors, values, calls = [], [], 0, 0
    for rec in cabinets(conn):
        if key_id and rec["id"] != key_id:
            continue
        full = dict(conn.execute("SELECT * FROM cab_keys WHERE id=?", (rec["id"],)).fetchone())
        tk, err = token(conn, full)
        calls += 1
        if not tk:
            errors.append({"cab": rec["label"], "error": err})
            out.append({"cab": rec["label"], "ok": False, "error": err})
            continue
        rows, err2 = daily(conn, full, frm, to)
        calls += 1
        if err2:
            errors.append({"cab": rec["label"], "error": err2})
            out.append({"cab": rec["label"], "ok": False, "error": err2})
            continue
        n = 0
        acc = str(full.get("client_id") or "")
        for r in rows:
            day = str(r.get("date") or r.get("day") or "")[:10]
            if not day:
                continue
            cid = str(r.get("campaignId") or r.get("id") or "")
            for k, v in r.items():
                if k in ("date", "day", "campaignId", "id", "title", "state", "type"):
                    continue
                try:
                    val = float(str(v).replace(" ", "").replace(",", "."))
                except Exception:                                  # noqa: BLE001
                    continue
                conn.execute("INSERT OR REPLACE INTO hub_day(source,day,account_id,article,metric,value,name,pulled_at)"
                             " VALUES('ozon_perf',?,?,?,?,?,?,?)",
                             (day, acc, cid, k, val, str(r.get("title") or "")[:120],
                              datetime.now().isoformat(timespec="seconds")))
                n += 1
        conn.commit()
        values += n
        out.append({"cab": rec["label"], "ok": True, "rows": len(rows), "values": n})
        LOG.info("ozonperf", f"{rec['label']}: {frm}…{to} → {n} значений")
    H.audit(conn, "pull", "ozon_perf", f"{frm}…{to}: {values} значений, ошибок {len(errors)}")
    return {"ok": not errors, "source": "ozon_perf", "values": values, "calls": calls,
            "cabinets": out, "errors": errors}


def status(conn) -> dict:
    """Что видно на странице «Данные»: какие кабинеты готовы к OAuth, что мешает."""
    rows = cabinets(conn)
    return {"cabinets": rows,
            "ready": sum(1 for r in rows if r["ready"]),
            "total": len(rows),
            "hint": ("Seller API (Client-Id + Api-Key) уже работает: карточки, остатки, аналитика. "
                     "Для рекламы нужна ОТДЕЛЬНАЯ пара ключей: Ozon Seller → Настройки → API интеграции "
                     "→ вкладка «Performance API» (seller.ozon.ru/app/settings/performance-api) → "
                     "создать сервисный аккаунт → «Добавить ключ». Client ID оканчивается на "
                     "@advertising.performance.ozon.ru, Client Secret показывается один раз — "
                     "вставьте оба значения ниже. Раздел «OAuth-доступы» в том же меню — для сервисов "
                     "из магазина приложений, MVD он не нужен.")}
