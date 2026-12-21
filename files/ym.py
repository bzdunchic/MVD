"""Яндекс Маркет Partner API (только чтение) v2.7.0.

Исправления против v2.6.x:
* метод /v2/campaigns/{id}/stats/orders + пагинация pageToken (limit<=200);
* выручка берётся из items[].prices[type=BUYER].total, а не несуществующего buyerPrice;
* отменённые заказы читаются из initialItems (items может быть пуст);
* возвраты/невыкуп читаются из details (RETURNED/REJECTED) с датой обработки;
* campaign_id отделён от business_id;
* заказы пишутся в sales, события order/return/reject_flow — в finance_events.
  Выкуп/выплаты ЯМ пока НЕ считаются (в интерфейсе «—»), чтобы не выдумывать экономику.
"""
from __future__ import annotations
import json, time, hashlib
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

try:
    from parsers import parse_offer_id
except Exception:
    parse_offer_id = None

BASE = "https://api.partner.market.yandex.ru"
YM_BASE = 910000


def synth_sku(offer_id: str) -> int:
    return int(hashlib.sha1(str(offer_id).encode("utf-8")).hexdigest()[:15], 16)


class YMClient:
    def __init__(self, api_key: str, timeout: int = 60, retries: int = 3):
        self.key = api_key
        self.timeout = timeout
        self.retries = max(1, retries)

    def _req(self, path, body=None, method="GET", params=None):
        url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        last = None
        for attempt in range(self.retries):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Api-Key": self.key, "Content-Type": "application/json", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    d = json.loads(r.read().decode("utf-8"))
                if isinstance(d, dict) and str(d.get("status") or "").upper() == "ERROR":
                    raise RuntimeError("ЯМ API вернул status=ERROR: " + json.dumps(d.get("errors") or d)[:160])
                return d
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (429, 500, 502, 503, 504) and attempt < self.retries - 1:
                    time.sleep(3 * (attempt + 1)); continue
                body_txt = ""
                try:
                    body_txt = e.read().decode("utf-8", "replace")[:160]
                except Exception:
                    pass
                raise RuntimeError(f"ЯМ HTTP {e.code}: {body_txt or e.reason}") from None
            except urllib.error.URLError as e:
                last = e
                if attempt < self.retries - 1:
                    time.sleep(3 * (attempt + 1)); continue
                raise RuntimeError(f"ЯМ сеть: {e.reason}") from None
        raise RuntimeError(f"ЯМ: нет ответа ({last})")

    def campaigns(self) -> list:
        d = self._req("/v2/campaigns")
        res = d.get("result") if isinstance(d.get("result"), dict) else d
        return res.get("campaigns") or []

    def probe(self, timeout: int = 20, campaign_id=None) -> dict:
        """Read-only проверка ключа. Если передан campaign_id — проверяем, что он виден этим ключом."""
        info = {"ok": False}
        self.timeout = min(self.timeout, timeout)
        self.retries = min(self.retries, 2)
        try:
            cs = self.campaigns()
            info["campaigns"] = [{"id": c.get("id"), "domain": c.get("domain"),
                                  "name": c.get("clientName") or c.get("domain") or str(c.get("id"))}
                                 for c in cs]
            ids = {str(c.get("id")) for c in cs}
            if campaign_id:
                info["campaign_id"] = str(campaign_id)
                info["campaign_visible"] = str(campaign_id) in ids
                if not info["campaign_visible"]:
                    info["error"] = f"Campaign ID {campaign_id} не виден этим ключом; проверьте ID магазина (не Business ID)"
                    return info
                hit = next((c for c in info["campaigns"] if str(c.get("id")) == str(campaign_id)), None)
                if hit:
                    info["name"] = hit.get("name")
            elif cs:
                info["name"] = info["campaigns"][0]["name"]
                info["campaign_id"] = cs[0].get("id")
            info["ok"] = True
        except Exception as e:
            info["error"] = str(e)[:160]
        return info

    def orders(self, campaign_id, d_from, d_to) -> list:
        if not campaign_id:
            raise RuntimeError("ЯМ: не указан campaign_id магазина")
        out, token, pages = [], None, 0
        while pages < 1000:
            params = {"limit": 200}
            if token:
                params["pageToken"] = token
            d = self._req(f"/v2/campaigns/{campaign_id}/stats/orders",
                          {"dateFrom": d_from, "dateTo": d_to}, method="POST", params=params)
            res = d.get("result") if isinstance(d.get("result"), dict) else d
            batch = res.get("orders") or []
            out.extend(batch)
            pages += 1
            token = ((res.get("paging") or {}).get("nextPageToken"))
            if not token or not batch:
                break
        return out


def _buyer_total(item, cnt):
    for p in (item.get("prices") or []):
        if str(p.get("type") or "").upper() == "BUYER":
            if p.get("total") is not None:
                return float(p["total"])
            if p.get("costPerItem") is not None:
                return float(p["costPerItem"]) * cnt
    # запасной путь: старые поля, если вдруг встретятся
    price = item.get("buyerPrice") or item.get("price")
    return float(price or 0) * cnt


