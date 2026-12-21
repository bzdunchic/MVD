# -*- coding: utf-8 -*-
"""Чтение Excel БЕЗ сторонних библиотек (только стандартная библиотека Python).

Зачем: на боевой машине сервер и .bat могут работать под разными интерпретаторами,
и `pip install xlrd/openpyxl` попадает не туда → «No module named 'xlrd'».
Этот модуль убирает зависимость совсем.

Поддерживает:
  • .xlsx — ZIP + XML (sharedStrings, styles → отступ ячейки);
  • .xls  — OLE2 (compound file) + BIFF8: SST/LABELSST/NUMBER/RK/MULRK/FORMULA/XF.

Возвращает строки в едином виде: [(row_index0, indent_level, [values...]), ...].
Ничего не пишет на диск.
"""
from __future__ import annotations

import re
import struct
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"


# ==================================================================
#  XLSX
# ==================================================================

# ------------------------------------------------------------------ даты Excel
BUILTIN_DATE_FMTS = set(list(range(14, 23)) + list(range(27, 37)) + list(range(45, 48))
                        + list(range(50, 59)))


def is_date_format(code: int, custom: dict) -> bool:
    """Числовая ячейка с датой должна читаться как дата, а не как 45000.0."""
    if code in BUILTIN_DATE_FMTS:
        return True
    f = custom.get(code)
    if not f:
        return False
    f = re.sub(r'"[^"]*"', "", str(f))
    f = re.sub(r"\\.", "", f)
    f = re.sub(r"\[[^\]]*\]", "", f).lower()
    return bool(re.search(r"[yd]", f)) or "mmm" in f


def excel_date(serial, date1904: bool = False):
    """Excel serial → datetime (система 1900 с високосным багом либо 1904)."""
    import datetime as _dt
    try:
        x = float(serial)
    except Exception:
        return serial
    if x < 0 or x > 2958466:
        return serial
    if date1904:
        base = _dt.datetime(1904, 1, 1)
    else:
        base = _dt.datetime(1899, 12, 30) if x >= 61 else _dt.datetime(1899, 12, 31)
    return base + _dt.timedelta(days=x)




def _col_to_idx(ref: str) -> int:
    m = re.match(r"([A-Z]+)", ref or "")
    if not m:
        return 0
    n = 0
    for ch in m.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _xlsx_shared_strings(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    out = []
    for si in root.findall(f"{NS_MAIN}si"):
        parts = [t.text or "" for t in si.iter(f"{NS_MAIN}t")]
        out.append("".join(parts))
    return out


def _xlsx_indents(z):
    """Список отступов по индексу стиля (cellXfs)."""
    if "xl/styles.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/styles.xml"))
    xfs = root.find(f"{NS_MAIN}cellXfs")
    out = []
    if xfs is not None:
        for xf in xfs.findall(f"{NS_MAIN}xf"):
            al = xf.find(f"{NS_MAIN}alignment")
            out.append(int(al.get("indent", "0")) if al is not None else 0)
    return out


def _xlsx_date_styles(z):
    """Индексы cellXfs, у которых числовой формат — дата."""
    if "xl/styles.xml" not in z.namelist():
        return set()
    root = ET.fromstring(z.read("xl/styles.xml"))
    custom = {}
    nfs = root.find(f"{NS_MAIN}numFmts")
    if nfs is not None:
        for nf in nfs.findall(f"{NS_MAIN}numFmt"):
            try:
                custom[int(nf.get("numFmtId"))] = nf.get("formatCode") or ""
            except Exception:
                pass
    out = set()
    xfs = root.find(f"{NS_MAIN}cellXfs")
    if xfs is not None:
        for i, xf in enumerate(xfs.findall(f"{NS_MAIN}xf")):
            try:
                code = int(xf.get("numFmtId", "0"))
            except Exception:
                code = 0
            if is_date_format(code, custom):
                out.add(i)
    return out


