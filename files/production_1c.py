# -*- coding: utf-8 -*-
"""Разбор выгрузок 1С УПП 1.3 (pivot-отчёты) — ТОЛЬКО ЧТЕНИЕ.

Поддерживает:
  • «Анализ доступности товаров на складах» — иерархия Склад → Номенклатура → Характеристика,
    показатели «Остаток» и «Свободный остаток», штрихкод на листовой строке;
  • «Продажи» — иерархия Номенклатура → Характеристика, колонки-месяцы
    (Сумма продажи / Количество), штрихкода в отчёте НЕТ;
  • плоские CSV контрактов production/templates (stock_1c.csv, sales_1c.csv).

Форматы файлов: .xls (BIFF) и .xlsx читаются встроенным модулем xls_lite —
только стандартная библиотека Python, ставить xlrd/openpyxl НЕ нужно.
Если xls_lite не справился, пробуется xlrd/openpyxl (когда они установлены).
Также читаются плоские таблицы (шапка + строки) и CSV (';' UTF-8).
Ничего не пишет в ozon.db и не меняет файлы 1С.
"""
from __future__ import annotations

import csv
import datetime as dt
import re
import zipfile
import unicodedata
from pathlib import Path

# ------------------------------------------------------------------ утилиты

MONTHS_RU = ["январь", "февраль", "март", "апрель", "май", "июнь",
             "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]


def norm(s) -> str:
    """Ключ сопоставления: регистр/пробелы/ё не важны."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip().upper().replace("Ё", "Е")


def strip_unit(n) -> str:
    """«Костюм "Бали", шт» → «Костюм "Бали"»."""
    return re.sub(r",\s*(шт|шт\.|пар|компл|кг|м)\s*$", "", str(n or ""), flags=re.I).strip()


def model_of(nom) -> str:
    """Модель = текст в кавычках внутри номенклатуры, иначе вся строка."""
    m = re.findall(r'["«]([^"»]+)["»]', str(nom or ""))
    return m[-1].strip() if m else strip_unit(nom)


def type_of(nom) -> str:
    """Тип изделия = часть до кавычек («Костюм для девочки»)."""
    return re.sub(r'\s*["«][^"»]+["»].*$', "", strip_unit(nom)).strip()


_BED_RE = re.compile(
    r"КПБ|НАВОЛОЧК|ПОДОДЕЯЛЬНИК|ПРОСТЫН|ПОКРЫВАЛ|ПОЛОТЕНЦ|ТОППЕР|НАМАТРАСНИК|"
    r"ОДЕЯЛ|МАТРАС|НАПЕРНИК|КОМПЛЕКТ ПОСТЕЛЬ|ПЛЕД|БАЙКОВ")
_OTHER_RE = re.compile(r"ФУРНИТУР|ПОЧТОВ|УПАКОВК|ПАКЕТ|ЭТИКЕТК|БИРК|НЕ ИСПОЛЬЗ|УСЛУГ")


def category_of(nom) -> str:
    """apparel = то, что шьём; bedding = постельное/закупка; other = служебное."""
    s = norm(nom)
    if _BED_RE.search(s):
        return "bedding"
    if _OTHER_RE.search(s):
        return "other"
    return "apparel"


def char_of(ch):
    """Характеристика 1С → (размер, цвет).

    «46 (170-92-98), ПЕТРОЛЬ»          → ('46', 'ПЕТРОЛЬ')
    «122 (64-57-73,5) 6...7 лет, ЧЁРНЫЙ»→ ('122', 'ЧЁРНЫЙ')  (запятая внутри скобок не режет)
    «140, ГОЛУБОЙ»                      → ('140', 'ГОЛУБОЙ')
    «42 КАКАО»                          → ('42', 'КАКАО')
    140 / «140»                         → ('140', '')
    """
    if ch is None:
        return "", ""
    s = str(ch).strip()
    if not s:
        return "", ""
    if re.fullmatch(r"\d+([.,]\d+)?", s):
        return s, ""
    depth, cut = 0, None
    for i, c in enumerate(s):
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif c == "," and depth == 0:
            cut = i
    if cut is not None:
        m = re.match(r"\s*(\d+)", s[:cut])
        return (m.group(1) if m else ""), s[cut + 1:].strip()
    m = re.match(r"^(\d+)\s+(.+)$", s)
    if m:
        return m.group(1), m.group(2).strip()
    m = re.match(r"^(\d+)", s)
    return (m.group(1) if m else ""), ""


def barcode_of(v):
    """Штрихкод листовой строки. Числовой float из Excel → строка без .0."""
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else str(v)
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def num(v) -> float:
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except Exception:
        return 0.0


def ean_ok(bc: str) -> bool:
    """Проверка контрольной суммы EAN-13 (не отсекает внутренние 20/29)."""
    s = str(bc or "")
    if not re.fullmatch(r"\d{13}", s):
        return False
    d = [int(x) for x in s]
    return (sum(d[0:12:2]) + 3 * sum(d[1:12:2]) + d[12]) % 10 == 0


# ------------------------------------------------------------------ чтение листов

def _rows_xls(path: Path):
    """BIFF .xls. Основной путь — xls_lite (stdlib), запасной — xlrd."""
    import xls_lite
    try:
        return xls_lite.rows_xls(Path(path))
    except Exception:
        import xlrd                                   # только если он установлен
        book = xlrd.open_workbook(str(path), formatting_info=True)
        sh = book.sheet_by_index(0)
        out = []
        for r in range(sh.nrows):
            try:
                indent = book.xf_list[sh.cell_xf_index(r, 1)].alignment.indent_level
            except Exception:
                indent = 0
            vals = [sh.cell_value(r, c) for c in range(sh.ncols)]
            out.append((r, int(indent or 0), [None if v == "" else v for v in vals]))
        return out


def _rows_xlsx(path: Path):
    """.xlsx. Основной путь — xls_lite (stdlib), запасной — openpyxl."""
    import xls_lite
    try:
        return xls_lite.rows_xlsx(Path(path))
    except Exception:
        import openpyxl
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=False)
        sh = wb.worksheets[0]
        out = []
        for r in range(1, sh.max_row + 1):
            cell = sh.cell(r, 2)
            indent = int(getattr(cell.alignment, "indent", 0) or 0)
            vals = [sh.cell(r, c).value for c in range(1, sh.max_column + 1)]
            out.append((r - 1, indent, vals))
        wb.close()
        return out


def detect_kind(rows) -> str:
    head = " ".join(str(v[2][1] or "") for v in rows[:10]).lower()
    if "анализ доступности" in head or ("склад" in head and "остаток" in head):
        return "stock"
    if "продажи" in head and "по месяцам" in head:
        return "sales"
    if "продажи" in head:
        return "sales"
    return "unknown"


def _period_of(rows):
    for _, _, v in rows[:10]:
        s = str(v[1] or "")
        if s.lower().startswith("период"):
            return s.split(":", 1)[-1].strip()
    return ""


# ------------------------------------------------------------------ остатки

def parse_stock_rows(rows):
    """→ {as_of, warehouses[], leaves[], totals, anomalies[]}"""
    as_of = _period_of(rows)
    wh = nom = None
    leaves, warehouses = [], []
    grand = None
    started = False
    for r, ind, v in rows:
        name = v[1] if len(v) > 1 else None
        s = str(name).strip() if name is not None else ""
        # шапка pivot заканчивается строкой «Характеристика номенклатуры»
        if not started:
            if s.lower().startswith("характеристика"):
                started = True
            continue
        if s == "Итог":
            grand = {"qty": num(v[3]), "free": num(v[4])}
            continue
        if s.lower().startswith(("период", "показатели", "группировк", "отборы", "дополнительные", "сортировка")):
            continue
        # ВАЖНО: листовые строки с ПУСТЫМ именем характеристики участвуют в итогах.
        # Пропускаем только пустые строки верхних уровней (разделители отчёта).
        if not s and ind < 2:
            continue
        if ind == 0:
            wh = s
            warehouses.append({"row": r + 1, "name": s, "qty": num(v[3]), "free": num(v[4])})
        elif ind == 1:
            nom = s
        elif ind >= 2:
            if wh is None:
                continue
            size, color = char_of(name)
            bc = barcode_of(v[2])
            qty, free = num(v[3]), num(v[4])
            if not s and not bc and not qty and not free:
                continue
            flags = []
            if qty < 0:
                flags.append("qty_negative")
            if free < 0:
                flags.append("free_negative")
            if free > qty:
                flags.append("free_gt_qty")
            if not bc:
                flags.append("no_barcode")
            elif not ean_ok(bc):
                flags.append("barcode_checksum")
            if not s:
                flags.append("empty_char")
            leaves.append({
                "row": r + 1, "warehouse": wh, "nomenclature": nom or "",
                "characteristic": s,
                "model": model_of(nom), "type": type_of(nom), "category": category_of(nom),
                "size": size, "color": color, "barcode": bc,
                "qty": qty, "free": free, "flags": flags,
            })
    tot = {"qty": sum(l["qty"] for l in leaves), "free": sum(l["free"] for l in leaves)}
    return {"kind": "stock", "as_of": as_of, "warehouses": warehouses, "leaves": leaves,
            "totals": tot, "grand": grand,
            "reconciled": (grand is None or (abs(tot["qty"] - grand["qty"]) < 0.01
                                             and abs(tot["free"] - grand["free"]) < 0.01))}


# ------------------------------------------------------------------ продажи

def parse_sales_rows(rows):
    """→ {period, months[], leaves[{nomenclature, characteristic, model, size, color, months{YYYY-MM:{qty,amount}}, qty, amount}]}"""
    period = _period_of(rows)
    year = None
    m = re.search(r"(20\d{2})", period)
    if m:
        year = int(m.group(1))
    # карта колонок месяц -> (col_amount, col_qty)
    colmap, hdr_row = {}, None
    for r, ind, v in rows[:14]:
        hits = {}
        for c, val in enumerate(v):
            s = str(val or "").strip().lower()
            for i, mn in enumerate(MONTHS_RU):
                if s.startswith(mn):
                    ym = re.search(r"(20\d{2})", s)
                    hits[c] = (int(ym.group(1)) if ym else year, i + 1)
        if hits:
            colmap, hdr_row = hits, r
            break
    leaves = []
    nom = None
    grand = None
    for r, ind, v in rows:
        if hdr_row is not None and r <= hdr_row + 1:
            continue
        name = v[1] if len(v) > 1 else None
        s = str(name).strip() if name is not None else ""
        if s == "Итог":
            grand = {"qty": num(v[-1]), "amount": num(v[-2])}
            continue
        if not s and ind < 1:
            continue
        if ind == 0:
            nom = s
            continue
        if ind >= 1:
            if not s and not any(num(x) for x in v[2:]):
                continue
            size, color = char_of(name)
            months = {}
            for c, (yy, mm) in colmap.items():
                if not yy:
                    continue
                a = num(v[c]) if c < len(v) else 0.0
                q = num(v[c + 1]) if c + 1 < len(v) else 0.0
                if a or q:
                    months[f"{yy}-{mm:02d}"] = {"amount": a, "qty": q}
            leaves.append({
                "row": r + 1, "nomenclature": nom or "", "characteristic": s,
                "model": model_of(nom), "type": type_of(nom), "category": category_of(nom),
                "size": size, "color": color,
                "months": months,
                "qty": sum(x["qty"] for x in months.values()),
                "amount": sum(x["amount"] for x in months.values()),
            })
    return {"kind": "sales", "period": period, "leaves": leaves, "grand": grand,
            "totals": {"qty": sum(l["qty"] for l in leaves),
                       "amount": sum(l["amount"] for l in leaves)},
            "months": sorted({k for l in leaves for k in l["months"]})}


# ------------------------------------------------------------------ CSV-контракты

def parse_stock_csv(path: Path):
    leaves, whs = [], {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for i, row in enumerate(csv.DictReader(f, delimiter=";"), start=2):
            whn = (row.get("warehouse") or "").strip()
            qty, free = num(row.get("qty")), num(row.get("free_qty") or row.get("qty"))
            bc = barcode_of(row.get("ean"))
            leaves.append({"row": i, "warehouse": whn, "nomenclature": row.get("model") or "",
                           "characteristic": f'{row.get("size","")}, {row.get("color","")}'.strip(", "),
                           "model": (row.get("model") or "").strip(), "type": "", "category": category_of(row.get("model")),
                           "size": (row.get("size") or "").strip(), "color": (row.get("color") or "").strip(),
                           "barcode": bc, "qty": qty, "free": free,
                           "flags": ([] if bc else ["no_barcode"])})
            whs.setdefault(whn, {"row": 0, "name": whn, "qty": 0.0, "free": 0.0})
            whs[whn]["qty"] += qty
            whs[whn]["free"] += free
    return {"kind": "stock", "as_of": "", "warehouses": list(whs.values()), "leaves": leaves,
            "totals": {"qty": sum(l["qty"] for l in leaves), "free": sum(l["free"] for l in leaves)},
            "grand": None, "reconciled": True}


def parse_sales_csv(path: Path):
    agg = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for i, row in enumerate(csv.DictReader(f, delimiter=";"), start=2):
            d = (row.get("date") or "")[:7]
            key = ((row.get("model") or "").strip(), (row.get("color") or "").strip(),
                   (row.get("size") or "").strip(), row.get("ean") or "")
            a = agg.setdefault(key, {"row": i, "nomenclature": key[0], "characteristic": f"{key[2]}, {key[1]}".strip(", "),
                                     "model": key[0], "type": "", "category": category_of(key[0]), "size": key[2], "color": key[1],
                                     "barcode": barcode_of(key[3]), "months": {}, "qty": 0.0, "amount": 0.0})
            q, am = num(row.get("qty")), num(row.get("revenue"))
            m = a["months"].setdefault(d, {"qty": 0.0, "amount": 0.0})
            m["qty"] += q
            m["amount"] += am
            a["qty"] += q
            a["amount"] += am
    leaves = list(agg.values())
    return {"kind": "sales", "period": "", "leaves": leaves, "grand": None,
            "totals": {"qty": sum(l["qty"] for l in leaves), "amount": sum(l["amount"] for l in leaves)},
            "months": sorted({k for l in leaves for k in l["months"]})}


# ------------------------------------------------------------------ плоские таблицы
# Если файл не pivot-отчёт 1С, а обычная таблица «шапка + строки» — читаем по названиям колонок.

FLAT_COLS = {
    "warehouse": ("склад", "место хранения"),
    "nom":       ("номенклатура", "наименование", "название", "товар", "модель", "артикул"),
    "char":      ("характеристика",),
    "size":      ("размер",),
    "color":     ("цвет",),
    "barcode":   ("штрихкод", "штрих-код", "баркод", "ean", "barcode", "шк"),
    "free":      ("свободн",),
    "qty":       ("остаток", "количество", "кол-во", "шт", "продано", "qty"),
    "amount":    ("сумма", "выручка", "оборот", "реализац", "amount"),
    "date":      ("дата", "месяц", "период", "date"),
}


def flat_header(rows, limit: int = 25):
    """Ищет строку-шапку плоской таблицы → (row_idx, {role: col}). None, если не похоже."""
    for r, _ind, v in rows[:limit]:
        cols = {}
        for c, val in enumerate(v):
            t = norm(val).lower()
            if not t or len(t) > 60:
                continue
            for role, keys in FLAT_COLS.items():
                if role in cols:
                    continue
                if any(t.startswith(k) or (" " + k) in t for k in keys):
                    cols[role] = c
                    break
        # шапка обязана содержать «что за товар» + хотя бы один показатель
        if "nom" in cols and len(cols) >= 3 and (
                "qty" in cols or "free" in cols or "amount" in cols):
            return r, cols
    return None, None


def parse_flat_rows(rows, hdr, cols, kind=None):
    """Плоская таблица остатков или продаж. Значения не «подгоняются»."""
    def g(v, role, default=None):
        c = cols.get(role)
        return v[c] if c is not None and c < len(v) else default

    kind = kind or ("stock" if ("warehouse" in cols or "free" in cols) else "sales")
    if kind == "stock":
        leaves, whs = [], {}
        for r, _ind, v in rows:
            if r <= hdr:
                continue
            nom = str(g(v, "nom") or "").strip()
            if not nom or norm(nom) in ("ИТОГ", "ИТОГО", "ОБЩИЙ ИТОГ"):
                continue
            whn = str(g(v, "warehouse") or "").strip()
            size, color = str(g(v, "size") or "").strip(), str(g(v, "color") or "").strip()
            ch = str(g(v, "char") or "").strip()
            if ch and not (size or color):
                size, color = char_of(ch)
            qty = num(g(v, "qty"))
            free = num(g(v, "free")) if "free" in cols else qty
            bc = barcode_of(g(v, "barcode"))
            flags = []
            if qty < 0:
                flags.append("qty_negative")
            if free < 0:
                flags.append("free_negative")
            if free > qty:
                flags.append("free_gt_qty")
            if not bc:
                flags.append("no_barcode")
            elif not ean_ok(bc):
                flags.append("barcode_checksum")
            leaves.append({"row": r + 1, "warehouse": whn, "nomenclature": nom,
                           "characteristic": ch or ", ".join(x for x in (size, color) if x),
                           "model": model_of(nom), "type": type_of(nom), "category": category_of(nom),
                           "size": size, "color": color, "barcode": bc,
                           "qty": qty, "free": free, "flags": flags})
            w = whs.setdefault(whn, {"row": 0, "name": whn, "qty": 0.0, "free": 0.0})
            w["qty"] += qty
            w["free"] += free
        return {"kind": "stock", "as_of": _period_of(rows), "warehouses": list(whs.values()),
                "leaves": leaves, "layout": "flat",
                "totals": {"qty": sum(l["qty"] for l in leaves), "free": sum(l["free"] for l in leaves)},
                "grand": None, "reconciled": True}

    agg = {}
    for r, _ind, v in rows:
        if r <= hdr:
            continue
        nom = str(g(v, "nom") or "").strip()
        if not nom or norm(nom) in ("ИТОГ", "ИТОГО", "ОБЩИЙ ИТОГ"):
            continue
        size, color = str(g(v, "size") or "").strip(), str(g(v, "color") or "").strip()
        ch = str(g(v, "char") or "").strip()
        if ch and not (size or color):
            size, color = char_of(ch)
        bc = barcode_of(g(v, "barcode"))
        raw_date = g(v, "date")
        month = ""
        if isinstance(raw_date, dt.datetime):
            month = raw_date.strftime("%Y-%m")
        elif raw_date:
            t = str(raw_date).strip()
            m = re.search(r"(20\d{2})[-./](\d{1,2})", t)
            if m:
                month = f"{m.group(1)}-{int(m.group(2)):02d}"
            else:
                m = re.search(r"(\d{1,2})[-./](\d{1,2})[-./](20\d{2})", t)
                if m:
                    month = f"{m.group(3)}-{int(m.group(2)):02d}"
                else:
                    low = t.lower()
                    for i, mn in enumerate(MONTHS_RU):
                        if low.startswith(mn):
                            y = re.search(r"(20\d{2})", low)
                            month = f"{y.group(1) if y else _year_of(rows)}-{i + 1:02d}"
                            break
        q, a = num(g(v, "qty")), num(g(v, "amount"))
        if not q and not a:
            continue
        key = (norm(model_of(nom)), norm(color), norm(size), bc)
        it = agg.setdefault(key, {"row": r + 1, "nomenclature": nom,
                                  "characteristic": ch or ", ".join(x for x in (size, color) if x),
                                  "model": model_of(nom), "type": type_of(nom),
                                  "category": category_of(nom), "size": size, "color": color,
                                  "barcode": bc, "months": {}, "qty": 0.0, "amount": 0.0})
        if month:
            mm = it["months"].setdefault(month, {"qty": 0.0, "amount": 0.0})
            mm["qty"] += q
            mm["amount"] += a
        it["qty"] += q
        it["amount"] += a
    leaves = list(agg.values())
    return {"kind": "sales", "period": _period_of(rows), "leaves": leaves, "layout": "flat",
            "grand": None, "months": sorted({k for l in leaves for k in l["months"]}),
            "totals": {"qty": sum(l["qty"] for l in leaves), "amount": sum(l["amount"] for l in leaves)}}


def _year_of(rows):
    m = re.search(r"(20\d{2})", _period_of(rows) or "")
    return m.group(1) if m else str(dt.date.today().year)


def sample_rows(rows, n=6):
    """Первые непустые строки — чтобы человек увидел, что за файл пришёл."""
    out = []
    for r, ind, v in rows:
        cells = [str(x) for x in v[:8] if x not in (None, "")]
        if cells:
            out.append(f"стр.{r + 1}: " + " | ".join(cells)[:160])
        if len(out) >= n:
            break
    return out


# ------------------------------------------------------------------ точка входа

def _is_counterparty_report(path) -> bool:
    """Дешёвая проверка шапки: читает только начало листа, не весь файл."""
    try:
        z = zipfile.ZipFile(str(path))
        names = {n.lower(): n for n in z.namelist()}
        ss = names.get("xl/sharedstrings.xml")
        if not ss:
            z.close()
            return False
        head = z.read(ss)[:200000].decode("utf-8", "replace").lower()
        z.close()
        return "контрагент" in head and "группировки строк" in head
    except Exception:
        return False


def parse_file(path):
    """Определяет тип отчёта и разбирает его. Ничего не меняет на диске.

    Порядок: pivot-отчёт 1С → плоская таблица → понятная ошибка с примером строк.
    """
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".csv":
        with p.open(encoding="utf-8-sig") as fh:
            head = fh.readline().lower()
        if "warehouse" in head and "qty" in head:
            d = parse_stock_csv(p)
        elif "channel" in head or "revenue" in head:
            d = parse_sales_csv(p)
        else:
            raise ValueError(f"Неизвестный CSV-контракт: {p.name}. Ожидаю заголовок "
                             f"warehouse;model;size;color;ean;qty;free_qty либо "
                             f"date;model;color;size;ean;qty;revenue. Первая строка: {head.strip()[:120]}")
    elif ext in (".xls", ".xlsx"):
        # Отчёт «Продажи по контрагентам» — отдельный контур (sales_1c.py):
        # его лист бывает 40 МБ XML, DOM-ридер здесь убивает процесс по памяти.
        # Производство такой файл не использует, поэтому мягко отказываем.
        if ext == ".xlsx" and _is_counterparty_report(p):
            raise ValueError(
                "Это отчёт «Продажи по контрагентам» — он разбирается разделом "
                "«Проекты 1С» (потоковый парсер). Для производства положите отчёт "
                "«Продажи» с группировкой Номенклатура → Характеристика.")
        try:
            rows = _rows_xls(p) if ext == ".xls" else _rows_xlsx(p)
        except Exception as e:
            raise ValueError(f"Файл не прочитан ({ext}): {str(e)[:160]}. "
                             f"Если это выгрузка 1С — сохраните её как «Лист Microsoft Excel» "
                             f"(.xls или .xlsx), не HTML и не .mht.") from None
        kind = detect_kind(rows)
        d = None
        if kind == "stock":
            cand = parse_stock_rows(rows)
            d = cand if cand["leaves"] else None
        elif kind == "sales":
            cand = parse_sales_rows(rows)
            d = cand if cand["leaves"] else None
        if d is None:
            hdr, cols = flat_header(rows)
            if hdr is not None:
                d = parse_flat_rows(rows, hdr, cols)
        if d is None or not d.get("leaves"):
            raise ValueError("Формат не распознан: не вижу ни pivot-отчёта 1С "
                             "(Склад → Номенклатура → Характеристика), ни таблицы с шапкой "
                             "«Номенклатура / Склад / Остаток / Свободный остаток» или "
                             "«Номенклатура / Дата / Количество / Сумма». Первые строки: "
                             + " // ".join(sample_rows(rows)))
        d["layout"] = d.get("layout", "pivot")
    else:
        raise ValueError(f"Формат не поддерживается: {p.suffix}. Нужен .xls, .xlsx или .csv")
    d["file"] = p.name
    d["path"] = str(p)
    d["mtime"] = dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")
    d["size"] = p.stat().st_size
    return d
