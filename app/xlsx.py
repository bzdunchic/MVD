# -*- coding: utf-8 -*-
"""MVD · минимальный генератор XLSX (без зависимостей).

В поставке нет openpyxl и ставить его нельзя (Windows-машина пользователя, офлайн).
Формат OOXML собирается вручную: [Content_Types].xml + workbook + один лист + styles.
Экран Excel/WB-загрузчика такое читает; при сомнениях файл можно открыть как zip.

Требование пользователя: лист выгрузки для склада = Артикул / Баркод / количество отвезти /
останется на ФБС / рекомендованный склад. Служебные колонки добавляем правее — их можно удалить.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

_ZIP = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return float(v)
    if isinstance(v, float):
        return v
    try:
        t = str(v).replace("\u00a0", "").replace(" ", "").replace(",", ".")
        if re.fullmatch(r"-?\d+(\.\d+)?", t):
            return float(t)
    except Exception:
        pass
    return None
STY = {"t_title": 0, "t_head": 1, "t_num": 2, "t_txt": 3}


def _cell(ref, val, kind, sty):
    """Одна ячейка: текст inlineStr (чтобы кириллица и ведущие нули не «съедались»), число — v."""
    head = '<c r="%s"' % ref
    if kind == "s":
        head += ' t="inlineStr"'
    if sty in STY:
        head += ' s="%d"' % STY[sty]
    head += ">"
    if kind == "s":
        return head + "<is><t xml:space=\"preserve\">" + escape(val) + "</t></is></c>"
    return head + "<v>" + escape(val) + "</v></c>"


def build(sheet: str, headers, rows, wide=None, freeze="A2", title=None, col_width=None,
          text_cols=()) -> bytes:
    """sheet — имя листа; headers — строка заголовков; rows — списки значений.

    wide: {индекс: ширина}; text_cols — индексы колонок, которые всегда текст (штрихкоды,
    артикулы: Excel иначе превращает «3015146915» в «3,02E+09»). Текст с ведущим =/-/< превращаем
    в явную строку, чтобы Excel не пытался посчитать формулу из артикула.
    """
    sheet = _CTRL.sub("", str(sheet or "Лист1"))[:31] or "Лист1"
    wide = wide or {}
    col_width = col_width or 16
    widths = []
    body = []
    text_cols = set(text_cols or ())
    if title:
        body.append(("1", [("A1", str(title), "s", "t_title")]))
    start = 2 if title else 1
    body.append((str(start), [(_col(i) + str(start), str(h), "s", "t_head") for i, h in enumerate(headers)]))
    for n, row in enumerate(rows, start + 1):
        cs = []
        for i, v in enumerate(row):
            ref = _col(i) + str(n)
            num = None if i in text_cols else _num(v)
            if num is not None:
                txt = str(int(num)) if float(num).is_integer() else repr(float(num))
                cs.append((ref, txt, "n", "t_num"))
            else:
                txt = _CTRL.sub("", "" if v is None else str(v))
                if txt[:1] in ("=", "+"):
                    txt = "'" + txt
                cs.append((ref, txt, "s", "t_txt"))
        body.append((str(n), cs))
    for i, h in enumerate(headers):
        longest = max([len(str(h))] + [len(str(r[i])) for r in rows if i < len(r) and r[i] is not None] or [0])
        widths.append(wide.get(i, min(max(10, longest + 2), 46)))
    cols_xml = "".join(f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>'
                       for i, w in enumerate(widths))
    rows_xml = ""
    for rn, cs in body:
        rows_xml += '<row r="' + rn + '">' + "".join(_cell(*c) for c in cs) + "</row>"
    dim = f"A1:{_col(max(1, len(headers)) - 1)}{max(1, len(rows) + start)}"
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="{dim}"/>'
        f'<sheetViews><sheetView workbookViewId="0"><pane ySplit="{start-1}" topLeftCell="{freeze}" '
        'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'<cols>{cols_xml}</cols><sheetData>{rows_xml}</sheetData></worksheet>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
          f'<sheets><sheet name="{escape(sheet)}" sheetId="1" r:id="rId1"/></sheets></workbook>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/styles" Target="styles.xml"/></Relationships>')
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="' + _ZIP + '"/>'
          '<Override PartName="/xl/styles.xml" ContentType="' + _ZIP + 'sheetstyle"/>'
          '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="' + _ZIP + 'worksheet"/>'
          '</Types>')
    ct = ct.replace(_ZIP + 'sheetstyle"', 'application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"')
    ct = ct.replace(_ZIP + 'worksheet"', 'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"')
    pkg_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="3">'
              '<font><sz val="11"/><name val="Calibri"/></font>'
              '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
              '<font><b/><sz val="13"/><name val="Calibri"/></font></fonts>'
              '<fills count="3"><fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill>'
              '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/>'
              '<bgColor indexed="64"/></patternFill></fill></fills>'
              '<borders count="1"><border/></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="4">'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'                    # 0 t_title
              '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1">'
              '<alignment vertical="center"/></xf>'                                              # 1 t_head
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"><alignment horizontal="right"/></xf>'  # 2 t_num
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"><alignment wrapText="1"/></xf>'        # 3 t_txt
              '</cellXfs></styleSheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", pkg_rels)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/styles.xml", styles)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        z.writestr("docProps/core.xml",
                   f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
                   f'core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:creator>MVD</dc:creator><cp:lastModifiedBy>MVD</cp:lastModifiedBy>'
                   f'<dcterms:created xmlns:dcterms="http://purl.org/dc/terms/">'
                   f'{datetime.now():%Y-%m-%dT%H:%M:%SZ}</dcterms:created></cp:coreProperties>')
    return buf.getvalue()


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M")