def _xlsx_first_sheet(z):
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    sheets = wb.find(f"{NS_MAIN}sheets")
    if sheets is None or not len(sheets):
        return "xl/worksheets/sheet1.xml"
    sh = sheets[0]
    rid = sh.get(f"{NS_REL}id")
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    for r in rels:
        if r.get("Id") == rid:
            tgt = r.get("Target") or ""
            if tgt.startswith("/"):
                return tgt.lstrip("/")
            return "xl/" + tgt.lstrip("./")
    return "xl/worksheets/sheet1.xml"


def rows_xlsx(path):
    path = Path(path)
    with zipfile.ZipFile(path) as z:
        shared = _xlsx_shared_strings(z)
        indents = _xlsx_indents(z)
        date_styles = _xlsx_date_styles(z)
        wbpr = ET.fromstring(z.read("xl/workbook.xml")).find(f"{NS_MAIN}workbookPr")
        date1904 = bool(wbpr is not None and str(wbpr.get("date1904", "0")).lower() in ("1", "true"))
        sheet = _xlsx_first_sheet(z)
        root = ET.fromstring(z.read(sheet))
        data = root.find(f"{NS_MAIN}sheetData")
        out = []
        max_col = 0
        raw = []
        for r in (data if data is not None else []):
            ridx = int(r.get("r", len(raw) + 1)) - 1
            cells = {}
            indent = 0
            for c in r.findall(f"{NS_MAIN}c"):
                ci = _col_to_idx(c.get("r", ""))
                t = c.get("t")
                s = c.get("s")
                if s is not None and ci <= 1:
                    try:
                        indent = max(indent, indents[int(s)])
                    except Exception:
                        pass
                v = c.find(f"{NS_MAIN}v")
                if t == "s":
                    val = shared[int(v.text)] if v is not None and v.text is not None else None
                elif t == "inlineStr":
                    is_el = c.find(f"{NS_MAIN}is")
                    val = "".join(x.text or "" for x in is_el.iter(f"{NS_MAIN}t")) if is_el is not None else None
                elif t == "b":
                    val = bool(int(v.text)) if v is not None and v.text else None
                elif t == "e":
                    val = None
                else:
                    if v is None or v.text is None:
                        val = None
                    else:
                        try:
                            val = float(v.text)
                            if val == int(val):
                                val = float(int(val))
                        except ValueError:
                            val = v.text
                if isinstance(val, float) and s is not None:
                    try:
                        if int(s) in date_styles:
                            val = excel_date(val, date1904)
                    except Exception:
                        pass
                if val is not None and val != "":
                    cells[ci] = val
                    max_col = max(max_col, ci)
            raw.append((ridx, indent, cells))
        for ridx, indent, cells in raw:
            vals = [cells.get(i) for i in range(max_col + 1)]
            out.append((ridx, indent, vals))
        return out


# ==================================================================
#  XLS (OLE2 + BIFF8)
# ==================================================================

