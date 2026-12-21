# -*- coding: utf-8 -*-
"""Парсеры бизнес-сущностей.

ГЛАВНОЕ ПРАВИЛО (одежда, Ozon):
    offer_id = МОДЕЛЬ/ЦВЕТ/РАЗМЕР   (каждый размер+цвет — отдельный SKU)

Исключения:
    "Дейзи-3/46"     -> модель=Дейзи-3, размер=46, цвет="Без цвета"
    "Амели/1/50"     -> модель=Амели,   цвет/принт=1, размер=50
"""

import re

UNKNOWN_SIZE = "Unknown"   # размер не распознан
NO_COLOR = "Без цвета"


def canon_norm(s) -> str:
    """Ключ для сопоставления написаний: регистр/пробелы/ё не важны."""
    return re.sub(r"\s+", " ", str(s or "").strip()).casefold().replace("ё", "е")


def display_model(s) -> str:
    """Единый вид названия модели, когда эталона Ozon нет: First-letter upper."""
    t = re.sub(r"\s+", " ", str(s or "").strip())
    return t[:1].upper() + t[1:] if t else t


def split_model_color(art: str):
    """Единый разбор артикула WB/ЯМ на (model, color).

    Поддерживает «Модель/Цвет», «Модель-Цвет», «Модель/Цвет/Размер».
    Размер НЕ возвращаем (он отдельное поле). Цвет-хвост не должен быть размером.
    """
    raw = re.sub(r"\s+", " ", str(art or "").strip())
    if not raw:
        return ("", "")
    if "/" in raw:
        parts = [x.strip() for x in raw.split("/")]
        # ВАЖНО: у WB и ЯМ артикул продавца двухчастный — «Модель/Цвет»,
        # а размер лежит в отдельном поле карточки (techSize). Ozon же пишет
        # «Модель/Размер». Поэтому хвост считаем размером ТОЛЬКО если он
        # действительно похож на размер; иначе это цвет («Рыбка/винный»).
        if len(parts) == 2:
            model, tail = parts
            color, size = _split_stuck_size(tail)
            if color:
                return (model, color)
            if _is_valid_size(tail):
                return (model, "")
            return (model, tail)
        p = parse_offer_id(raw)
        color = p.get("color") or ""
        return (p.get("model") or raw, "" if color == NO_COLOR else color)
    if "-" in raw:
        head, tail = raw.rsplit("-", 1)
        if head and tail and not _is_valid_size(tail) and not tail.isdigit():
            return (head.strip(), tail.strip())
    return (raw, "")


def size_sort_key(s):
    """Числовая сортировка размеров: 42 < 44 < 46; не-число — в конец по алфавиту."""
    t = str(s or "").strip()
    m = re.search(r"\d+(?:[.,]\d+)?", t)
    if m:
        return (0, float(m.group(0).replace(",", ".")), t)
    return (1, 0.0, t.casefold())

# ============================================================
# Группы статусов отправлений (Этап 2, ТЗ заказчика)
# ============================================================
STATUS_GROUPS = {
    # В пути
    "awaiting_deliver": "in_transit",
    "delivering": "in_transit",
    "sent_by_seller": "in_transit",
    # сервисные статусы "заказ создан, ещё не отменён и не выкуплен" — тоже в пути
    "awaiting_packaging": "in_transit",
    "awaiting_verification": "in_transit",
    "acceptance_in_progress": "in_transit",
    "awaiting_registration": "in_transit",
    # Выкуплено
    "delivered": "delivered",
    # Отмены / Отказы
    "cancelled": "rejected",
    "canceled": "rejected",
    "not_picked": "rejected",
    "client_arbitration": "rejected",
    # Возвраты после выкупа
    "returned": "returned",
}


def status_group(status: str) -> str:
    return STATUS_GROUPS.get((status or "").lower(), "other")

