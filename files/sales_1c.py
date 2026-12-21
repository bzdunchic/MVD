# -*- coding: utf-8 -*-
"""NEXORA v3.2 — ПРОДАЖИ 1С ПО КОНТРАГЕНТАМ → ПРОЕКТЫ (кабинеты площадок).

ЧТО ЗА ОТЧЁТ
------------
1С УПП → «Продажи» → группировки строк:
    Контрагент (иерархия) → Номенклатура → Характеристика номенклатуры
колонки — по месяцам, показатели «Сумма продажи в RUB» и «Количество».

Иерархия задаётся ОТСТУПОМ ячейки B (indent в styles.xml):
    0 — группа контрагентов («Комиссионеры», «Покупатели», «Сотрудники», «Прочие»)
    1 — контрагент («РВБ ООО», «Группрайс, ООО», …)
    2 — номенклатура («Блуза "Вуаль-4", шт»)
    3 — характеристика («54 (170-108-114), ГОЛУБОЙ») = размер + цвет

ПОЧЕМУ НЕЛЬЗЯ ПРОСТО ВЗЯТЬ «РВБ ООО» КАК ОДИН КАБИНЕТ
----------------------------------------------------
РВБ — объединённая компания Wildberries. В 1С это ОДИН контрагент на все наши
кабинеты WB (Monill, Детский бум, Виотекс). Разложить его по кабинетам можно
только через каталог площадки (catalog.py): модель/цвет/размер → карточка →
кабинет. Что не сопоставилось — уходит в «Не распределено» и показывается явно.

ПОТОКОВОЕ ЧТЕНИЕ
----------------
Лист отчёта — десятки мегабайт XML. DOM-разбор съедает память (проверено:
процесс убивался по OOM). Поэтому iterparse + очистка узлов.
"""
from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET
import zipfile

import parsers

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

MONTHS_RU = ["январ", "феврал", "март", "апрел", "ма", "июн",
             "июл", "август", "сентябр", "октябр", "ноябр", "декабр"]

# Контрагенты-площадки. Ключ — нормализованное вхождение в имени из 1С.
# marketplace=None означает «опт/прочее» — в свод площадок не попадает.
COUNTERPARTY_MAP = [
    ("рвб",              "wb",   "Wildberries (РВБ)"),
    ("вайлдберриз",      "wb",   "Wildberries"),
    ("вилдберис",        "wb",   "Wildberries"),
    ("интернет решения", "ozon", "Ozon"),
    ("озон",             "ozon", "Ozon"),
    ("яндекс маркет",    "ym",   "Яндекс Маркет"),
    ("яндекс.маркет",    "ym",   "Яндекс Маркет"),
    ("маркетплейс яндекс", "ym", "Яндекс Маркет"),
]

# Группы 1С, которые заведомо НЕ маркетплейсы.
NON_MP_GROUPS = {"покупатели", "сотрудники", "прочие", "покупатели 2020", "прочие "}


def norm(s) -> str:
    return parsers.canon_norm(s)


def marketplace_of(counterparty: str):
    """Контрагент 1С → площадка. None = не маркетплейс (опт, розница, сотрудники)."""
    n = norm(counterparty)
    for needle, mk, label in COUNTERPARTY_MAP:
        if needle in n:
            return mk, label
    return None, None


def model_of(nomenclature: str) -> str:
    """«Блуза "Вуаль-4", шт» → «Вуаль-4». Кавычки — эталон имени модели в 1С."""
    s = str(nomenclature or "").strip()
    m = re.search(r'[«"\u201c]([^»"\u201d]+)[»"\u201d]', s)
    if m:
        return m.group(1).strip()
    s = re.sub(r",\s*(шт|компл|комплект)\.?\s*$", "", s, flags=re.I)
    return s.strip()


def category_of(nomenclature: str) -> str:
    """Тип изделия = первое слово до кавычки («Блуза», «Костюм», «Платье»)."""
    s = str(nomenclature or "").strip()
    head = re.split(r'[«"\u201c]', s)[0].strip()
    return head.rstrip(",").strip()


