"""Exercise the failover CLI against a local Clash API stand-in."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "failover.sh"
GRPC = "vps-grpc"
REALITY = "vps-reality"
HYSTERIA = "vps-hysteria2"
CHANNELS = (GRPC, REALITY, HYSTERIA)


class ClashHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, code, data=None):
        body = b"" if data is None else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/proxies/proxy":
            if not self.server.engine_up:
                self.reply(503)
                return
            response = {
                "type": "Selector", "now": self.server.selected, "all": self.server.channels,
                **self.server.selector_override,
            }
            self.reply(200, response)
            return

        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "proxies" or parts[2] != "delay":
            self.reply(404)
            return
        channel = unquote(parts[1])
        if channel not in self.server.channels:
            self.reply(404)
            return

        self.server.probes.append(channel)
        if self.server.probe_barrier is not None:
            try:
                self.server.probe_barrier.wait(timeout=2)
            except threading.BrokenBarrierError:
                self.reply(504)
                return
        delay = self.server.delays[channel]
        if delay is None:
            self.reply(504)
        else:
            self.reply(200, {"delay": delay})

    def do_PUT(self):
        if self.path != "/proxies/proxy":
            self.reply(404)
            return
        requested = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["name"]
        if self.server.reject_switch or requested not in self.server.channels:
            self.reply(503)
            return
        self.server.selected = requested
        self.server.switches.append(requested)
        self.reply(204)


class ClashServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ClashHandler)
        self.channels = CHANNELS
        self.selected = GRPC
        self.delays = {GRPC: 120, REALITY: 55, HYSTERIA: 22}
        self.engine_up = True
        self.reject_switch = False
        self.selector_override = {}
        self.switches = []
        self.probes = []
        self.probe_barrier = None


class FailoverTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state_path = self.root / "state" / "state.json"
        self.server = ClashServer()
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True, kwargs={"poll_interval": 0.01},
        )
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("CVPS_")}
        self.env.update(
            HOME=str(self.root),
            CVPS_API=f"http://127.0.0.1:{self.server.server_port}",
            CVPS_STATE_DIR=str(self.state_path.parent),
            CVPS_FAIL_N="2",
            CVPS_OK_N="3",
            NO_PROXY="127.0.0.1",
            no_proxy="127.0.0.1",
        )

    def run_cli(self, *arguments, expected_success=True):
        result = subprocess.run(
            ["/bin/bash", SCRIPT, *arguments], capture_output=True, text=True,
            env=self.env, timeout=15, check=False,
        )
        self.assertEqual(result.returncode == 0, expected_success, result.stderr or result.stdout)
        return result.stdout

    def state(self):
        return json.loads(self.state_path.read_text())

    def cycle(self, count=1):
        for _ in range(count):
            self.run_cli()
        return self.state()

    def test_probes_all_channels_concurrently_and_keeps_healthy_primary(self):
        self.server.probe_barrier = threading.Barrier(len(CHANNELS))
        state = self.cycle()
        self.assertEqual(set(self.server.probes), set(CHANNELS))
        self.assertEqual(state["selected"], GRPC)
        self.assertEqual(state["health"], "healthy")
        self.assertEqual(state["mode"], "auto")
        self.assertGreater(state["checked_at"], 0)
        for channel, delay in self.server.delays.items():
            with self.subTest(channel=channel):
                self.assertEqual(state["channels"][channel]["delay_ms"], delay)
                self.assertGreater(state["channels"][channel]["last_ok_at"], 0)
                self.assertEqual(state["channels"][channel]["failures"], 0)
                self.assertGreaterEqual(state["channels"][channel]["successes"], 1)
        visible = {key: value for key, value in state.items() if key != "outbox"}
        self.assertEqual(json.loads(self.run_cli("status")), visible)

    def test_two_consecutive_failures_switch_in_priority_order(self):
        self.cycle()
        self.server.delays[GRPC] = None
        state = self.cycle()
        self.assertEqual(state["selected"], GRPC)
        self.assertEqual(state["channels"][GRPC]["failures"], 1)
        self.assertIsNone(state["channels"][GRPC]["delay_ms"])
        self.assertGreater(state["channels"][GRPC]["last_ok_at"], 0)
        self.assertEqual(self.cycle()["selected"], REALITY)

        self.server.delays[REALITY] = None
        self.assertEqual(self.cycle()["selected"], REALITY)
        self.assertEqual(self.cycle()["selected"], HYSTERIA)
        self.assertEqual(self.server.switches, [REALITY, HYSTERIA])

    def test_returns_to_highest_priority_after_three_consecutive_successes(self):
        self.server.delays[GRPC] = self.server.delays[REALITY] = None
        self.assertEqual(self.cycle(2)["selected"], HYSTERIA)

        self.server.delays[REALITY] = 40
        self.assertEqual(self.cycle()["selected"], HYSTERIA)
        self.server.delays[REALITY] = None
        self.cycle()
        self.server.delays[REALITY] = 40
        self.assertEqual(self.cycle(2)["selected"], HYSTERIA)
        self.assertEqual(self.cycle()["selected"], REALITY)

        self.server.delays[GRPC] = 120
        self.assertEqual(self.cycle(2)["selected"], REALITY)
        self.assertEqual(self.cycle()["selected"], GRPC)

    def test_selector_order_drives_fallback_and_return(self):
        self.server.channels = (HYSTERIA, GRPC, REALITY)
        self.server.selected = HYSTERIA
        self.server.delays[HYSTERIA] = None
        self.assertEqual(self.cycle()["selected"], HYSTERIA)
        self.assertEqual(self.cycle()["selected"], GRPC)

        self.server.delays[HYSTERIA] = 300
        self.assertEqual(self.cycle(2)["selected"], GRPC)
        state = self.cycle()
        self.assertEqual(state["selected"], HYSTERIA)
        self.assertEqual(tuple(state["channels"]), self.server.channels)

    def test_manual_selection_accepts_a_new_tag_from_the_active_profile(self):
        channel = "extra transport+1"
        self.server.channels = (GRPC, channel)
        self.server.delays[channel] = 70
        self.cycle()
        self.run_cli("select", channel)
        self.assertEqual(self.cycle()["selected"], channel)
        self.assertEqual(self.state()["channels"][channel]["delay_ms"], 70)
        self.run_cli("select", REALITY, expected_success=False)
        self.assertEqual(self.state()["manual_target"], channel)

    def test_invalid_selector_responses_do_not_probe_or_switch(self):
        for changes in (
            {"type": "URLTest"},
            {"type": None},
            {"all": GRPC},
            {"all": [GRPC, GRPC]},
            {"all": [GRPC, 7]},
            {"all": [GRPC, ""]},
            {"all": [GRPC, "\n"]},
            {"all": []},
            {"now": REALITY, "all": [GRPC]},
        ):
            with self.subTest(changes=changes):
                self.server.selector_override = changes
                self.server.probes.clear()
                self.server.switches.clear()
                self.assertEqual(self.cycle()["health"], "engine_down")
                self.assertEqual(self.server.probes, [])
                self.assertEqual(self.server.switches, [])

    def test_wake_after_gap_resets_the_failure_streak(self):
        self.cycle()
        self.server.delays[GRPC] = None
        before_sleep = self.cycle()
        self.assertEqual(before_sleep["channels"][GRPC]["failures"], 1)
        before_sleep["checked_at"] -= 180
        self.state_path.write_text(json.dumps(before_sleep))

        after_wake = self.cycle()
        self.assertEqual(after_wake["channels"][GRPC]["failures"], 1)
        self.assertEqual(after_wake["selected"], GRPC)
        self.assertEqual(self.cycle()["selected"], REALITY)

    def test_all_channels_down_keeps_selection_and_is_distinct_from_engine_down(self):
        self.cycle()
        self.server.delays = dict.fromkeys(CHANNELS)
        state = self.cycle(2)
        self.assertEqual(state["health"], "all_down")
        self.assertEqual(state["selected"], GRPC)
        self.assertEqual(self.server.switches, [])
        self.assertTrue(all(state["channels"][tag]["failures"] >= 2 for tag in CHANNELS))

        self.server.engine_up = False
        self.assertEqual(self.cycle()["health"], "engine_down")
        self.assertEqual(self.server.switches, [])

    def test_manual_selection_survives_probe_cycles_until_auto_is_requested(self):
        self.cycle()
        self.run_cli("select", HYSTERIA)
        self.assertEqual(self.state()["mode"], "manual")
        self.server.delays[HYSTERIA] = None
        self.assertEqual(self.cycle(3)["selected"], HYSTERIA)
        self.assertEqual(self.server.switches, [HYSTERIA])

        self.run_cli("auto")
        self.assertEqual(self.state()["mode"], "auto")
        self.assertEqual(self.cycle(3)["selected"], GRPC)
        self.assertEqual(self.server.switches, [HYSTERIA, GRPC])

    def test_failed_manual_switch_keeps_auto_and_old_selection(self):
        self.cycle()
        self.server.reject_switch = True
        self.run_cli("select", REALITY, expected_success=False)
        self.assertEqual(self.state()["mode"], "auto")
        self.assertEqual(self.state()["selected"], GRPC)
        self.assertEqual(self.server.switches, [])

    def test_recovery_alert_identifies_unavailable_manual_channel(self):
        self.cycle()
        self.run_cli("select", HYSTERIA)
        self.server.delays = dict.fromkeys(CHANNELS)
        self.assertEqual(self.cycle(2)["health"], "all_down")
        self.server.delays[GRPC] = 100

        message = self.run_cli()

        self.assertIn(f"выбранный канал {HYSTERIA} недоступен", message)
        self.assertEqual(self.state()["selected"], HYSTERIA)

    def test_manual_channel_is_reapplied_after_engine_restart(self):
        self.cycle()
        self.run_cli("select", HYSTERIA)
        self.server.engine_up = False
        self.assertEqual(self.cycle()["health"], "engine_down")

        self.server.selected = GRPC
        self.server.engine_up = True
        state = self.cycle()
        self.assertEqual(state["mode"], "manual")
        self.assertEqual(state["selected"], HYSTERIA)
        self.assertEqual(self.server.switches, [HYSTERIA, HYSTERIA])

    def test_legacy_profile_remains_usable(self):
        self.server.channels = (GRPC, REALITY)
        self.server.delays[GRPC] = None
        state = self.cycle(2)
        self.assertEqual(set(state["channels"]), {GRPC, REALITY})
        self.assertEqual(state["selected"], REALITY)
        self.assertNotIn(HYSTERIA, self.server.probes)

    def test_failed_alert_is_queued_retried_and_delivered_once_per_transition(self):
        enabled = self.root / "notifier-online"
        delivered = self.root / "delivered"
        delivered.mkdir()
        notifier = self.root / "notify"
        notifier.write_text(
            '#!/bin/sh\n[ -f "$TEST_NOTIFY_ENABLED" ] || exit 1\n'
            'file=$(mktemp "$TEST_NOTIFY_DELIVERED/event.XXXXXX") || exit 1\n'
            'cat > "$file"\n'
        )
        notifier.chmod(0o700)
        self.env.update(
            CVPS_NOTIFY_COMMAND=str(notifier),
            TEST_NOTIFY_ENABLED=str(enabled),
            TEST_NOTIFY_DELIVERED=str(delivered),
        )
        self.cycle()
        self.server.delays = dict.fromkeys(CHANNELS)
        self.assertEqual(self.cycle(2)["pending_alerts"], 1)
        self.assertEqual(self.cycle(2)["pending_alerts"], 1)
        self.assertEqual(list(delivered.iterdir()), [])

        enabled.touch()
        self.assertEqual(self.cycle(2)["pending_alerts"], 0)
        messages = [path.read_text() for path in delivered.iterdir()]
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0].strip())

        self.server.delays = dict.fromkeys(CHANNELS, 100)
        self.assertEqual(self.cycle(3)["pending_alerts"], 0)
        messages_after_recovery = [path.read_text() for path in delivered.iterdir()]
        self.assertEqual(len(messages_after_recovery), 2)
        self.assertEqual(len(set(messages_after_recovery)), 2)


if __name__ == "__main__":
    unittest.main()