# «Слипшиеся» цвет+размер в 2-частных артикулах: "Теона/Графитовый42".
# Разделяем, только если хвост — валидный размер одежды (цифры 30..180,
# диапазон "48-50", детские ростовки "104-110", буквы XS..XXXL).
_STUCK_RE = re.compile(
    r"^(?P<color>[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z\- ]*?)"
    r"(?P<size>\d{2,3}(?:\s*[-–—]\s*\d{2,3})?|(?:[2-6]?X{0,3}[SML]))$"
)


def _is_valid_size(token: str) -> bool:
    """Проверяет, что токен похож на размер одежды (не на '100500')."""
    t = token.replace("\u2013", "-").replace("\u2014", "-").replace(" ", "")
    if re.fullmatch(r"[2-6]?X{0,3}[SML]", t, re.IGNORECASE):
        return True
    nums = re.findall(r"\d{2,3}", t)
    if not nums or not re.fullmatch(r"\d{2,3}(-\d{2,3})?", t):
        return False
    return all(20 <= int(n) <= 180 for n in nums)


def _split_stuck_size(token: str):
    """'Графитовый42' -> ('Графитовый', '42'); иначе (None, token)."""
    t = (token or "").strip()
    if _is_valid_size(t):
        return None, t          # уже чистый размер ("46", "XL", "48-50") — не трогаем
    m = _STUCK_RE.match(t)
    if m and _is_valid_size(m.group("size")):
        return m.group("color").strip(), m.group("size").strip()
    return None, t


def parse_offer_id(offer_id: str) -> dict:
    """Разбирает артикул продавца на (model, color, size).

    Правила:
      * делим по "/" ;
      * 3 части        -> [Модель, Цвет, Размер];
      * 2 части        -> [Модель, Размер], цвет = "Без цвета";
      * >3 частей      -> модель = всё кроме последних двух частей
                          (защита от "/" внутри названия модели);
      * 1 часть        -> только модель (size=None, цвет = "Без цвета");
      * пустой цвет    -> "Без цвета";
    * размер не распознан -> "Unknown" (товар всё равно заносится).
    """
    raw = (offer_id or "").strip()
    if not raw:
        return {"model": "", "color": NO_COLOR, "size": UNKNOWN_SIZE}

    parts = [p.strip() for p in raw.split("/")]

    if len(parts) == 1:
        return {"model": parts[0], "color": NO_COLOR, "size": UNKNOWN_SIZE}

    if len(parts) == 2:
        model, tail = parts
        color, size = _split_stuck_size(tail)   # "Графитовый42" -> цвет + размер
        return {"model": model, "color": color or NO_COLOR, "size": size or UNKNOWN_SIZE}

    # 3 и более частей: последние две — цвет и размер
    *model_parts, color, size = parts
    model = "/".join(model_parts)
    return {
        "model": model,
        "color": color if color else NO_COLOR,
        "size": size or UNKNOWN_SIZE,
    }


# ============================================================
# Парсер финансового отчёта /v1/finance/accrual/by-day
# ============================================================

