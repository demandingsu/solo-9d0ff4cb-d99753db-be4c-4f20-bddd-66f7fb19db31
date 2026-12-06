"""Self-tests: reading order, manual pins, publish gating, xlsx import."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import checks, excel, layout, model  # noqa: E402
from app.store import Store  # noqa: E402


class ModelReadingTests(unittest.TestCase):
    def setUp(self):
        self.state = model.sample_state()

    def cell(self, row, col):
        for cell in self.state["cells"]:
            if cell["row"] == row and cell["col"] == col:
                return cell
        raise AssertionError((row, col))

    def test_wide_cell_reads_both_grades(self):
        preview = model.preview_cell(self.state, self.cell(0, 0))
        self.assertEqual(
            preview["read"],
            "一年级，二年级，一班，二班，三班，四班，语文，平时，两年级语文平时合计",
        )

    def test_row_headers_follow_outer_to_inner(self):
        preview = model.preview_cell(self.state, self.cell(1, 0))
        self.assertEqual(preview["read"], "一年级，一班，语文，期末，92")

    def test_same_name_headers_are_all_read(self):
        preview = model.preview_cell(self.state, self.cell(0, 0))
        self.assertIn("平时", preview["read"])
        # both 期末 headers cover different columns; a wide cell sees both
        both = self.cell(3, 0)  # spans all 4 columns, rows 3 only -> 数学/期末
        self.assertEqual(
            model.preview_cell(self.state, both)["read"],
            "一年级，二年级，一班，二班，三班，四班，数学，期末，两年级数学期末合计",
        )

    def test_manual_pin_survives_rename_and_move(self):
        cell = self.cell(1, 0)
        yuwen = model.find_header(self.state, self._id("语文"))
        model.set_manual(self.state, cell["id"], [yuwen["header_id"]])
        self.assertEqual(model.preview_cell(self.state, cell)["read"], "语文，92")

        model.update_header(self.state, "rows", yuwen["header_id"], label="语文科")
        self.assertEqual(model.preview_cell(self.state, cell)["read"], "语文科，92")

        self.assertTrue(model.move_header(self.state, "rows", yuwen["header_id"], 1))
        self.assertEqual(model.preview_cell(self.state, cell)["read"], "语文科，92")

    def test_deleted_pin_breaks_cell_and_blocks_publish(self):
        cell = self.cell(1, 0)
        yuwen = model.find_header(self.state, self._id("语文"))
        model.set_manual(self.state, cell["id"], [yuwen["header_id"]])
        affected = model.delete_header(self.state, "rows", yuwen["header_id"])
        self.assertEqual(affected, [cell["id"]])
        preview = model.preview_cell(self.state, cell)
        self.assertEqual(preview["status"], "broken")
        self.assertEqual(preview["missing"], [yuwen["header_id"]])
        # other cells still read normally
        other = model.preview_cell(self.state, self.cell(1, 1))
        self.assertEqual(other["status"], "ok")
        errors = checks.run_checks(self.state)
        self.assertTrue(any("手选的表头已删除" in e for e in errors))
        with self.assertRaises(checks.PublishError):
            checks.publish(self.state, "2026-01-01T00:00:00+00:00")
        # fixing it (clearing the manual choice) unblocks publishing
        model.clear_manual(self.state, cell["id"])
        checks.publish(self.state, "2026-01-01T00:00:00+00:00")

    def test_cell_spanning_rows_and_columns(self):
        state = model.sample_state()
        state["cells"] = [c for c in state["cells"]
                          if not (c["row"] in (0, 1) and c["col"] in (0, 1))]
        cell = model.add_cell(state, 0, 0, 2, 2, "合成")
        # one column level in, then one row level in; nothing read twice
        self.assertEqual(
            model.preview_cell(state, cell)["read"],
            "一年级，一班，二班，语文，平时，期末，合成",
        )

    def test_duplicate_labels_are_distinct_headers(self):
        state = model.sample_state()
        jieqi = [r for r in model.header_records(state, "rows")
                 if r["label"] == "期末"]
        self.assertEqual(len(jieqi), 2)
        self.assertNotEqual(jieqi[0]["header_id"], jieqi[1]["header_id"])
        # the wide total spanning all 4 rows sees 数学 + its single 期末 only
        total = next(c for c in state["cells"] if c["row"] == 3)
        preview = model.preview_cell(state, total)
        self.assertEqual(preview["labels"].count("期末"), 1)

    def test_deleting_unpinned_header_keeps_geometry(self):
        shuxue = model.find_header(self.state, self._id("数学"))
        model.delete_header(self.state, "rows", shuxue["header_id"])
        self.assertEqual(model.leaf_sizes(self.state), (4, 4))
        self.assertEqual(
            model.preview_cell(self.state, self.cell(1, 0))["read"],
            "一年级，一班，语文，期末，92",
        )

    def _id(self, label):
        for record in model.header_records(self.state, "rows"):
            if record["label"] == label:
                return record["header_id"]
        raise AssertionError(label)


class LayoutTests(unittest.TestCase):
    def test_header_and_data_grid(self):
        state = model.sample_state()
        built = layout.build_table(state)
        self.assertEqual(built["header_rows"], 2)
        self.assertEqual(built["header_cols"], 2)
        # first header row: two grade headers, each 2 wide
        first = [item for item in built["rows"][0] if item["kind"] == "col-header"]
        self.assertEqual([(i["label"], i["colspan"]) for i in first],
                         [("一年级", 2), ("二年级", 2)])
        self.assertEqual(len(built["data_cells"]), 10)
        self.assertEqual(built["collisions"], [])

    def test_reader_order_is_row_major(self):
        built = layout.build_table(model.sample_state())
        order = [(i["leaf_row"], i["leaf_col"]) for i in built["data_cells"]]
        self.assertEqual(order, sorted(order))


class ExcelTests(unittest.TestCase):
    def test_roundtrip_and_import(self):
        grid = [
            ["", "", "一年级", "", "二年级", ""],
            ["", "", "一班", "二班", "三班", "四班"],
            ["语文", "平时", "92", "88", "85", "90"],
            ["", "期末", "80", "81", "82", "83"],
            ["数学", "平时", "70", "71", "72", "73"],
            ["", "期末", "60", "61", "62", "63"],
        ]
        merges = ["C1:D1", "E1:F1", "A1:A2", "A3:A4"]
        handle, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(handle)
        try:
            excel.write_xlsx(path, grid, merges)
            read_back = excel.read_xlsx(path)
            self.assertEqual(read_back, grid)
            self.assertEqual(excel.read_merges(path), merges)
            state = excel.build_state_from_sheet(read_back, excel.read_merges(path),
                                                 header_rows=2, header_cols=2, title="导入")
        finally:
            os.unlink(path)
        self.assertEqual(len(state["cells"]), 16)
        previews = model.all_previews(state)
        self.assertEqual(previews[0]["read"], "一年级，一班，语文，平时，92")
        self.assertEqual(previews[2]["read"], "二年级，三班，语文，平时，85")
        self.assertEqual(model.leaf_sizes(state), (4, 4))


class StoreTests(unittest.TestCase):
    def test_roundtrip(self):
        handle, path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        try:
            store = Store(path)
            self.assertIsNone(store.load())
            store.save(model.sample_state())
            loaded = store.load()
            self.assertEqual(loaded["title"], "期末成绩汇总（示例）")
            self.assertEqual(
                model.preview_cell(loaded, loaded["cells"][0])["read"],
                "一年级，二年级，一班，二班，三班，四班，语文，平时，两年级语文平时合计",
            )
        finally:
            os.unlink(path)


class AppTests(unittest.TestCase):
    def setUp(self):
        handle, self.db = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        from app import create_app

        self.client = create_app({"DATABASE": self.db, "TESTING": True}).test_client()

    def tearDown(self):
        os.unlink(self.db)

    def api(self, action, **body):
        response = self.client.post("/api/edit", json={"action": action, **body})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()

    def test_pages(self):
        self.assertEqual(self.client.get("/teacher").status_code, 200)
        self.assertIn("还没有发布", self.client.get("/student").get_data(as_text=True))

    def test_publish_and_read_parity(self):
        data = self.api("title", title="校对测试")
        cell = data["table"]["data_cells"][0]
        preview = data["preview"][cell["id"]]["read"]
        published = self.client.post("/api/publish")
        self.assertEqual(published.status_code, 200)
        student = self.client.get("/api/student").get_json()
        self.assertEqual(student["layout"]["data_cells"][0]["read"], preview)
        html = self.client.get("/student").get_data(as_text=True)
        self.assertIn(preview, html)

    def test_failed_publish_keeps_previous_snapshot(self):
        self.assertEqual(self.client.post("/api/publish").status_code, 200)
        before = self.client.get("/api/student").get_json()["published_at"]
        data = self.client.get("/api/state").get_json()
        cell = data["table"]["data_cells"][0]
        header = next(h for h in data["headers"] if h["axis"] == "cols")
        self.api("set-manual", cell_id=cell["id"], headers=[header["id"]])
        self.api("delete-header", axis="cols", header_id=header["id"])
        response = self.client.post("/api/publish")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["previous"], before)
        after = self.client.get("/api/student").get_json()
        self.assertEqual(after["published_at"], before)

        # the rest of the table still previews normally
        state = self.client.get("/api/state").get_json()
        others = [p for p in state["preview"].values() if p["status"] == "ok"]
        self.assertGreater(len(others), 1)

    def test_manual_follows_rename(self):
        data = self.client.get("/api/state").get_json()
        cell = data["table"]["data_cells"][1]
        header = next(h for h in data["headers"] if h["label"] == "语文")
        self.api("set-manual", cell_id=cell["id"], headers=[header["id"]])
        data = self.api("update-header", axis="rows", header_id=header["id"], label="语文科")
        self.assertEqual(data["preview"][cell["id"]]["read"], "语文科，92")


if __name__ == "__main__":
    unittest.main()
