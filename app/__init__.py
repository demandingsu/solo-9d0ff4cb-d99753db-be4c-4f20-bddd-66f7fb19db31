"""Flask app wiring: teacher editor and student reader."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, url_for

from . import excel, layout
from .checks import PublishError, broken_cells, publish, run_checks
from .model import (
    AXES,
    AXIS_NAME,
    ModelError,
    add_band,
    add_cell,
    add_header,
    all_previews,
    bands,
    clear_manual,
    delete_cell,
    delete_header,
    find_header,
    leaf_count,
    move_header,
    sample_state,
    set_manual,
    set_title,
    sorted_cells,
    update_cell,
    update_header,
)
from .store import Store


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-secret"),
        DATABASE=os.environ.get(
            "DATABASE", str(Path(app.root_path).parent / "data" / "app.db")
        ),
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    )
    if config:
        app.config.update(config)

    store = Store(app.config["DATABASE"])
    app.extensions["store"] = store

    def current_state() -> dict:
        state = store.load()
        if state is None:
            state = sample_state()
            store.save(state)
        return state

    def view(state: dict) -> dict:
        previews = {p["cell_id"]: p for p in all_previews(state)}
        cells = []
        for cell in sorted_cells(state):
            preview = previews[cell["id"]]
            cells.append({
                **cell,
                "read": preview["read"],
                "labels": preview["labels"],
                "status": preview["status"],
                "missing": preview["missing"],
            })
        document = {
            "title": state.get("title"),
            "row_bands": state.get("row_bands", []),
            "col_bands": state.get("col_bands", []),
            "cells": cells,
        }
        table = layout.build_table(document)
        published = state.get("published") or {}
        return {
            "state": state,
            "table": table,
            "preview": {p["cell_id"]: p for p in previews.values()},
            "errors": run_checks(state),
            "broken": broken_cells(state),
            "can_publish": not run_checks(state) and bool(state.get("cells")),
            "summary": {
                "rows": leaf_count(state, "rows"),
                "cols": leaf_count(state, "cols"),
                "cells": len(state.get("cells", [])),
                "broken": len(broken_cells(state)),
            },
            "published_at": published.get("published_at"),
            "published_cells": len(published.get("cells", [])),
            "headers": [
                {
                    "id": record["header_id"],
                    "axis": record["axis"],
                    "label": record["label"],
                    "band": record["band"].get("name") or AXIS_NAME[record["axis"]],
                }
                for axis in AXES
                for record in _records(state, axis)
            ],
            "pins": _pins(state),
        }

    # ------------------------------------------------------------------ pages

    @app.get("/")
    def index():
        return redirect(url_for("teacher"))

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    @app.get("/teacher")
    def teacher():
        state = current_state()
        return render_template(
            "editor.html", data=view(state), state=state, axis_names=AXIS_NAME
        )

    @app.get("/student")
    def student():
        state = store.load() or {}
        snapshot = state.get("published")
        if not snapshot:
            return render_template("student.html", data=None)
        return render_template(
            "student.html",
            data={
                "title": snapshot["title"],
                "published_at": snapshot["published_at"],
                "layout": layout.build_table(snapshot),
            },
        )

    @app.template_filter("deleted_label")
    def deleted_label(header_id: str) -> str:
        from .model import deleted_header_label

        state = store.load() or {}
        return deleted_header_label(state, str(header_id))

    # --------------------------------------------------------------------- api

    API = "/api"

    @app.get(f"{API}/state")
    def api_state():
        return jsonify({"ok": True, **view(current_state())})

    @app.post(f"{API}/edit")
    def api_edit():
        state = current_state()
        payload = request.get_json(silent=True) or {}
        action = payload.get("action")
        try:
            if action == "title":
                set_title(state, payload.get("title", ""))
            elif action == "add-band":
                axis = _axis(payload)
                add_band(state, axis, payload.get("name", ""))
            elif action == "add-header":
                axis = _axis(payload)
                band_id = payload.get("band_id", "")
                if not band_id:
                    if not bands(state, axis):
                        add_band(state, axis, "")
                    band_id = bands(state, axis)[-1]["id"]
                add_header(
                    state, axis, band_id,
                    payload.get("label", ""),
                    payload.get("span", 1),
                    payload.get("start", None),
                )
            elif action == "update-header":
                axis = _axis(payload)
                record = _require_header(state, payload.get("header_id", ""))
                update_header(
                    state, axis, record["header_id"],
                    label=payload.get("label"),
                    span=payload.get("span"),
                    start=payload.get("start"),
                )
            elif action == "move-header":
                axis = _axis(payload)
                record = _require_header(state, payload.get("header_id", ""))
                if not move_header(state, axis, record["header_id"],
                                   int(payload.get("direction", 1))):
                    raise ModelError("已经到头了，无法再移动")
            elif action == "delete-header":
                axis = _axis(payload)
                record = _require_header(state, payload.get("header_id", ""))
                affected = delete_header(state, axis, record["header_id"])
                store.save(state)
                return jsonify({
                    "ok": True,
                    "affected": affected,
                    **view(state),
                })
            elif action == "add-cell":
                add_cell(
                    state,
                    payload.get("row", 0), payload.get("col", 0),
                    payload.get("rowspan", 1), payload.get("colspan", 1),
                    payload.get("text", ""),
                )
            elif action == "update-cell":
                update_cell(
                    state, payload.get("cell_id", ""),
                    payload.get("row", 0), payload.get("col", 0),
                    payload.get("rowspan", 1), payload.get("colspan", 1),
                    payload.get("text", ""),
                )
            elif action == "delete-cell":
                delete_cell(state, payload.get("cell_id", ""))
            elif action == "set-manual":
                set_manual(state, payload.get("cell_id", ""), payload.get("headers", []))
            elif action == "clear-manual":
                clear_manual(state, payload.get("cell_id", ""))
            elif action == "reset":
                state = sample_state()
            else:
                raise ModelError("未知操作")
        except (ModelError, ValueError, TypeError) as exc:
            return jsonify({"ok": False, "errors": [str(exc)]}), 400
        store.save(state)
        return jsonify({"ok": True, **view(state)})

    @app.post(f"{API}/publish")
    def api_publish():
        state = current_state()
        snapshot = state.get("published")
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            publish(state, stamp)
        except PublishError as exc:
            return jsonify({
                "ok": False,
                "errors": exc.errors,
                "previous": (snapshot or {}).get("published_at"),
                "broken": broken_cells(state),
            }), 409
        store.save(state)
        published = state["published"]
        return jsonify({
            "ok": True,
            "published_at": published["published_at"],
            "cells": len(published["cells"]),
        })

    @app.post(f"{API}/import")
    def api_import():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return jsonify({"ok": False, "errors": ["请选择 .xlsx 文件"]}), 400
        if not upload.filename.lower().endswith(".xlsx"):
            return jsonify({"ok": False, "errors": ["只支持 .xlsx 文件"]}), 400
        header_rows = _optional_int(request.form.get("header_rows"))
        header_cols = _optional_int(request.form.get("header_cols"))
        if header_rows is None or header_cols is None:
            return jsonify({
                "ok": False,
                "errors": ["请同时填写列表头行数和行表头列数（可为 0）"],
            }), 400
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "upload.xlsx")
            upload.save(path)
            try:
                grid = excel.read_xlsx(path)
                merges = excel.read_merges(path)
                imported = excel.build_state_from_sheet(
                    grid, merges,
                    title=request.form.get("title") or upload.filename,
                    header_rows=header_rows,
                    header_cols=header_cols,
                )
            except ModelError as exc:
                return jsonify({"ok": False, "errors": [str(exc)]}), 400
            old = store.load() or {}
            imported["published"] = old.get("published")
            store.save(imported)
        return jsonify({"ok": True, **view(imported)})

    @app.get("/api/student")
    def api_student():
        state = store.load() or {}
        snapshot = state.get("published")
        if not snapshot:
            return jsonify({"ok": False, "errors": ["老师还没有发布表格"]}), 404
        return jsonify({
            "ok": True,
            "title": snapshot["title"],
            "published_at": snapshot["published_at"],
            "layout": layout.build_table(snapshot),
        })

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("error.html", code=404, message="页面不存在"), 404

    return app


def _axis(payload: dict) -> str:
    axis = payload.get("axis")
    if axis not in AXES:
        raise ModelError("未知的表头方向")
    return axis


def _require_header(state: dict, header_id: str) -> dict:
    from .model import find_header

    record = find_header(state, header_id)
    if not record:
        raise ModelError("表头不存在")
    return record


def _records(state: dict, axis: str):
    from .model import header_records

    return header_records(state, axis)


def _pins(state: dict) -> dict[str, list[str]]:
    pins: dict[str, list[str]] = {}
    for cell in state.get("cells", []):
        for header_id in cell.get("manual") or []:
            pins.setdefault(header_id, []).append(cell["id"])
    return pins


def _optional_int(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ModelError("表头行数/列数必须是整数")


app = create_app()
