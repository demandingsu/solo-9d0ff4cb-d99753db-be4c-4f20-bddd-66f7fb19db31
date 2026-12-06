"""Turn a document (live draft or published snapshot) into an HTML grid.

Headers carry an explicit leaf ``start`` so a deleted header can leave a hole.
Rendering therefore places every item at its grid coordinate and emits empty
filler cells for uncovered slots — otherwise the browser's automatic table
layout would pull data cells left and break the header alignment.
"""

from __future__ import annotations


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _span(header: dict) -> int:
    return max(1, _int(header.get("span", 1), 1))


def band_len(band: dict) -> int:
    return max(
        _int(band.get("length", 0), 0),
        max((_int(h.get("start", 0), 0) + _span(h) for h in band.get("headers", [])),
            default=0),
    )


def _rect(cell: dict) -> tuple[int, int, int, int]:
    return (
        _int(cell.get("row", 0), 0),
        _int(cell.get("col", 0), 0),
        max(1, _int(cell.get("rowspan", 1), 1)),
        max(1, _int(cell.get("colspan", 1), 1)),
    )


def build_table(document: dict) -> dict:
    row_bands = document.get("row_bands", [])
    col_bands = document.get("col_bands", [])
    cells = document.get("cells", [])
    header_rows = len(col_bands)
    header_cols = len(row_bands)

    leaf_rows = max((band_len(b) for b in row_bands), default=0)
    leaf_cols = max((band_len(b) for b in col_bands), default=0)
    for cell in cells:
        r, c, rs, cs = _rect(cell)
        leaf_rows = max(leaf_rows, r + rs)
        leaf_cols = max(leaf_cols, c + cs)

    items: list[dict] = []
    for band_index, band in enumerate(col_bands):
        for header in band.get("headers", []):
            start = _int(header.get("start", 0), 0)
            items.append({
                "kind": "col-header",
                "axis": "cols",
                "id": header.get("id"),
                "label": header.get("label", ""),
                "band": band.get("name", ""),
                "grid_row": band_index,
                "grid_col": header_cols + start,
                "rowspan": 1,
                "colspan": _span(header),
                "leaf_start": start,
                "leaf_end": start + _span(header),
            })
    for band_index, band in enumerate(row_bands):
        for header in band.get("headers", []):
            start = _int(header.get("start", 0), 0)
            items.append({
                "kind": "row-header",
                "axis": "rows",
                "id": header.get("id"),
                "label": header.get("label", ""),
                "band": band.get("name", ""),
                "grid_row": header_rows + start,
                "grid_col": band_index,
                "rowspan": _span(header),
                "colspan": 1,
                "leaf_start": start,
                "leaf_end": start + _span(header),
            })
    for cell in cells:
        r, c, rs, cs = _rect(cell)
        total = bool(cell.get("total"))
        items.append({
            "kind": "data",
            "axis": None,
            "id": cell.get("id"),
            "label": (cell.get("value") or "（无法计算）") if total
            else cell.get("text", ""),
            "name": cell.get("text", ""),
            "value": cell.get("value", ""),
            "total": total,
            "read": cell.get("read", ""),
            "status": cell.get("status", "ok"),
            "manual": bool(cell.get("manual")),
            "grid_row": header_rows + r,
            "grid_col": header_cols + c,
            "rowspan": rs,
            "colspan": cs,
            "leaf_row": r,
            "leaf_col": c,
        })

    total_rows = max(header_rows + leaf_rows, 1)
    total_cols = max(header_cols + leaf_cols, 1)
    occupied: dict[tuple[int, int], dict] = {}
    collisions: list[str] = []

    for item in sorted(items, key=lambda i: (i["grid_row"], i["grid_col"], i["kind"])):
        out_of_bounds = (item["grid_row"] < 0 or item["grid_col"] < 0
                         or item["grid_row"] + item["rowspan"] > total_rows
                         or item["grid_col"] + item["colspan"] > total_cols)
        clash = any((item["grid_row"] + dr, item["grid_col"] + dc) in occupied
                    for dr in range(item["rowspan"])
                    for dc in range(item["colspan"]))
        if out_of_bounds or clash:
            item["collision"] = True
            collisions.append(
                f"{item['kind']} {item.get('id') or item.get('label')} 越界或重叠"
            )
            continue
        for dr in range(item["rowspan"]):
            for dc in range(item["colspan"]):
                occupied[(item["grid_row"] + dr, item["grid_col"] + dc)] = item

    # Fill uncovered slots so the browser's table layout matches coordinates.
    # Slots covered by a cell/header that starts in an earlier row are skipped:
    # the browser already lays that cell out over this row.
    starting = {(i["grid_row"], i["grid_col"]): i for i in items
                if not i.get("collision")}
    grid: list[list[dict]] = []
    for r in range(total_rows):
        row: list[dict] = []
        c = 0
        while c < total_cols:
            item = starting.get((r, c))
            if item is not None:
                row.append(item)
                c += item["colspan"]
                continue
            if (r, c) not in occupied:
                row.append({"kind": "gap", "grid_row": r, "grid_col": c,
                            "rowspan": 1, "colspan": 1})
            c += 1
        grid.append(row)

    data_cells = [i for i in items
                  if i["kind"] == "data" and not i.get("collision")]
    data_cells.sort(key=lambda i: (i["leaf_row"], i["leaf_col"]))
    return {
        "rows": grid,
        "data_cells": data_cells,
        "collisions": collisions,
        "header_rows": header_rows,
        "header_cols": header_cols,
        "leaf_rows": leaf_rows,
        "leaf_cols": leaf_cols,
    }
