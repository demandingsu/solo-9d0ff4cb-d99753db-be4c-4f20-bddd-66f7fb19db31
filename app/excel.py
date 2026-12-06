"""XLSX import (standard library only).

The user tells us how many leading rows are column-header levels
(``header_rows``) and how many leading columns are row-header levels
(``header_cols``).  Merged ranges inside the header block become headers with
the merged width/height as their span; merged ranges in the data block become
data cells with row/col spans.  Header text is the top-left cell of the merge.
"""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from .model import ModelError, new_state, _new_id

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAIN = "{%s}" % NS_MAIN
REL = "{%s}" % NS_REL

A1 = re.compile(r"^([A-Za-z]+)(\d+)$")


def column_name_to_index(text: str) -> int:
    index = 0
    for ch in text.upper():
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def column_label(index: int) -> str:
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def a1_to_rc(ref: str) -> tuple[int, int]:
    match = A1.match(ref.strip().replace("$", ""))
    if not match:
        raise ModelError(f"无法识别的单元格地址：{ref}")
    col_text, row_text = match.groups()
    return int(row_text) - 1, column_name_to_index(col_text)


def split_area(ref: str) -> tuple[int, int, int, int]:
    """A1:B2 -> (top, left, bottom_exclusive, right_exclusive)."""
    parts = ref.split(":")
    top, left = a1_to_rc(parts[0])
    bottom, right = a1_to_rc(parts[-1])
    return min(top, bottom), min(left, right), max(top, bottom) + 1, max(left, right) + 1


def _sheet_target(archive: zipfile.ZipFile) -> str:
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    sheets = workbook.find(f"{MAIN}sheets")
    if sheets is None or not list(sheets):
        raise ModelError("工作簿中没有工作表")
    first = list(sheets)[0]
    rel_id = first.get(f"{REL}id")
    if not rel_id:
        raise ModelError("找不到第一张工作表的引用")
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    for rel in rels:
        if rel.get("Id") == rel_id:
            target = rel.get("Target", "")
            if target.startswith("/"):
                target = target.lstrip("/")
            else:
                target = "xl/" + target.lstrip("./")
            if target.startswith("xl/xl/"):
                target = target[3:]
            return target
    raise ModelError("找不到第一张工作表")


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    return [
        "".join(t.text or "" for t in si.iter(f"{MAIN}t"))
        for si in root.findall(f"{MAIN}si")
    ]


def _open(path: str):
    archive = zipfile.ZipFile(path)
    if "xl/workbook.xml" not in archive.namelist():
        archive.close()
        raise ModelError("不是有效的 xlsx 文件")
    return archive


def read_xlsx(path: str) -> list[list[str]]:
    with _open(path) as archive:
        shared = _shared_strings(archive)
        sheet = ET.fromstring(archive.read(_sheet_target(archive)))
        rows: dict[int, dict[int, str]] = {}
        for cell in sheet.iter(f"{MAIN}c"):
            ref = cell.get("r")
            if not ref:
                continue
            row, col = a1_to_rc(ref)
            kind = cell.get("t")
            if kind == "inlineStr":
                value = "".join(t.text or "" for t in cell.iter(f"{MAIN}t"))
            else:
                node = cell.find(f"{MAIN}v")
                raw = node.text if node is not None else ""
                if kind == "s" and raw:
                    index = int(raw)
                    value = shared[index] if index < len(shared) else ""
                else:
                    value = raw or ""
            if value:
                rows.setdefault(row, {})[col] = value
    if not rows:
        return []
    max_row = max(rows)
    max_col = max((max(cols) for cols in rows.values()), default=-1)
    return [
        [rows.get(r, {}).get(c, "") for c in range(max_col + 1)]
        for r in range(max_row + 1)
    ]


def read_merges(path: str) -> list[str]:
    with _open(path) as archive:
        sheet = ET.fromstring(archive.read(_sheet_target(archive)))
        return [
            merge.get("ref")
            for group in sheet.iter(f"{MAIN}mergeCells")
            for merge in group
            if merge.get("ref")
        ]