def _amount(money) -> float:
    """{"amount": "-8320", "currency": "RUB"} -> -8320.0"""
    if not money:
        return 0.0
    try:
        return float(money.get("amount", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def parse_accrual(accrual: dict, storage_ids: set, logistics_ids: set,
                  commission_ids: set, ad_ids: set = frozenset()) -> list:
    """Превращает одну запись начислений в строки агрегатов.

    Возвращает список кортежей:
        (sku:int, commission:float, logistics:float, storage:float,
         ads:float, other:float, payout:float, is_cabinet_level:bool)

    payout — сумма к выводу (total_amount начисления, знак Ozon:
             положительный = начислено продавцу).
    ads    — рекламные/promotion-списания (уже входят в payout!).
    sku = 0 — уровень кабинета (NON_ITEM без товара).
    """
    out = []
    category = accrual.get("accrued_category")
    total = _amount(accrual.get("total_amount"))

    def classify(tid, amt, acc):
        """Раскладывает услугу по корзинам: acc = [comm, logi, stor, ads, other]."""
        if tid in commission_ids:
            acc[0] += amt
        elif tid in logistics_ids:
            acc[1] += amt
        elif tid in storage_ids:
            acc[2] += amt
        elif tid in ad_ids:
            acc[3] += amt
        else:
            acc[4] += amt

    # --- 1. POSTING: продажа/возврат по отправлению, есть товары ---
    posting = accrual.get("posting")
    if posting:
        n_products = len(posting.get("products") or []) or 1
        share = total / n_products  # total_amount разносим по товарам отправления
        for pr in posting.get("products") or []:
            sku = int(pr.get("sku") or 0)
            acc = [0.0, 0.0, 0.0, 0.0, 0.0]   # comm, logi, stor, ads, other

            comm_obj = pr.get("commission") or {}
            # sale_commission и commission в ответе дублируют друг друга —
            # берём одно значение, чтобы не задвоить комиссию.
            acc[0] += _amount(comm_obj.get("sale_commission") or comm_obj.get("commission"))

            delivery = pr.get("delivery") or {}
            for svc in delivery.get("services") or []:
                classify(int(svc.get("type_id") or 0), _amount(svc.get("accrued")), acc)

            out.append((sku, *acc, share, False))
        return out

    # --- 2. ITEM: товарные услуги без отправления (хранение, продвижение...) ---
    item_fees = accrual.get("item_fees")
    if item_fees:
        for fee_group in item_fees.get("fees") or []:
            sku = int(fee_group.get("sku") or 0)
            acc = [0.0, 0.0, 0.0, 0.0, 0.0]
            for fee in fee_group.get("fees") or []:
                classify(int(fee.get("type_id") or 0), _amount(fee.get("accrued")), acc)
            # payout данного SKU = сумма ЕГО услуг (total_amount начисления
            # относится ко всем SKU группы — его нельзя брать целиком!)
            group_total = sum(acc)
            out.append((sku, *acc, group_total, False))
        return out

    # --- 3. NON_ITEM: уровень кабинета (штрафы, подписки...) ---
    non_item = accrual.get("non_item_fee")
    if non_item:
        acc = [0.0, 0.0, 0.0, 0.0, 0.0]
        classify(int(non_item.get("type_id") or 0), _amount(non_item.get("accrued")), acc)
        out.append((0, *acc, total, True))
        return out

    # --- 4. container_fees / прочее: уровень кабинета ---
    if category or total:
        out.append((0, 0.0, 0.0, 0.0, 0.0, total, total, True))
    return out


# ============================================================
# Событийная выгрузка начислений (для TrueStats-отчётности)
# ============================================================

def accrual_events(accrual: dict) -> list:
    """Одна запись accrual -> строки finance_events.

    Классификация событий:
      sale        — выкуп (sale_amount > 0): qty, sale_amount, realiz=sp+coin;
      return      — возврат после выкупа (sale_amount < 0);
      reject_flow — невыкуп: обратная логистика (услуги содержат type 59);
      posting_fee — прочие услуги отправления (логистика отгрузки и т.п.);
      item_fee    — товарные услуги по SKU (хранение, продвижение type 3...);
      nonitem_fee — кабинетный уровень (Продвижение type 54, штрафы...);
      other_fee   — контейнеры/прочее без структуры.
    """
    rows = []
    aid = int(accrual.get("accrual_id") or 0)
    date = (accrual.get("date") or "")[:10]
    total = _amount(accrual.get("total_amount"))
    base = {"cabinet_id": None, "date": date, "accrual_id": aid}

    posting = accrual.get("posting")
    if posting:
        products = posting.get("products") or []
        n = len(products) or 1
        for pr in products:
            sku = int(pr.get("sku") or 0)
            q = int(pr.get("quantity") or 1)
            comm = pr.get("commission") or {}
            sa = _amount(comm.get("sale_amount"))
            sp = _amount(comm.get("sale_price"))
            coin = _amount(comm.get("coinvestment"))
            sc = _amount(comm.get("sale_commission") or comm.get("commission"))
            dl = (pr.get("delivery") or {})
            dlv_total = _amount(dl.get("total_accrued"))
            tids = {int(s.get("type_id") or 0) for s in dl.get("services") or []}
            if sa > 0:
                ev = "sale"
            elif sa < 0 or (sc > 0 and tids):
                ev = "return"
            elif 59 in tids:
                ev = "reject_flow"
            else:
                ev = "posting_fee"
            rows.append({**base, "sku": sku, "event": ev, "type_id": 0, "qty": q,
                         "sale_amount": sa, "realiz": (sp + coin) if sa > 0 else 0.0,
                         "commission": sc, "logistics": dlv_total,
                         "amount": total / n})
        return rows

    item_fees = accrual.get("item_fees")
    if item_fees:
        for g in item_fees.get("fees") or []:
            sku = int(g.get("sku") or 0)
            q = int(g.get("quantity") or 0)
            for fee in g.get("fees") or []:
                rows.append({**base, "sku": sku, "event": "item_fee",
                             "type_id": int(fee.get("type_id") or 0), "qty": q,
                             "amount": _amount(fee.get("accrued"))})
        return rows

    non_item = accrual.get("non_item_fee")
    if non_item:
        rows.append({**base, "sku": 0, "event": "nonitem_fee",
                     "type_id": int(non_item.get("type_id") or 0), "qty": 0,
                     "amount": _amount(non_item.get("accrued"))})
        return rows

    if total:
        rows.append({**base, "sku": 0, "event": "other_fee", "type_id": 0,
                     "qty": 0, "amount": total})
    return rows


# ============================================================
# Парсер отчёта Performance API (JSON, формат {"<campaign_id>": {...}})
# ============================================================

_PERF_FIELD_ALIASES = {
    "views":  ("views", "impressions", "shows", "показы"),
    "clicks": ("clicks", "клики"),
    "ctr":    ("ctr", "CTR"),
    "cost":   ("moneySpent", "money_spent", "spent", "расход"),
    "orders": ("orders", "заказы"),
    "orders_money": ("ordersMoney", "orders_money", "выручка"),
    "sku":    ("sku", "SKU", "offer_id"),
    "date":   ("date", "day", "дата"),
}


def _to_num(v, as_int=False):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v) if as_int else float(v)
    s = str(v).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        return int(float(s)) if as_int else float(s)
    except ValueError:
        return None


def _normalize_date(v: str, fallback: str) -> str:
    """Performance отдаёт дату то 'YYYY-MM-DD', то 'DD.MM.YYYY' — приводим к ISO."""
    s = str(v or "").strip()[:10]
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return s
    return fallback


def parse_perf_report(report_json: dict, date_from: str, date_to: str) -> list:
    """Отчёт Performance -> строки (campaign_id, date, sku, views, clicks,
    ctr, cost, orders, orders_money)."""
    rows_out = []
    for campaign_id, camp_data in (report_json or {}).items():
        report = (camp_data or {}).get("report") or {}
        rows = report.get("rows") or []
        if not rows:
            # пустой отчёт — фиксируем нулевую строку, чтобы период был закрыт
            rows_out.append((str(campaign_id), date_from, "", 0, 0, None, 0.0, 0, 0.0))
            continue
        for row in rows:
            get = lambda *names: next((row[n] for n in names if n in row), None)
            vals = {}
            for field, aliases in _PERF_FIELD_ALIASES.items():
                vals[field] = get(*aliases)
            date = _normalize_date(vals["date"], date_from)
            rows_out.append((
                str(campaign_id),
                date,
                str(vals["sku"] or ""),
                _to_num(vals["views"], True) or 0,
                _to_num(vals["clicks"], True) or 0,
                _to_num(vals["ctr"]),
                _to_num(vals["cost"]) or 0.0,
                _to_num(vals["orders"], True) or 0,
                _to_num(vals["orders_money"]) or 0.0,
            ))
    return rows_out
