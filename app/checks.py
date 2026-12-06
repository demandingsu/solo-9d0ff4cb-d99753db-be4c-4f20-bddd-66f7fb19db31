"""Rules that gate publishing and describe broken cells."""

from __future__ import annotations

import copy

from .model import (
    STATE_VERSION,
    AXIS_NAME,
    as_int,
    as_text,
    bands,
    cell_rect,
    deleted_header_label,
    is_total,
    leaf_count,
    preview_cell,
    rects_overlap,
    sorted_cells,
    total_results,
)


class PublishError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("；".join(errors))


def broken_cells(state: dict) -> list[dict]:
    out = []
    totals = total_results(state)
    for cell in sorted_cells(state):
        preview = preview_cell(state, cell, totals)
        if preview["status"] != "ok":
            out.append({
                "id": cell["id"],
                "text": as_text(cell.get("text")),
                "missing": preview["missing"],
                "labels": [deleted_header_label(state, m) for m in preview["missing"]],
                "total": preview["total"],
                "total_errors": preview["total_errors"],
            })
    return out


def total_errors(state: dict) -> list[str]:
    """Every reason a total cell (or a total depending on one) is stuck."""
    totals = total_results(state)
    errors: list[str] = []
    for cell in sorted_cells(state):
        if is_total(cell):
            errors.extend(totals.get(cell["id"], {}).get("errors", []))
    return list(dict.fromkeys(errors))


def run_checks(state: dict) -> list[str]:
    """All reasons publishing is currently blocked (deduplicated)."""
    errors: list[str] = []
    if state.get("version") != STATE_VERSION:
        errors.append("数据版本不受支持")
    rects = [cell_rect(c) for c in sorted_cells(state)]
    rows = leaf_count(state, "rows")
    cols = leaf_count(state, "cols")
    if not rects:
        errors.append("还没有可发布的数据格")
    if rows <= 0 or cols <= 0:
        errors.append("表格没有有效的行列范围")
    for axis in ("rows", "cols"):
        for band in bands(state, axis):
            name = band.get("name") or AXIS_NAME[axis]
            for header in band.get("headers", []):
                if not as_text(header.get("label")):
                    errors.append(f"{AXIS_NAME[axis]}层级「{name}」存在空名称表头")
                span = as_int(header.get("span"), None)
                start = as_int(header.get("start"), None)
                if span is None or span < 1:
                    errors.append(f"{AXIS_NAME[axis]}「{header.get('label')}」跨度无效")
                if start is None or start < 0:
                    errors.append(f"{AXIS_NAME[axis]}「{header.get('label')}」起始位置无效")
            for i, first in enumerate(band.get("headers", [])):
                for second in band.get("headers", [])[i + 1:]:
                    a0 = as_int(first.get("start"), 0) or 0
                    a1 = a0 + max(1, as_int(first.get("span"), 1) or 1)
                    b0 = as_int(second.get("start"), 0) or 0
                    b1 = b0 + max(1, as_int(second.get("span"), 1) or 1)
                    if a0 < b1 and b0 < a1:
                        errors.append(
                            f"{AXIS_NAME[axis]}层级「{name}」中的表头"
                            f"「{first.get('label')}」与「{second.get('label')}」重叠"
                        )

    seen_cell_ids: set[str] = set()
    all_ids: set[str] = set()
    for cell in sorted_cells(state):
        if cell["id"] in seen_cell_ids:
            errors.append("数据格 id 重复")
        seen_cell_ids.add(cell["id"])
        all_ids.add(cell["id"])
    for axis in ("rows", "cols"):
        for band in bands(state, axis):
            for header in band.get("headers", []):
                if header["id"] in all_ids:
                    errors.append("表头 id 重复")
                all_ids.add(header["id"])

    totals = total_results(state)
    for cell, rect in zip(sorted_cells(state), rects):
        cid = cell["id"]
        text = as_text(cell.get("text")) or cid
        if rect["row"] < 0 or rect["col"] < 0:
            errors.append(f"数据格「{text}」起始位置为负")
        if rect["row"] + rect["rowspan"] > rows or rect["col"] + rect["colspan"] > cols:
            errors.append(f"数据格「{text}」超出表格范围")
        preview = preview_cell(state, cell, totals)
        if preview["missing"]:
            labels = "、".join(deleted_header_label(state, m) for m in preview["missing"])
            errors.append(f"数据格「{text}」手选的表头已删除：{labels}；请重新选择或恢复默认")
        if is_total(cell):
            errors.extend(preview["total_errors"])
        elif not as_text(cell.get("text")):
            errors.append(f"数据格 {cid} 的格值为空")

    for index, first in enumerate(sorted_cells(state)):
        for second in sorted_cells(state)[index + 1:]:
            if rects_overlap(first, second):
                errors.append(
                    f"数据格「{as_text(first.get('text')) or first['id']}」与"
                    f"「{as_text(second.get('text')) or second['id']}」重叠"
                )
    return list(dict.fromkeys(errors))


def build_snapshot(state: dict, timestamp: str) -> dict:
    totals = total_results(state)
    cells = []
    for cell in sorted_cells(state):
        preview = preview_cell(state, cell, totals)
        cells.append({
            "id": cell["id"],
            **cell_rect(cell),
            "text": as_text(cell.get("text")),
            "read": preview["read"],
            "manual": list(cell.get("manual") or []),
            "total": preview["total"],
            "refs": list(preview["refs"]),
            "value": preview["value"],
            "details": list(preview["details"]),
        })
    return {
        "version": STATE_VERSION,
        "title": as_text(state.get("title")) or "未命名讲义",
        "published_at": timestamp,
        "row_bands": copy.deepcopy(state.get("row_bands", [])),
        "col_bands": copy.deepcopy(state.get("col_bands", [])),
        "cells": cells,
        "leaf_rows": leaf_count(state, "rows"),
        "leaf_cols": leaf_count(state, "cols"),
    }


def publish(state: dict, timestamp: str) -> dict:
    """Validate completely, then replace the published snapshot."""
    errors = run_checks(state)
    if errors:
        raise PublishError(errors)
    snapshot = build_snapshot(state, timestamp)
    state["published"] = snapshot
    return snapshot