def char_of(characteristic: str):
    """«54 (170-108-114), ГОЛУБОЙ» → ('54', 'ГОЛУБОЙ').

    В детском ассортименте размер идёт с ростом-обхватами; берём первое число.
    Если запятой нет — вся строка считается размером (бывает «S» / «54»).
    """
    s = str(characteristic or "").strip()
    if not s:
        return "", ""
    if "," in s:
        left, right = s.split(",", 1)
        color = right.strip()
    else:
        left, color = s, ""
    m = re.match(r"\s*(\d{1,3})", left)
    size = m.group(1) if m else left.strip()
    return size, color


def num(v) -> float:
    if v is None or v == "":
        return 0.0
    try:
        return float(str(v).replace("\xa0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return 0.0


# --------------------------------------------------------------- XLSX поток
def _col_index(ref: str) -> int:
    idx = 0
    for ch in ref:
        if ch.isalpha():
            idx = idx * 26 + ord(ch.upper()) - 64
        else:
            break
    return idx - 1


def iter_xlsx(path, sheet: int = 0):
    """Потоково: (номер_строки, отступ_ячейки_B, [значения]).

    Регистр имён внутри zip у 1С бывает разный (SharedStrings.xml vs
    sharedStrings.xml) — ищем без учёта регистра.
    """
    z = zipfile.ZipFile(str(path))
    names = {n.lower(): n for n in z.namelist()}
    shared = []
    ss = names.get("xl/sharedstrings.xml")
    if ss:
        for _, el in ET.iterparse(z.open(ss), events=("end",)):
            if el.tag == NS + "si":
                shared.append("".join(t.text or "" for t in el.iter(NS + "t")))
                el.clear()
    indents = []
    st = names.get("xl/styles.xml")
    if st:
        root = ET.fromstring(z.read(st))
        xfs = root.find(NS + "cellXfs")
        if xfs is not None:
            for xf in xfs:
                al = xf.find(NS + "alignment")
                indents.append(int(al.get("indent", "0")) if al is not None else 0)
    sheets = sorted(n for low, n in names.items()
                    if low.startswith("xl/worksheets/sheet") and low.endswith(".xml"))
    target = sheets[sheet] if sheet < len(sheets) else sheets[0]
    r = -1
    with z.open(target) as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag != NS + "row":
                continue
            r += 1
            cells, indent = {}, 0
            for c in el.findall(NS + "c"):
                ref = c.get("r") or ""
                i = _col_index(ref)
                t = c.get("t")
                v = c.find(NS + "v")
                if t == "inlineStr":
                    ie = c.find(NS + "is")
                    val = "".join(x.text or "" for x in ie.iter(NS + "t")) if ie is not None else ""
                elif t == "s":
                    val = shared[int(v.text)] if v is not None and v.text else ""
                else:
                    val = v.text if v is not None else ""
                cells[i] = val
                if i == 1:
                    try:
                        indent = indents[int(c.get("s", "0"))]
                    except (ValueError, IndexError):
                        indent = 0
            width = max(cells) + 1 if cells else 0
            yield r, indent, [cells.get(i, "") for i in range(width)]
            el.clear()
    z.close()


def _month_columns(rows_head):
    """Шапка с месяцами → {колонка_суммы: 'YYYY-MM'}."""
    year = None
    for _, _, v in rows_head:
        m = re.search(r"(20\d{2})", " ".join(str(x) for x in v))
        if m:
            year = int(m.group(1))
            break
    colmap = {}
    for _, _, v in rows_head:
        hits = {}
        for c, val in enumerate(v):
            s = str(val or "").strip().lower()
            for i, mn in enumerate(MONTHS_RU):
                if s.startswith(mn):
                    ym = re.search(r"(20\d{2})", s)
                    hits[c] = f"{int(ym.group(1)) if ym else year}-{i + 1:02d}"
                    break
        if hits:
            colmap = hits
            break
    return colmap


UNIT_RE = re.compile(r",\s*(шт|компл|комплект|пар|упак)\.?\s*$", re.I)


def looks_like_nomenclature(name: str) -> bool:
    """Номенклатура 1С всегда с единицей измерения: «Блуза "Вуаль-4", шт»."""
    return bool(UNIT_RE.search(str(name or "").strip()))


def parse_sales(path, progress=None):
    """Отчёт 1С → строки уровня «контрагент / модель / размер / цвет / месяц».

    Иерархию НЕЛЬЗЯ читать по фиксированному отступу: внутри группы
    «ЮР лица через МП» 1С добавляет ещё один уровень контрагентов, и
    номенклатура уезжает с 2-го отступа на 3-й, а характеристика — на 4-й/5-й.
    Поэтому:
      * лист = строка, у которой следующая строка НЕ глубже (нет детей);
      * номенклатура = ближайший предок с единицей измерения («, шт»);
      * контрагент = предок непосредственно над номенклатурой.
    Так сумма листьев совпадает с «Итогом» отчёта, а не удваивается.
    """
    head, it = [], iter_xlsx(path)
    for item in it:
        head.append(item)
        if len(head) >= 14:
            break
    colmap = _month_columns(head)
    period = ""
    for _, _, v in head:
        s = str(v[1] if len(v) > 1 else "")
        if s.lower().startswith("период"):
            period = s.split(":", 1)[-1].strip()
            break

    leaves, cp_totals = [], {}
    grand = None
    stack = []            # [(indent, name)] — путь текущей строки
    pending = None        # строка, ждём следующую, чтобы понять: лист или узел

    def emit(item, is_leaf):
        nonlocal grand
        r, ind, v = item
        name = str(v[1] if len(v) > 1 else "").strip()
        if not name:
            return
        if name == "Итог" and ind == 0:
            grand = {"amount": num(v[-2]) if len(v) >= 2 else 0.0,
                     "qty": num(v[-1]) if len(v) >= 1 else 0.0}
            return
        while stack and stack[-1][0] >= ind:
            stack.pop()
        stack.append((ind, name))
        if not is_leaf:
            return
        # Обычно лист — характеристика, а номенклатура лежит выше.
        # Но у части позиций 1С характеристик нет вовсе, и лист — сама
        # номенклатура («Тюль 3,0х2,5 органза, шт» без детей). Такие строки
        # тоже деньги: раньше они терялись, и сумма не сходилась с «Итогом».
        if looks_like_nomenclature(name):
            nom_i = len(stack) - 1
            size, color = "", ""
        else:
            nom_i = None
            for i in range(len(stack) - 2, -1, -1):
                if looks_like_nomenclature(stack[i][1]):
                    nom_i = i
                    break
            size, color = char_of(name)
        if nom_i is None:
            return                      # итог группы без номенклатуры — пропускаем
        nomenclature = stack[nom_i][1]
        counterparty = stack[nom_i - 1][1] if nom_i >= 1 else ""
        group = stack[0][1] if stack else ""
        model = model_of(nomenclature)
        months = {}
        for c, ym in colmap.items():
            a = num(v[c]) if c < len(v) else 0.0
            q = num(v[c + 1]) if c + 1 < len(v) else 0.0
            if a or q:
                months[ym] = {"amount": a, "qty": q}
        if not months:
            return
        rec = {"counterparty": counterparty, "group": group,
               "marketplace": marketplace_of(counterparty)[0],
               "nomenclature": nomenclature, "model": model,
               "category": category_of(nomenclature),
               "size": size, "color": color, "months": months,
               "amount": sum(x["amount"] for x in months.values()),
               "qty": sum(x["qty"] for x in months.values())}
        leaves.append(rec)
        t = cp_totals.setdefault(counterparty, {
            "group": group, "marketplace": marketplace_of(counterparty)[0],
            "label": marketplace_of(counterparty)[1], "amount": 0.0, "qty": 0.0})
        t["amount"] += rec["amount"]
        t["qty"] += rec["qty"]

    for item in it:
        if item[0] < 13:
            continue
        name = str(item[2][1] if len(item[2]) > 1 else "").strip()
        if not name:
            continue
        if pending is not None:
            emit(pending, is_leaf=(item[1] <= pending[1]))
        pending = item
        if progress and item[0] % 10000 == 0:
            progress(f"1С: прочитано строк {item[0]}")
    if pending is not None:
        emit(pending, is_leaf=True)

    for t in cp_totals.values():
        t["amount"] = round(t["amount"], 2)
        t["qty"] = round(t["qty"], 3)
    return {"period": period, "months": sorted(set(colmap.values())),
            "leaves": leaves, "counterparties": cp_totals, "grand": grand}


# ------------------------------------------------------- разложение по кабинетам
def split_by_cabinet(conn, parsed, catalog_index=None):
    """Строки 1С по площадкам → конкретные кабинеты через каталог площадки.

    Возвращает свод по кабинетам, по моделям и ЯВНЫЙ список несопоставленного.
    Ничего не размазываем пропорционально — это запрещено правилом №1.
    """
    import catalog
    idx = catalog_index or catalog.build_index(conn)
    names = {}
    try:
        for r in conn.execute("SELECT client_id, marketplace, label, slug FROM mp_accounts"):
            names[(r["marketplace"], r["client_id"])] = {"name": r["label"], "slug": r["slug"]}
    except Exception:
        pass

    by_acc, unmatched, by_method = {}, [], {}
    non_mp = {"amount": 0.0, "qty": 0.0, "counterparties": {}}
    for leaf in parsed["leaves"]:
        mk = leaf["marketplace"]
        if not mk:
            non_mp["amount"] += leaf["amount"]
            non_mp["qty"] += leaf["qty"]
            c = non_mp["counterparties"].setdefault(leaf["counterparty"], {"amount": 0.0, "qty": 0.0})
            c["amount"] += leaf["amount"]
            c["qty"] += leaf["qty"]
            continue
        # В 1С нет ШК, поэтому ключ — модель (+цвет/размер для проверки).
        rec, how = catalog.resolve(idx, model=leaf["model"])
        if rec and rec["marketplace"] != mk:
            rec, how = None, "none"
        by_method[how] = by_method.get(how, 0) + 1
        if not rec:
            unmatched.append({"counterparty": leaf["counterparty"], "model": leaf["model"],
                              "category": leaf["category"], "size": leaf["size"],
                              "color": leaf["color"], "amount": leaf["amount"],
                              "qty": leaf["qty"]})
            continue
        key = (mk, rec["cabinet_id"])
        meta = names.get(key, {})
        acc = by_acc.setdefault(key, {
            "marketplace": mk, "cabinet_id": rec["cabinet_id"],
            "slug": meta.get("slug"), "name": meta.get("name") or f"кабинет {rec['cabinet_id']}",
            "brand": catalog.brand_of(conn, mk, rec["cabinet_id"]),
            "amount": 0.0, "qty": 0.0, "models": {}})
        acc["amount"] += leaf["amount"]
        acc["qty"] += leaf["qty"]
        m = acc["models"].setdefault(leaf["model"], {"model": leaf["model"], "amount": 0.0, "qty": 0.0})
        m["amount"] += leaf["amount"]
        m["qty"] += leaf["qty"]

    accounts = []
    for acc in by_acc.values():
        acc["models"] = sorted(acc["models"].values(), key=lambda x: -x["amount"])
        acc["amount"] = round(acc["amount"], 2)
        acc["qty"] = round(acc["qty"], 3)
        accounts.append(acc)
    accounts.sort(key=lambda a: -a["amount"])

    um_total = round(sum(u["amount"] for u in unmatched), 2)
    mp_total = round(sum(a["amount"] for a in accounts) + um_total, 2)
    return {
        "period": parsed["period"], "months": parsed["months"],
        "accounts": accounts,
        "unmatched": sorted(unmatched, key=lambda x: -abs(x["amount"]))[:500],
        "unmatched_total": um_total,
        "unmatched_rows": len(unmatched),
        "marketplace_total": mp_total,
        "matched_pct": round((mp_total - um_total) / mp_total * 100, 2) if mp_total else None,
        "methods": by_method,
        "non_marketplace": {"amount": round(non_mp["amount"], 2), "qty": round(non_mp["qty"], 3),
                            "counterparties": non_mp["counterparties"]},
        "counterparties": parsed["counterparties"],
        "grand": parsed["grand"],
        "note": ("РВБ ООО в 1С — один контрагент на все кабинеты WB. Разложение по "
                 "кабинетам сделано через каталог площадки (модель → карточка → кабинет). "
                 "Несопоставленное показано отдельно и НЕ распределяется пропорционально."),
    }