# ---------------------------------------------------------------------------
# demo writer (used by the self-test and the bundled demo download)


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def write_xlsx(path: str, grid: list[list[str]], merges: list[str] | None = None) -> None:
    """Write a minimal but valid .xlsx (shared strings, merges)."""
    merges = merges or []
    strings: list[str] = []
    refs: list[str] = []
    for r, row in enumerate(grid):
        for c, value in enumerate(row):
            if not value:
                continue
            if value not in strings:
                strings.append(value)
            refs.append((r, c, value))
    rows_xml = []
    for r in range(len(grid)):
        cells_xml = []
        for rr, c, value in refs:
            if rr != r:
                continue
            cells_xml.append(f'<c r="{column_label(c)}{r + 1}" t="s">'
                             f"<v>{strings.index(value)}</v></c>")
        rows_xml.append(f'<row r="{r + 1}">' + "".join(cells_xml) + "</row>")
    merge_xml = ""
    if merges:
        merge_xml = (f'<mergeCells count="{len(merges)}">'
                     + "".join(f'<mergeCell ref="{m}"/>' for m in merges)
                     + "</mergeCells>")
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{NS_MAIN}"><sheetData>'
        + "".join(rows_xml) + "</sheetData>" + merge_xml + "</worksheet>"
    )
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="{NS_MAIN}" count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f"<si><t>{_escape(s)}</t></si>" for s in strings) + "</sst>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/sharedStrings" Target="sharedStrings.xml"/>'
        "</relationships>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
        'relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook_xml)
        archive.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        archive.writestr("xl/sharedStrings.xml", sst_xml)


# ---------------------------------------------------------------------------
# import


def build_state_from_sheet(grid: list[list[str]], merges: list[str], *,
                           title: str = "导入的讲义",
                           header_rows: int,
                           header_cols: int) -> dict:
    """Build a state from a string grid plus merged ranges.

    ``header_rows`` = number of leading rows that hold column-header levels;
    ``header_cols`` = number of leading columns that hold row-header levels.
    Data starts at (header_rows, header_cols).
    """
    if not grid:
        raise ModelError("工作表是空的")
    header_rows = int(header_rows)
    header_cols = int(header_cols)
    if header_rows < 0 or header_cols < 0:
        raise ModelError("表头行数/列数不能为负")
    if header_rows == 0 and header_cols == 0:
        raise ModelError("请指定表头行数或列数")
    width = max(len(row) for row in grid)
    height = len(grid)
    if header_rows >= height or header_cols >= width:
        raise ModelError("表头区域大于整张工作表")
    grid = [list(row) + [""] * (width - len(row)) for row in grid]
    areas = [split_area(m) for m in merges if m]

    def area_at(r: int, c: int) -> tuple[int, int, int, int]:
        for top, left, bottom, right in areas:
            if top <= r < bottom and left <= c < right:
                return top, left, bottom, right
        return r, c, r + 1, c + 1

    state = new_state(title)
    state["cells"] = []

    # column header levels: leading rows, headers start in the data columns
    for level in range(header_rows):
        band = {"id": _new_id("band"), "name": f"列层级 {level + 1}",
                "length": 0, "headers": []}
        c = header_cols
        while c < width:
            top, left, bottom, right = area_at(level, c)
            if top != level:
                c = left + 1
                continue
            label = grid[top][left] or f"列{column_label(c)}"
            span = right - left
            band["headers"].append({
                "id": _new_id("h"), "label": label,
                "start": left - header_cols, "span": span,
            })
            band["length"] = max(band["length"], left - header_cols + span)
            c = right
        state["col_bands"].append(band)

    # row header levels: leading columns, headers start in the data rows
    for level in range(header_cols):
        band = {"id": _new_id("band"), "name": f"行层级 {level + 1}",
                "length": 0, "headers": []}
        r = header_rows
        while r < height:
            top, left, bottom, right = area_at(r, level)
            if left != level:
                r = top + 1
                continue
            label = grid[top][left] or f"行{r + 1}"
            span = bottom - top
            band["headers"].append({
                "id": _new_id("h"), "label": label,
                "start": top - header_rows, "span": span,
            })
            band["length"] = max(band["length"], top - header_rows + span)
            r = bottom
        state["row_bands"].append(band)

    for r in range(header_rows, height):
        for c in range(header_cols, width):
            top, left, bottom, right = area_at(r, c)
            if top != r or left != c:
                continue
            text = grid[r][c].strip()
            if not text:
                continue
            state["cells"].append({
                "id": _new_id("cell"),
                "row": r - header_rows,
                "col": c - header_cols,
                "rowspan": bottom - top,
                "colspan": right - left,
                "text": text,
                "manual": [],
            })
    if not state["cells"]:
        raise ModelError("表头区域以外没有数据格")
    return state