class _Ole:
    """Минимальный читатель compound file: достаёт поток по имени."""

    def __init__(self, data: bytes):
        if data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise ValueError("Не OLE2-файл (.xls)")
        self.data = data
        self.ssz = 1 << struct.unpack_from("<H", data, 30)[0]
        self.mssz = 1 << struct.unpack_from("<H", data, 32)[0]
        n_fat = struct.unpack_from("<I", data, 44)[0]
        self.dir_start = struct.unpack_from("<I", data, 48)[0]
        self.cutoff = struct.unpack_from("<I", data, 56)[0] or 4096
        self.minifat_start = struct.unpack_from("<I", data, 60)[0]
        difat = list(struct.unpack_from("<109I", data, 76))
        nxt = struct.unpack_from("<I", data, 68)[0]
        n_difat = struct.unpack_from("<I", data, 72)[0]
        seen = 0
        while nxt not in (0xFFFFFFFE, 0xFFFFFFFF) and seen < n_difat + 10:
            off = self._off(nxt)
            cnt = self.ssz // 4 - 1
            difat.extend(struct.unpack_from(f"<{cnt}I", data, off))
            nxt = struct.unpack_from("<I", data, off + cnt * 4)[0]
            seen += 1
        self.fat = []
        for sec in difat[:n_fat]:
            if sec in (0xFFFFFFFF, 0xFFFFFFFE):
                continue
            off = self._off(sec)
            self.fat.extend(struct.unpack_from(f"<{self.ssz // 4}I", data, off))
        self.minifat = []
        s = self.minifat_start
        guard = 0
        while s not in (0xFFFFFFFE, 0xFFFFFFFF) and guard < 100000:
            off = self._off(s)
            self.minifat.extend(struct.unpack_from(f"<{self.ssz // 4}I", data, off))
            s = self.fat[s] if s < len(self.fat) else 0xFFFFFFFE
            guard += 1
        self.dir = self._chain(self.dir_start)
        self.entries = self._entries()
        root = next((e for e in self.entries if e["type"] == 5), None)
        self.mini = self._chain(root["start"]) if root else b""

    def _off(self, sec):
        return (sec + 1) * self.ssz

    def _chain(self, start):
        out = []
        s = start
        guard = 0
        while s not in (0xFFFFFFFE, 0xFFFFFFFF) and guard < 5_000_000:
            if s >= len(self.fat):
                break
            off = self._off(s)
            out.append(self.data[off:off + self.ssz])
            s = self.fat[s]
            guard += 1
        return b"".join(out)

    def _mini_chain(self, start, size):
        out = []
        s = start
        left = size
        guard = 0
        while s not in (0xFFFFFFFE, 0xFFFFFFFF) and left > 0 and guard < 5_000_000:
            off = s * self.mssz
            take = min(self.mssz, left)
            out.append(self.mini[off:off + take])
            left -= take
            s = self.minifat[s] if s < len(self.minifat) else 0xFFFFFFFE
            guard += 1
        return b"".join(out)

    def _entries(self):
        out = []
        for i in range(0, len(self.dir), 128):
            e = self.dir[i:i + 128]
            if len(e) < 128:
                break
            nlen = struct.unpack_from("<H", e, 64)[0]
            name = e[:max(0, nlen - 2)].decode("utf-16-le", "replace") if nlen else ""
            typ = e[66]
            start = struct.unpack_from("<I", e, 116)[0]
            size = struct.unpack_from("<Q", e, 120)[0]
            out.append({"name": name, "type": typ, "start": start, "size": size})
        return out

    def stream(self, name):
        for e in self.entries:
            if e["name"].lower() == name.lower() and e["type"] == 2:
                if e["size"] < self.cutoff:
                    return self._mini_chain(e["start"], e["size"])
                return self._chain(e["start"])[:e["size"]]
        return None


def _rk_value(rk):
    fx100 = rk & 1
    fint = rk & 2
    if fint:
        val = rk >> 2
        if val & 0x20000000:
            val -= 0x40000000
        val = float(val)
    else:
        val = struct.unpack("<d", struct.pack("<Q", (rk & 0xFFFFFFFC) << 32))[0]
    return val / 100.0 if fx100 else val


