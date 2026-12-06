"""Pure data model for the 讲义表格校对 app.

The worksheet is stored as layered header bands:

* ``col_bands`` -- one band per header *level*, ordered outermost (top) first.
  Every header owns a leaf-column range ``[start, start+span)``.
* ``row_bands`` -- one band per header level, ordered outermost (left) first.
  Every header owns a leaf-row range.
* ``cells`` -- data cells with a top-left leaf coordinate and row/col span.

Keeping ``start`` explicitly (instead of only an ordinal) means deleting a
header leaves a hole instead of shifting every other header and data cell, so
unaffected cells keep the same reading after a deletion.

Reading order of one data cell (the text heard by a screen reader):

1. headers above every column the cell spans, one header level at a time from
   the outermost level inwards (inside a level: left to right),
2. headers left of every row the cell spans, one level at a time from the
   outermost level inwards (top to bottom),
3. the cell value.

A header is never read twice for one cell.  Two different headers with the
same name *are* both read, because they have different ids.

A manual selection stores *header ids*, not positions or names, so renaming
or moving a header keeps the teacher's choice.  If a selected header is
deleted, the cell keeps a dangling id: the cell is marked broken and
publishing is paused until the teacher clears or replaces that selection.
"""

from __future__ import annotations

import copy
import re
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

STATE_VERSION = 1
DECIMAL_TEXT = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
AXES = ("rows", "cols")
AXIS_NAME = {"rows": "行表头", "cols": "列表头"}
BAND_KEY = {"rows": "row_bands", "cols": "col_bands"}
START_KEY = {"rows": "leaf_row", "cols": "leaf_col"}


class ModelError(ValueError):
    """An rejected edit."""

    def __init__(self, message: str, errors: list[str] | None = None):
        self.errors = errors or [message]
        super().__init__(message)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def as_int(value: Any, default: int | None = None) -> int | None:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def new_state(title: str = "") -> dict:
    return {
        "version": STATE_VERSION,
        "title": as_text(title) or "未命名讲义",
        "row_bands": [],
        "col_bands": [],
        "cells": [],
        "deleted_headers": [],
        "deleted_cells": [],
        "published": None,
    }


def new_band(name: str = "") -> dict:
    return {
        "id": _new_id("band"),
        "name": as_text(name),
        "length": 0,
        "headers": [],
    }


# ---------------------------------------------------------------------------
# reading / geometry


def bands(state: dict, axis: str) -> list[dict]:
    return state.setdefault(BAND_KEY[axis], [])


def band_by_id(state: dict, axis: str, band_id: str) -> dict | None:
    return next((b for b in bands(state, axis) if b["id"] == band_id), None)


def band_used(band: dict) -> int:
    return max(
        (h["start"] + max(1, as_int(h.get("span"), 1) or 1)
         for h in band.get("headers", [])),
        default=0,
    )


def header_records(state: dict, axis: str) -> list[dict]:
    """All headers of an axis with their leaf ranges, outer -> inner."""
    out: list[dict] = []
    for band_index, band in enumerate(bands(state, axis)):
        ordered = sorted(band.get("headers", []), key=lambda h: (h["start"], h["id"]))
        for header in ordered:
            span = max(1, as_int(header.get("span"), 1) or 1)
            start = as_int(header.get("start"), 0) or 0
            out.append({
                "axis": axis,
                "band": band,
                "band_index": band_index,
                "header": header,
                "header_id": header["id"],
                "label": header["label"],
                "start": start,
                "end": start + span,
                "span": span,
            })
    return out


def find_header(state: dict, header_id: str) -> dict | None:
    for axis in AXES:
        for record in header_records(state, axis):
            if record["header_id"] == header_id:
                return record
    return None


def _cell_rect(cell: dict) -> dict:
    return {
        "row": as_int(cell.get("row"), 0) or 0,
        "col": as_int(cell.get("col"), 0) or 0,
        "rowspan": max(1, as_int(cell.get("rowspan"), 1) or 1),
        "colspan": max(1, as_int(cell.get("colspan"), 1) or 1),
    }


def cell_rect(cell: dict) -> dict:
    return _cell_rect(cell)


