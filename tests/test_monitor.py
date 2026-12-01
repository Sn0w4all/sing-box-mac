#!/usr/bin/env python3
import importlib.util
import json
from http.client import HTTPConnection
from pathlib import Path
import tempfile
import threading
import time
import unittest


SPEC = importlib.util.spec_from_file_location(
    "monitor", Path(__file__).resolve().parents[1] / "scripts" / "monitor.py"
)
monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitor)


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        self.state = {
            "checked_at": self.now - 4,
            "mode": "manual",
            "selected": "vps-hysteria2",
            "health": "degraded",
            "pending_alerts": 2,
            "channels": {
                "vps-grpc": {"delay_ms": None, "last_ok_at": self.now - 60, "failures": 2},
                "vps-hysteria2": {"delay_ms": 180, "last_ok_at": self.now - 4, "successes": 3},
            },
        }

    def test_live_dashboard_shows_selection_and_checks(self):
        page = monitor.render_dashboard(self.state, self.now)
        for expected in ("Ручной", "Hysteria2", "180 мс", "1 мин назад", "4 с назад", "Оповещений в очереди"):
            self.assertIn(expected, page)
        self.assertIn('http-equiv="refresh" content="5"', page)

    def test_old_or_missing_data_is_obvious(self):
        self.state["checked_at"] = self.now - 91
        self.assertIn("Данные устарели", monitor.render_dashboard(self.state, self.now))
        self.assertIn("Ожидание первой проверки", monitor.render_dashboard({}, self.now))

    def test_display_does_not_echo_unknown_fields(self):
        self.state["secret"] = "unrelated-private-value"
        self.state["channels"]["<script>alert(1)</script>"] = {"delay_ms": 10}
        self.state["channels"]["vps-grpc"]["delay_ms"] = "<script>alert(1)</script>"
        page = monitor.render_dashboard(self.state, self.now)
        self.assertNotIn("unrelated-private-value", page)
        self.assertNotIn("<script>", page)


class DashboardHTTPTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temp) / "state.json"
        self.server = self.enterContext(monitor.create_server(0, self.path))
        worker = threading.Thread(target=self.server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method="GET", path="/", host=None):
        port = self.server.server_address[1]
        client = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            client.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
            response = client.getresponse()
            return response.status, response.headers, response.read().decode("utf-8")
        finally:
            client.close()

    def test_serves_fresh_state_only_for_loopback_host(self):
        self.path.write_text(json.dumps({"checked_at": int(time.time()), "health": "all_down"}))
        code, headers, body = self.request()
        self.assertEqual(code, 200)
        self.assertIn("Все каналы недоступны", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.request(host="example.org")[0], 400)
        self.assertEqual(self.request(path="/state.json")[0], 404)
        self.assertEqual(self.request(method="POST")[0], 405)

    def test_corrupt_state_does_not_take_down_monitor(self):
        self.path.write_text("{")
        self.assertIn("Ожидание первой проверки", self.request()[2])


if __name__ == "__main__":
    unittest.main()