class _SSTReader:
    """Чтение SST с учётом CONTINUE: на границе куска снова идёт байт флагов."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.i = 0
        self.p = 0

    def _left(self):
        return len(self.chunks[self.i]) - self.p if self.i < len(self.chunks) else 0

    def _next(self):
        self.i += 1
        self.p = 0
        return self.i < len(self.chunks)

    def read(self, n):
        out = b""
        while n > 0:
            if self._left() == 0:
                if not self._next():
                    break
            take = min(n, self._left())
            out += self.chunks[self.i][self.p:self.p + take]
            self.p += take
            n -= take
        return out

    def u16(self):
        b = self.read(2)
        return struct.unpack("<H", b)[0] if len(b) == 2 else 0

    def u32(self):
        b = self.read(4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else 0

    def u8(self):
        b = self.read(1)
        return b[0] if b else 0

    def string(self):
        cch = self.u16()
        flags = self.u8()
        rich = flags & 0x08
        ext = flags & 0x04
        nrun = self.u16() if rich else 0
        cbext = self.u32() if ext else 0
        high = flags & 0x01
        chars = []
        left = cch
        while left > 0:
            if self._left() == 0:
                if not self._next():
                    break
                high = self.u8() & 0x01     # новый флаг на границе CONTINUE
            width = 2 if high else 1
            take = min(left, self._left() // width)
            if take <= 0:
                if not self._next():
                    break
                high = self.u8() & 0x01
                continue
            raw = self.read(take * width)
            chars.append(raw.decode("utf-16-le" if high else "latin-1", "replace"))
            left -= take
        self.read(nrun * 4)
        self.read(cbext)
        return "".join(chars)


def rows_xls(path):
    data = Path(path).read_bytes()
    ole = _Ole(data)
    wb = ole.stream("Workbook") or ole.stream("Book")
    if not wb:
        raise ValueError("В .xls не найден поток Workbook")

    # проходим записи, склеивая CONTINUE для SST
    records = []
    pos = 0
    n = len(wb)
    while pos + 4 <= n:
        rt, ln = struct.unpack_from("<HH", wb, pos)
        pos += 4
        payload = wb[pos:pos + ln]
        pos += ln
        records.append((rt, payload))

    xfs = []
    xf_fmt = []
    formats = {}
    date1904 = False
    sst = []
    cells = {}
    max_col = 0
    max_row = 0
    i = 0
    pending_formula = None

    def put(row, col, xf, val, only_if_absent=False):
        nonlocal max_col, max_row
        if only_if_absent and (row, col) in cells:
            return
        ind = xfs[xf] if xf < len(xfs) else 0
        code = xf_fmt[xf] if xf < len(xf_fmt) else 0
        if isinstance(val, float) and is_date_format(code, formats):
            val = excel_date(val, date1904)
        cells[(row, col)] = (val, ind)
        max_col = max(max_col, col)
        max_row = max(max_row, row)

    while i < len(records):
        rt, pl = records[i]
        if rt == 0x0022 and len(pl) >= 2:     # DATEMODE
            date1904 = struct.unpack_from("<H", pl, 0)[0] == 1
        elif rt == 0x041E and len(pl) >= 5:   # FORMAT
            code = struct.unpack_from("<H", pl, 0)[0]
            cch = struct.unpack_from("<H", pl, 2)[0]
            fl = pl[4]
            formats[code] = pl[5:5 + cch * (2 if fl & 1 else 1)].decode(
                "utf-16-le" if fl & 1 else "latin-1", "replace")
        elif rt == 0x00E0:                    # XF
            # XF: <HHHBBBBIiH> → pkd_align2 на байте 8, младшие 4 бита = indent
            ind = (pl[8] & 0x0F) if len(pl) > 8 else 0
            xfs.append(ind)
            xf_fmt.append(struct.unpack_from("<H", pl, 0)[0] if len(pl) >= 2 else 0)
        elif rt == 0x00FC:                    # SST
            chunks = [pl]
            j = i + 1
            while j < len(records) and records[j][0] == 0x003C:
                chunks.append(records[j][1])
                j += 1
            rd = _SSTReader(chunks)
            rd.u32()
            unique = rd.u32()
            for _ in range(unique):
                sst.append(rd.string())
            i = j
            continue
        elif rt == 0x00FD and len(pl) >= 10:  # LABELSST
            row, col, xf, isst = struct.unpack_from("<HHHI", pl, 0)
            val = sst[isst] if isst < len(sst) else None
            put(row, col, xf, val)
        elif rt == 0x0203 and len(pl) >= 14:  # NUMBER
            row, col, xf = struct.unpack_from("<HHH", pl, 0)
            val = struct.unpack_from("<d", pl, 6)[0]
            put(row, col, xf, val)
        elif rt == 0x027E and len(pl) >= 10:  # RK
            row, col, xf, rk = struct.unpack_from("<HHHI", pl, 0)
            put(row, col, xf, _rk_value(rk))
        elif rt == 0x00BD and len(pl) >= 6:   # MULRK
            row, cfirst = struct.unpack_from("<HH", pl, 0)
            clast = struct.unpack_from("<H", pl, len(pl) - 2)[0]
            p = 4
            for col in range(cfirst, clast + 1):
                if p + 6 > len(pl) - 2:
                    break
                xf, rk = struct.unpack_from("<HI", pl, p)
                p += 6
                put(row, col, xf, _rk_value(rk))
        elif rt == 0x0204 and len(pl) >= 8:   # LABEL (BIFF8 unicode)
            row, col, xf = struct.unpack_from("<HHH", pl, 0)
            cch = struct.unpack_from("<H", pl, 6)[0]
            flags = pl[8] if len(pl) > 8 else 0
            raw = pl[9:9 + cch * (2 if flags & 1 else 1)]
            val = raw.decode("utf-16-le" if flags & 1 else "latin-1", "replace")
            put(row, col, xf, val)
        elif rt == 0x0006 and len(pl) >= 14:  # FORMULA
            row, col, xf = struct.unpack_from("<HHH", pl, 0)
            if pl[6] == 0xFF and pl[7] == 0xFF:
                kind = pl[8]
                if kind == 0:                 # строковый результат → запись STRING
                    pending_formula = (row, col, xf)
                    val = None
                elif kind == 1:
                    val = bool(pl[10])
                elif kind == 2:
                    val = None
                else:
                    val = struct.unpack_from("<d", pl, 6)[0]
            else:
                val = struct.unpack_from("<d", pl, 6)[0]
            if val is not None:
                put(row, col, xf, val)
        elif rt == 0x0201 and len(pl) >= 6:   # BLANK (пустая ячейка, но XF/отступ есть)
            row, col, xf = struct.unpack_from("<HHH", pl, 0)
            put(row, col, xf, None, only_if_absent=True)
        elif rt == 0x00BE and len(pl) >= 6:   # MULBLANK
            row, cfirst = struct.unpack_from("<HH", pl, 0)
            clast = struct.unpack_from("<H", pl, len(pl) - 2)[0]
            p = 4
            for col in range(cfirst, clast + 1):
                if p + 2 > len(pl) - 2:
                    break
                xf = struct.unpack_from("<H", pl, p)[0]
                p += 2
                put(row, col, xf, None, only_if_absent=True)
        elif rt == 0x0207 and pending_formula:  # STRING
            row, col, xf = pending_formula
            pending_formula = None
            cch = struct.unpack_from("<H", pl, 0)[0]
            flags = pl[2] if len(pl) > 2 else 0
            raw = pl[3:3 + cch * (2 if flags & 1 else 1)]
            val = raw.decode("utf-16-le" if flags & 1 else "latin-1", "replace")
            put(row, col, xf, val)
        i += 1

    rows = []
    for r in range(max_row + 1):
        vals = []
        indent = 0
        for c in range(max_col + 1):
            hit = cells.get((r, c))
            vals.append(hit[0] if hit else None)
            if hit and c <= 1:
                indent = max(indent, hit[1])
        rows.append((r, indent, vals))
    return rows


def read_rows(path):
    """Единая точка входа: .xlsx / .xls без сторонних библиотек."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".xlsx":
        return rows_xlsx(p)
    if ext == ".xls":
        return rows_xls(p)
    raise ValueError(f"Формат не поддерживается: {p.suffix}")