def leaf_count(state: dict, axis: str) -> int:
    longest = max((max(b.get("length", 0), band_used(b)) for b in bands(state, axis)),
                  default=0)
    if axis == "rows":
        tail = max((_cell_rect(c)["row"] + _cell_rect(c)["rowspan"]
                    for c in state.get("cells", [])), default=0)
    else:
        tail = max((_cell_rect(c)["col"] + _cell_rect(c)["colspan"]
                    for c in state.get("cells", [])), default=0)
    return max(longest, tail, 0)


def leaf_sizes(state: dict) -> tuple[int, int]:
    return leaf_count(state, "rows"), leaf_count(state, "cols")


def sorted_cells(state: dict) -> list[dict]:
    return sorted(state.get("cells", []),
                  key=lambda c: (cell_rect(c)["row"], cell_rect(c)["col"], c["id"]))


def rects_overlap(a: dict, b: dict) -> bool:
    ar, ac = _cell_rect(a)["row"], _cell_rect(a)["col"]
    ars, acs = _cell_rect(a)["rowspan"], _cell_rect(a)["colspan"]
    br, bc = _cell_rect(b)["row"], _cell_rect(b)["col"]
    brs, bcs = _cell_rect(b)["rowspan"], _cell_rect(b)["colspan"]
    return ar < br + brs and br < ar + ars and ac < bc + bcs and bc < ac + acs


def _overlaps(record: dict, cell: dict, axis: str) -> bool:
    rect = _cell_rect(cell)
    start = rect["row"] if axis == "rows" else rect["col"]
    span = rect["rowspan"] if axis == "rows" else rect["colspan"]
    return record["start"] < start + span and start < record["end"]


def default_header_records(state: dict, cell: dict) -> list[dict]:
    out: list[dict] = []
    for axis in ("cols", "rows"):  # columns first, then rows
        for record in header_records(state, axis):
            if _overlaps(record, cell, axis):
                out.append(record)
    return out


def _manual_records(state: dict, cell: dict) -> tuple[list[dict], list[str]]:
    ids = [str(x) for x in (cell.get("manual") or [])]
    chosen: list[dict] = []
    missing: list[str] = []
    seen: set[str] = set()
    for header_id in ids:
        record = find_header(state, header_id)
        if record is None:
            missing.append(header_id)
        elif header_id not in seen:
            seen.add(header_id)
            chosen.append(record)
    chosen.sort(key=lambda r: (0 if r["axis"] == "cols" else 1,
                               r["band_index"], r["start"], r["header_id"]))
    return chosen, missing


def _compose(labels: list[str], value: str) -> str:
    parts = [label for label in labels if label]
    if value:
        parts.append(value)
    return "，".join(parts)


# ---------------------------------------------------------------------------
# totals
#
# A data cell can be a total: it stores a list of referenced cell ids (either
# plain detail cells or other totals).  The total's value is the sum of the
# decimal detail values reached through its references.  A detail reached
# through several paths is counted once (references are deduplicated by cell
# id, not by path).  Missing references, non-decimal details and reference
# cycles make a total (and every total that depends on it) uncomputable; other
# totals keep computing normally.

def is_total(cell: dict) -> bool:
    return bool(cell.get("total"))


