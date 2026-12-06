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


class TotalTests(unittest.TestCase):
    """Totals: shared details, recompute, broken states, publish gating."""

    def setUp(self):
        self.state = model.sample_state()
        # Two extra total slots below the sample table.
        self.extra = model.add_cell(self.state, 4, 0, 1, 1, "合计甲")
        self.extra2 = model.add_cell(self.state, 5, 0, 1, 1, "合计乙")
        self.extra3 = model.add_cell(self.state, 5, 1, 1, 1, "合计丙")

    def cell(self, row, col):
        for cell in self.state["cells"]:
            if cell["row"] == row and cell["col"] == col:
                return cell
        raise AssertionError((row, col))

    def test_total_sums_details_and_reads_computed_value(self):
        total = self.extra
        model.set_total(self.state, total["id"],
                        [self.cell(1, 0)["id"], self.cell(1, 1)["id"]])
        preview = model.preview_cell(self.state, total)
        self.assertEqual(preview["status"], "ok")
        self.assertEqual(preview["total_value"], "180")
        self.assertTrue(preview["read"].endswith("，180"))
        self.assertEqual(len(preview["details"]), 2)

    def test_shared_detail_reached_twice_is_counted_once(self):
        # 合计甲 adds 92 + 88; 合计乙 adds 合计甲 and 88 again -> 88 counted once
        model.set_total(self.state, self.extra["id"],
                        [self.cell(1, 0)["id"], self.cell(1, 1)["id"]])
        model.set_total(self.state, self.extra2["id"],
                        [self.extra["id"], self.cell(1, 1)["id"]])
        results = model.total_results(self.state)
        self.assertEqual(results[self.extra["id"]]["value"], "180")
        self.assertEqual(results[self.extra2["id"]]["value"], "180")
        self.assertEqual(len(results[self.extra2["id"]]["details"]), 2)

        # a diamond: 合计乙 and 合计丙 share 92, 合计甲 adds both -> 92 once
        model.set_total(self.state, self.extra2["id"], [self.cell(1, 0)["id"]])
        model.set_total(self.state, self.extra3["id"], [self.cell(1, 0)["id"]])
        model.set_total(self.state, self.extra["id"],
                        [self.extra2["id"], self.extra3["id"]])
        results = model.total_results(self.state)
        self.assertEqual(results[self.extra["id"]]["value"], "92")
        self.assertEqual(len(results[self.extra["id"]]["details"]), 1)

    def test_editing_a_detail_recomputes_preview(self):
        total = self.extra
        model.set_total(self.state, total["id"], [self.cell(1, 0)["id"]])
        self.assertEqual(model.preview_cell(self.state, total)["total_value"], "92")
        model.update_cell(self.state, self.cell(1, 0)["id"], 1, 0, 1, 1, "92.5")
        self.assertEqual(model.preview_cell(self.state, total)["total_value"], "92.5")
        # decimals stay exact (no float drift)
        model.update_cell(self.state, self.cell(1, 0)["id"], 1, 0, 1, 1, "0.1")
        model.update_cell(self.state, self.cell(1, 1)["id"], 1, 1, 1, 1, "0.2")
        model.set_total(self.state, total["id"],
                        [self.cell(1, 0)["id"], self.cell(1, 1)["id"]])
        self.assertEqual(model.preview_cell(self.state, total)["total_value"], "0.3")

    def test_deleted_reference_marks_affected_total_only(self):
        total = self.extra
        other_total = self.extra2
        model.set_total(self.state, total["id"],
                        [self.cell(1, 0)["id"], self.cell(1, 1)["id"]])
        model.set_total(self.state, other_total["id"], [self.cell(1, 1)["id"]])
        affected = model.delete_cell(self.state, self.cell(1, 0)["id"])
        self.assertEqual(affected, [total["id"]])
        self.assertEqual(model.preview_cell(self.state, total)["status"], "broken")
        self.assertEqual(model.preview_cell(self.state, other_total)["status"], "ok")
        errors = checks.run_checks(self.state)
        self.assertTrue(any("已被删除" in e and "合计" in e for e in errors))
        with self.assertRaises(checks.PublishError):
            checks.publish(self.state, "2026-01-01T00:00:00+00:00")
        # clearing the reference fixes the total
        model.set_total(self.state, total["id"], [self.cell(1, 1)["id"]])
        checks.publish(self.state, "2026-01-01T00:00:00+00:00")

    def test_non_decimal_detail_blocks_publish(self):
        total = self.extra
        model.set_total(self.state, total["id"], [self.cell(1, 0)["id"]])
        model.update_cell(self.state, self.cell(1, 0)["id"], 1, 0, 1, 1, "九十二")
        preview = model.preview_cell(self.state, total)
        self.assertEqual(preview["status"], "broken")
        self.assertIn("（合计无法计算）", preview["read"])
        self.assertTrue(any("不是十进制数" in e for e in checks.run_checks(self.state)))
        with self.assertRaises(checks.PublishError):
            checks.publish(self.state, "2026-01-01T00:00:00+00:00")

    def test_reference_cycle_marks_only_cycle_members(self):
        model.set_total(self.state, self.extra["id"], [self.extra2["id"]])
        model.set_total(self.state, self.extra2["id"], [self.extra["id"]])
        model.set_total(self.state, self.extra3["id"], [self.cell(1, 0)["id"]])
        previews = {p["cell_id"]: p for p in model.all_previews(self.state)}
        self.assertEqual(previews[self.extra["id"]]["status"], "broken")
        self.assertEqual(previews[self.extra2["id"]]["status"], "broken")
        self.assertIn("引用成环", previews[self.extra["id"]]["total_errors"][0])
        # the total that is not in the cycle still computes
        self.assertEqual(previews[self.extra3["id"]]["status"], "ok")
        self.assertEqual(previews[self.extra3["id"]]["total_value"], "92")
        errors = checks.run_checks(self.state)
        self.assertTrue(any("引用成环" in e for e in errors))

    def test_self_reference_is_a_cycle(self):
        model.set_total(self.state, self.extra["id"], [self.extra["id"]])
        preview = model.preview_cell(self.state, self.extra)
        self.assertEqual(preview["status"], "broken")
        self.assertIn("引用成环", preview["total_errors"][0])

    def test_total_without_refs_is_marked(self):
        model.set_total(self.state, self.extra["id"], [], total=True)
        self.assertEqual(model.preview_cell(self.state, self.extra)["status"], "broken")
        self.assertTrue(any("还没有引用" in e for e in checks.run_checks(self.state)))


