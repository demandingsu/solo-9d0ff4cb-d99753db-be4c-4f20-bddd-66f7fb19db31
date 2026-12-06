"""End-to-end HTTP smoke test: starts a real server and walks the flows."""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402


class Server:
    def __init__(self):
        handle, self.db = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.app = create_app({"DATABASE": self.db})
        self.httpd = make_server("127.0.0.1", 0, self.app)
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        time.sleep(0.2)

    def close(self):
        self.httpd.shutdown()
        self.thread.join(timeout=5)
        os.unlink(self.db)

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        with urllib.request.urlopen(self.url(path), timeout=10) as response:
            return response.status, response.read().decode("utf-8")

    def post_json(self, path, payload):
        request = urllib.request.Request(
            self.url(path), data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())


class ReaderHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.reads = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "td" and "data-cell" in data:
            self.reads.append(data.get("data-read", ""))

    def handle_data(self, data):
        pass


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server()

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_full_flow(self):
        status, html = self.server.get("/teacher")
        self.assertEqual(status, 200)
        self.assertIn("表格校对", html)
        # a wide total cell's preview is on the teacher page
        status, api_state = self.server.get("/api/state")
        state = json.loads(api_state)
        widest = max(state["preview"].values(), key=lambda p: len(p["labels"]))
        self.assertIn("一年级", widest["read"])
        self.assertIn("二年级", widest["read"])

        status, published = self.server.post_json("/api/publish", {})
        self.assertEqual(status, 200)

        status, student_html = self.server.get("/student")
        self.assertEqual(status, 200)
        parser = ReaderHTML()
        parser.feed(student_html)
        published_reads = [read for read in parser.reads]
        self.assertTrue(published_reads)
        # every student cell text equals the teacher preview at publish time
        status, student = self.server.get("/api/student")
        student = json.loads(student)
        cells = student["layout"]["data_cells"]
        self.assertEqual([c["read"] for c in cells], published_reads)
        for cell in cells:
            self.assertEqual(state["preview"][cell["id"]]["read"], cell["read"])
            self.assertIn(cell["read"], student_html)

    def test_unicode_escaped_preview_not_double_rendered(self):
        status, html = self.server.get("/student")
        self.assertEqual(status, 200)
        self.assertNotIn("&amp;#", html)


if __name__ == "__main__":
    unittest.main()