def parse_decimal(value: Any) -> Decimal | None:
    """Parse a strictly decimal cell value; integers and ``-/.5`` are fine."""
    text = as_text(value)
    if not text or not DECIMAL_TEXT.match(text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def format_decimal(value: Decimal | None) -> str:
    if value is None:
        return ""
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def deleted_cell_label(state: dict, cell_id: str) -> str:
    for item in state.get("deleted_cells", []):
        if item.get("id") == cell_id:
            return item.get("text") or cell_id
    return cell_id


def _total_cycles(cells: dict[str, dict], totals: set[str]) -> set[str]:
    """Ids of totals that take part in a reference cycle."""
    colour: dict[str, int] = {}
    cycle: set[str] = set()

    def visit(node: str, stack: list[str]) -> None:
        colour[node] = 1
        stack.append(node)
        for ref in dict.fromkeys(cells[node].get("refs") or []):
            if ref not in totals:
                continue
            if colour.get(ref) == 1:
                cycle.update(stack[stack.index(ref):])
            elif ref not in colour:
                visit(ref, stack)
        stack.pop()
        colour[node] = 2

    for cell_id in totals:
        if cell_id not in colour:
            visit(cell_id, [])
    return cycle


def total_results(state: dict) -> dict[str, dict]:
    """Computed value, unique details and errors for every total cell."""
    cells = {c["id"]: c for c in state.get("cells", [])}
    totals = {cell_id for cell_id, cell in cells.items() if is_total(cell)}
    cycles = _total_cycles(cells, totals)
    memo: dict[str, dict] = {}
    visiting: set[str] = set()

    def evaluate(cell_id: str) -> dict:
        if cell_id in memo:
            return memo[cell_id]
        if cell_id in visiting:
            return {
                "value": "",
                "details": [],
                "refs": [str(r) for r in cells[cell_id].get("refs") or []],
                "errors": [],
            }
        visiting.add(cell_id)
        cell = cells[cell_id]
        refs = [str(r) for r in dict.fromkeys(cell.get("refs") or [])]
        label = as_text(cell.get("text")) or cell_id
        if cell_id in cycles:
            result = {
                "value": "",
                "details": [],
                "refs": refs,
                "errors": [f"合计「{label}」引用成环"],
            }
            visiting.discard(cell_id)
            memo[cell_id] = result
            return result

        details: list[str] = []
        errors: list[str] = []
        if not refs:
            errors.append(f"合计「{label}」还没有引用任何格")
        for ref in refs:
            target = cells.get(ref)
            if target is None:
                errors.append(
                    f"合计「{label}」引用的格「{deleted_cell_label(state, ref)}」已被删除"
                )
                continue
            if is_total(target):
                child = evaluate(ref)
                if child["errors"]:
                    errors.append(
                        f"合计「{label}」引用的合计"
                        f"「{as_text(target.get('text')) or ref}」无法计算"
                    )
                else:
                    for detail in child["details"]:
                        if detail not in details:
                            details.append(detail)
                continue
            number = parse_decimal(target.get("text"))
            if number is None:
                errors.append(
                    f"合计「{label}」的明细格"
                    f"「{as_text(target.get('text')) or ref}」不是十进制数"
                )
            elif ref not in details:
                details.append(ref)

        if errors:
            result = {
                "value": "",
                "details": details,
                "refs": refs,
                "errors": list(dict.fromkeys(errors)),
            }
        else:
            total = sum(
                (parse_decimal(cells[detail].get("text")) or Decimal(0)
                 for detail in details),
                Decimal(0),
            )
            result = {
                "value": format_decimal(total),
                "details": details,
                "refs": refs,
                "errors": [],
            }
        memo[cell_id] = result
        visiting.discard(cell_id)
        return result

    return {cell_id: evaluate(cell_id) for cell_id in totals}


def set_total(state: dict, cell_id: str, refs: Iterable[str] | None = None,
              total: bool | None = None) -> dict:
    """Mark a cell as a total and replace its references (or turn it off)."""
    cell = find_cell(state, cell_id)
    if not cell:
        raise ModelError("数据格不存在")
    clean: list[str] = []
    for raw in refs or []:
        ref = str(raw)
        if ref in clean:
            continue
        if not find_cell(state, ref):
            raise ModelError("引用的数据格不存在")
        clean.append(ref)
    if total is None:
        total = bool(clean)
    if not total:
        clean = []
    cell["total"] = bool(total)
    cell["refs"] = clean
    return cell


def preview_cell(state: dict, cell: dict, totals: dict | None = None) -> dict:
    """Read text plus the header sequence and health of one cell."""
    if cell.get("manual"):
        records, missing = _manual_records(state, cell)
    else:
        records, missing = default_header_records(state, cell), []
    labels = [r["label"] for r in records]
    total = bool(is_total(cell))
    info = None
    if total:
        info = (totals or {}).get(cell["id"])
        if info is None:
            info = total_results(state).get(cell["id"]) \
                or {"value": "", "details": [], "refs": [], "errors": ["合计无法计算"]}
    value = info["value"] if total else as_text(cell.get("text"))
    if total and info["errors"]:
        spoken_value = "（合计无法计算）"
    else:
        spoken_value = value
    preview = {
        "cell_id": cell["id"],
        "text": as_text(cell.get("text")),
        "value": value,
        "read": _compose(labels, spoken_value),
        "labels": labels,
        "headers": [
            {
                "id": r["header_id"],
                "axis": r["axis"],
                "label": r["label"],
                "start": r["start"],
                "end": r["end"],
            }
            for r in records
        ],
        "manual": bool(cell.get("manual")),
        "missing": missing,
        "status": "broken" if missing else "ok",
        "total": total,
        "refs": info["refs"] if total else [],
        "details": info["details"] if total else [],
        "total_value": value,
        "total_errors": info["errors"] if total else [],
    }
    if missing or (total and info["errors"]):
        preview["status"] = "broken"
    return preview


def read_text(state: dict, cell: dict) -> str:
    return preview_cell(state, cell)["read"]


def all_previews(state: dict) -> list[dict]:
    totals = total_results(state)
    return [preview_cell(state, c, totals) for c in sorted_cells(state)]


def deleted_header_label(state: dict, header_id: str) -> str:
    for item in state.get("deleted_headers", []):
        if item.get("id") == header_id:
            return item.get("label") or header_id
    return header_id


def affected_cells(state: dict, header_id: str) -> list[str]:
    return [c["id"] for c in state.get("cells", [])
            if header_id in (c.get("manual") or [])]


# ---------------------------------------------------------------------------
# edits


def add_band(state: dict, axis: str, name: str = "") -> dict:
    band = new_band(name)
    bands(state, axis).append(band)
    return band


def _overlap_in_band(band: dict, start: int, span: int, ignore: str | None) -> str | None:
    for header in band.get("headers", []):
        if header["id"] == ignore:
            continue
        h_start = as_int(header.get("start"), 0) or 0
        h_span = max(1, as_int(header.get("span"), 1) or 1)
        if start < h_start + h_span and h_start < start + span:
            return header["id"]
    return None


def add_header(state: dict, axis: str, band_id: str, label: str,
               span: Any = 1, start: Any = None) -> dict:
    band = band_by_id(state, axis, band_id)
    if not band:
        raise ModelError("表头层级不存在")
    label = as_text(label)
    if not label:
        raise ModelError("表头名称不能为空")
    span = as_int(span, 1)
    if span is None or not 1 <= span <= 99:
        raise ModelError("表头跨度必须是 1–99 的整数")
    place = max(as_int(band.get("length"), 0) or 0, band_used(band)) \
        if start in (None, "") else as_int(start, None)
    if place is None or place < 0:
        raise ModelError("表头起始位置必须是 0 或正整数")
    if _overlap_in_band(band, place, span, None):
        raise ModelError("表头位置与同层级表头重叠")
    header = {"id": _new_id("h"), "label": label, "span": span, "start": place}
    band.setdefault("headers", []).append(header)
    band["length"] = max(as_int(band.get("length"), 0) or 0, place + span)
    return header


def update_header(state: dict, axis: str, header_id: str,
                  label: Any = None, span: Any = None, start: Any = None) -> dict:
    record = find_header(state, header_id)
    if not record or record["axis"] != axis:
        raise ModelError("表头不存在")
    header = record["header"]
    new_label = header["label"] if label is None else as_text(label)
    new_span = max(1, as_int(header.get("span"), 1) or 1) if span is None else as_int(span, None)
    new_start = as_int(header.get("start"), 0) or 0 if start is None else as_int(start, None)
    if not new_label:
        raise ModelError("表头名称不能为空")
    if new_span is None or not 1 <= new_span <= 99:
        raise ModelError("表头跨度必须是 1–99 的整数")
    if new_start is None or new_start < 0:
        raise ModelError("表头起始位置必须是 0 或正整数")
    band = record["band"]
    if _overlap_in_band(band, new_start, new_span, header_id):
        raise ModelError("表头位置与同层级表头重叠")
    header["label"] = new_label
    header["span"] = new_span
    header["start"] = new_start
    band["length"] = max(as_int(band.get("length"), 0) or 0, new_start + new_span)
    return header


def move_header(state: dict, axis: str, header_id: str, direction: int) -> bool:
    """Swap a header with the neighbouring header of the same band.

    The whole band is laid out again, keeping the leaf extent, so the moved
    header label now covers the neighbour's columns/rows.  Header ids are
    untouched, therefore any manual selection keeps following the header.
    """
    record = find_header(state, header_id)
    if not record or record["axis"] != axis:
        raise ModelError("表头不存在")
    direction = 1 if direction > 0 else -1
    band = record["band"]
    ordered = sorted(band.get("headers", []), key=lambda h: (h["start"], h["id"]))
    index = next(i for i, h in enumerate(ordered) if h["id"] == header_id)
    target = index + direction
    if target < 0 or target >= len(ordered):
        return False
    ordered[index], ordered[target] = ordered[target], ordered[index]
    pos = 0
    total = 0
    for header in ordered:
        span = max(1, as_int(header.get("span"), 1) or 1)
        header["start"] = pos
        pos += span
        total = pos
    band["length"] = max(as_int(band.get("length"), 0) or 0, total)
    return True


def delete_header(state: dict, axis: str, header_id: str) -> list[str]:
    """Delete a header; returns ids of cells whose manual choice it carried.

    The freed leaf range is left empty (band length is kept) instead of
    re-flowing the table, so other cells stay exactly where they were.
    """
    record = find_header(state, header_id)
    if not record or record["axis"] != axis:
        raise ModelError("表头不存在")
    band = record["band"]
    header = record["header"]
    band["headers"].remove(header)
    band["length"] = max(as_int(band.get("length"), 0) or 0, record["end"])
    state.setdefault("deleted_headers", []).append({
        "id": header["id"],
        "label": header["label"],
        "axis": axis,
    })
    return affected_cells(state, header_id)


def _check_cell_rect(state: dict, rect: dict, ignore_id: str | None = None) -> None:
    if rect["row"] < 0 or rect["col"] < 0:
        raise ModelError("数据格起始行列不能为负")
    if rect["row"] + rect["rowspan"] > 500 or rect["col"] + rect["colspan"] > 500:
        raise ModelError("表格尺寸超出限制（500 行/列）")
    for other in state.get("cells", []):
        if ignore_id and other["id"] == ignore_id:
            continue
        if rects_overlap(rect, other):
            raise ModelError(f"与数据格 {other['id']} 重叠")


def add_cell(state: dict, row: Any, col: Any, rowspan: Any, colspan: Any,
             text: str) -> dict:
    rect = {
        "row": as_int(row, 0) if as_int(row, 0) is not None else 0,
        "col": as_int(col, 0) if as_int(col, 0) is not None else 0,
        "rowspan": max(1, as_int(rowspan, 1) or 1),
        "colspan": max(1, as_int(colspan, 1) or 1),
    }
    _check_cell_rect(state, rect)
    cell = {"id": _new_id("cell"), **rect, "text": as_text(text), "manual": [],
            "total": False, "refs": []}
    state.setdefault("cells", []).append(cell)
    return cell


def find_cell(state: dict, cell_id: str) -> dict | None:
    return next((c for c in state.get("cells", []) if c["id"] == cell_id), None)


def update_cell(state: dict, cell_id: str, row: Any, col: Any, rowspan: Any,
                colspan: Any, text: str) -> dict:
    cell = find_cell(state, cell_id)
    if not cell:
        raise ModelError("数据格不存在")
    rect = {
        "row": as_int(row, cell.get("row")) if as_int(row, cell.get("row")) is not None else 0,
        "col": as_int(col, cell.get("col")) if as_int(col, cell.get("col")) is not None else 0,
        "rowspan": max(1, as_int(rowspan, 1) or 1),
        "colspan": max(1, as_int(colspan, 1) or 1),
    }
    _check_cell_rect(state, rect, ignore_id=cell_id)
    cell.update(rect)
    cell["text"] = as_text(text)
    return cell


def delete_cell(state: dict, cell_id: str) -> list[str]:
    """Delete a cell and remember it so totals can name a missing reference.

    Totals that referenced the deleted cell are left untouched (their refs
    still point at the id) so they turn uncomputable and are marked, instead
    of silently dropping a detail.  Returns the ids of those totals.
    """
    cell = find_cell(state, cell_id)
    state["cells"] = [c for c in state.get("cells", []) if c["id"] != cell_id]
    if cell is not None:
        state.setdefault("deleted_cells", []).append({
            "id": cell_id,
            "text": as_text(cell.get("text")),
        })
    return [c["id"] for c in state.get("cells", []) if cell_id in (c.get("refs") or [])]


def set_manual(state: dict, cell_id: str, header_ids: Iterable[str]) -> list[str]:
    """Replace a cell's default headers with an explicit ordered selection."""
    cell = find_cell(state, cell_id)
    if not cell:
        raise ModelError("数据格不存在")
    selected: list[str] = []
    known = {r["header_id"] for r in header_records(state, "cols")} \
        | {r["header_id"] for r in header_records(state, "rows")}
    deleted = {h["id"] for h in state.get("deleted_headers", [])}
    for raw in header_ids:
        header_id = str(raw)
        if header_id in selected:
            continue
        if header_id not in known and header_id not in deleted:
            raise ModelError("手选表头不存在")
        selected.append(header_id)
    cell["manual"] = selected
    return selected


def clear_manual(state: dict, cell_id: str) -> None:
    cell = find_cell(state, cell_id)
    if not cell:
        raise ModelError("数据格不存在")
    cell["manual"] = []


def set_title(state: dict, title: str) -> None:
    state["title"] = as_text(title) or "未命名讲义"


# ---------------------------------------------------------------------------
# example data


def sample_state() -> dict:
    """A worksheet whose totals span two grades."""
    state = new_state("期末成绩汇总（示例）")
    state["col_bands"] = [
        {"id": _new_id("band"), "name": "年级", "length": 4, "headers": [
            {"id": _new_id("h"), "label": "一年级", "start": 0, "span": 2},
            {"id": _new_id("h"), "label": "二年级", "start": 2, "span": 2},
        ]},
        {"id": _new_id("band"), "name": "班级", "length": 4, "headers": [
            {"id": _new_id("h"), "label": "一班", "start": 0, "span": 1},
            {"id": _new_id("h"), "label": "二班", "start": 1, "span": 1},
            {"id": _new_id("h"), "label": "三班", "start": 2, "span": 1},
            {"id": _new_id("h"), "label": "四班", "start": 3, "span": 1},
        ]},
    ]
    state["row_bands"] = [
        {"id": _new_id("band"), "name": "科目", "length": 4, "headers": [
            {"id": _new_id("h"), "label": "语文", "start": 0, "span": 2},
            {"id": _new_id("h"), "label": "数学", "start": 2, "span": 2},
        ]},
        {"id": _new_id("band"), "name": "项目", "length": 4, "headers": [
            {"id": _new_id("h"), "label": "平时", "start": 0, "span": 1},
            {"id": _new_id("h"), "label": "期末", "start": 1, "span": 1},
            {"id": _new_id("h"), "label": "平时", "start": 2, "span": 1},
            {"id": _new_id("h"), "label": "期末", "start": 3, "span": 1},
        ]},
    ]
    state["cells"] = [
        {"id": _new_id("cell"), "row": 0, "col": 0, "rowspan": 1, "colspan": 4,
         "text": "两年级语文平时合计", "manual": []},
        {"id": _new_id("cell"), "row": 1, "col": 0, "rowspan": 1, "colspan": 1,
         "text": "92", "manual": []},
        {"id": _new_id("cell"), "row": 1, "col": 1, "rowspan": 1, "colspan": 1,
         "text": "88", "manual": []},
        {"id": _new_id("cell"), "row": 1, "col": 2, "rowspan": 1, "colspan": 1,
         "text": "85", "manual": []},
        {"id": _new_id("cell"), "row": 1, "col": 3, "rowspan": 1, "colspan": 1,
         "text": "90", "manual": []},
        {"id": _new_id("cell"), "row": 2, "col": 0, "rowspan": 1, "colspan": 1,
         "text": "78", "manual": []},
        {"id": _new_id("cell"), "row": 2, "col": 1, "rowspan": 1, "colspan": 1,
         "text": "81", "manual": []},
        {"id": _new_id("cell"), "row": 2, "col": 2, "rowspan": 1, "colspan": 1,
         "text": "79", "manual": []},
        {"id": _new_id("cell"), "row": 2, "col": 3, "rowspan": 1, "colspan": 1,
         "text": "83", "manual": []},
        {"id": _new_id("cell"), "row": 3, "col": 0, "rowspan": 1, "colspan": 4,
         "text": "两年级数学期末合计", "manual": []},
    ]
    return state


__all__ = [name for name in globals() if not name.startswith("_")]