def ingest_ym(conn, cab_id: int, api_key: str, campaign_id, d_from: str, d_to: str,
              force: bool = False, sources=None, client=None) -> dict:
    import database as db
    src = set(sources) if sources else {"sales", "finance", "postings", "products"}
    if not (src & {"sales", "finance", "postings", "products"}):
        return {"status": "SKIPPED", "notes": "источники ЯМ не выбраны"}
    if not force and db.already_synced(conn, cab_id, "ym", d_from, d_to):
        return {"status": "SKIPPED", "notes": "уже синхронизировано"}
    campaign_id = str(campaign_id or "").strip()
    if not campaign_id or not campaign_id.isdigit():
        raise RuntimeError("ЯМ: укажите числовой Campaign ID магазина (не Business ID)")
    cl = client or YMClient(api_key)
    orders = cl.orders(campaign_id, d_from, d_to)
    prod, fe = {}, []
    agg = defaultdict(lambda: [0.0, 0, 0])   # revenue, ordered_units, returns_count
    for o in orders:
        if o.get("fake"):
            continue
        d = str(o.get("creationDate") or "")[:10]
        if not d:
            continue
        status = str(o.get("status") or "").upper()
        cancelled = status.startswith("CANCELLED") or status in ("UNPAID", "LOST")
        # initialItems — первоначальный состав заказа (для отменённых items пуст)
        items = (o.get("initialItems") if cancelled else o.get("items")) or o.get("items") or []
        oid = str(o.get("id") or "")
        for idx, it in enumerate(items):
            if it.get("shopServiceType"):
                continue
            offer = str(it.get("shopSku") or it.get("offerId") or "").strip()
            if not offer:
                continue
            cnt = int(it.get("initialCount") if cancelled and it.get("initialCount") is not None
                      else it.get("count") or 1)
            if cnt <= 0:
                continue
            rev = _buyer_total(it, cnt)
            sku = synth_sku(offer)
            parsed = parse_offer_id(offer) if parse_offer_id else {"model": offer, "color": "", "size": ""}
            prod.setdefault(sku, (cab_id, sku, offer, parsed.get("model") or offer,
                                  parsed.get("color") or "", parsed.get("size") or "", "", sku,
                                  it.get("offerName") or offer, 0))
            fe.append((cab_id, d, f"{oid}:{idx}:{offer}", sku, "order", 0, cnt, rev, rev, 0, 0, 0))
            a = agg[(sku, d)]
            a[0] += rev
            a[1] += cnt
            # возвраты/невыкуп по позициям
            for det in (it.get("details") or []):
                dc = int(det.get("itemCount") or 0)
                if dc <= 0:
                    continue
                st = str(det.get("itemStatus") or "").upper()
                dd = str(det.get("updateDate") or o.get("statusUpdateDate") or d)[:10]
                ev = "return" if st == "RETURNED" else "reject_flow" if st == "REJECTED" else None
                if not ev:
                    continue
                unit = rev / cnt if cnt else 0
                fe.append((cab_id, dd, f"{oid}:{idx}:{offer}:{ev}:{dd}", sku, ev, 0, dc,
                           -unit * dc, -unit * dc, 0, 0, 0))
                b = agg[(sku, dd)]
                b[2] += dc
    if prod:
        conn.executemany("""INSERT INTO products
            (cabinet_id,sku,offer_id,model,color,size,barcode,product_id,name,is_archived)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cabinet_id,sku) DO UPDATE SET
              offer_id=excluded.offer_id, model=excluded.model, color=excluded.color,
              size=excluded.size, name=excluded.name""", list(prod.values()))
    if fe:
        conn.executemany("""INSERT OR REPLACE INTO finance_events
            (cabinet_id,date,accrual_id,sku,event,type_id,qty,sale_amount,realiz,commission,logistics,amount)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", fe)
    srows = [(cab_id, sku, d, v[0], v[1], v[2], 0) for (sku, d), v in agg.items()]
    if srows:
        conn.executemany("""INSERT INTO sales
            (cabinet_id,sku,date,revenue,ordered_units,returns_count,payout)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(cabinet_id,sku,date) DO UPDATE SET
              revenue=excluded.revenue, ordered_units=excluded.ordered_units,
              returns_count=excluded.returns_count""", srows)
    conn.commit()
    try:
        db.normalize_mp_labels(conn)   # единая парадигма имён с Ozon
    except Exception:
        pass
    return {"status": "OK", "orders": len(orders), "sales": len(srows),
            "finance_events": len(fe), "products": len(prod),
            "date_from": d_from, "date_to": d_to,
            "notes": "ЯМ: загружены заказы; комиссии/выплаты — следующий этап"}