class SnapshotTests(unittest.TestCase):
    def test_snapshot_value_and_read_come_from_same_draft(self):
        state = model.sample_state()
        detail = next(c for c in state["cells"] if c["text"] == "92")
        total = model.add_cell(state, 4, 0, 1, 1, "新合计")
        model.set_total(state, total["id"], [detail["id"]])
        preview = model.preview_cell(state, total)
        snapshot = checks.build_snapshot(state, "2026-01-01T00:00:00+00:00")
        snap_total = next(c for c in snapshot["cells"] if c["id"] == total["id"])
        self.assertEqual(snap_total["value"], preview["total_value"])
        self.assertEqual(snap_total["read"], preview["read"])
        self.assertEqual(snap_total["details"], preview["details"])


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

    def test_set_total_and_student_parity(self):
        data = self.client.get("/api/state").get_json()
        cells = {c["text"]: c["id"] for c in data["state"]["cells"]}
        total = cells["两年级语文平时合计"]
        data = self.api("set-total", cell_id=total, total=True,
                        refs=[cells["92"], cells["88"]])
        self.assertEqual(data["preview"][total]["total_value"], "180")
        self.assertEqual(data["preview"][total]["read"],
                         "一年级，二年级，一班，二班，三班，四班，语文，平时，180")
        self.assertEqual(self.client.post("/api/publish").status_code, 200)
        student = self.client.get("/api/student").get_json()
        published = next(c for c in student["layout"]["data_cells"] if c["id"] == total)
        self.assertEqual(published["read"], data["preview"][total]["read"])
        self.assertEqual(published["label"], "180")

    def test_broken_total_blocks_publish_and_keeps_old_snapshot(self):
        self.assertEqual(self.client.post("/api/publish").status_code, 200)
        before = self.client.get("/api/student").get_json()["published_at"]
        data = self.client.get("/api/state").get_json()
        cells = {c["text"]: c["id"] for c in data["state"]["cells"]}
        self.api("set-total", cell_id=cells["两年级语文平时合计"],
                 total=True, refs=[cells["92"]])
        self.api("update-cell", cell_id=cells["92"], row=1, col=0,
                 rowspan=1, colspan=1, text="九十二")
        state = self.client.get("/api/state").get_json()
        self.assertFalse(state["can_publish"])
        self.assertTrue(state["total_errors"])
        response = self.client.post("/api/publish")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["previous"], before)
        self.assertEqual(
            self.client.get("/api/student").get_json()["published_at"], before
        )

    def test_edit_saved_during_publish_round_stays_draft(self):
        """A publish snapshots the saved draft; a later edit must not leak."""
        self.api("title", title="旧标题")
        self.assertEqual(self.client.post("/api/publish").status_code, 200)
        self.assertIn("旧标题", self.client.get("/student").get_data(as_text=True))
        self.api("title", title="新标题")
        # draft now differs from the snapshot: students still read the old title
        html = self.client.get("/student").get_data(as_text=True)
        self.assertIn("旧标题", html)
        self.assertNotIn("新标题", html)
        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["state"]["title"], "新标题")
        self.assertEqual(self.client.post("/api/publish").status_code, 200)
        self.assertIn("新标题", self.client.get("/student").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
