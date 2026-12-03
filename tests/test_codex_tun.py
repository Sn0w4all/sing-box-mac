import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("codex_tun", ROOT / "scripts/codex-tun.py")
TUN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TUN)


class CodexTunConfigTest(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / "config/codex-tun.json").read_text())

    def test_targets_desktop_helpers_and_the_native_cli_only(self):
        patterns = self.config["route"]["rules"][0]["process_path_regex"]
        paths = {
            "/Applications/ChatGPT.app/Contents/MacOS/ChatGPT": True,
            "/Applications/ChatGPT.app/Contents/Frameworks/Codex (Aperitif).app/Contents/MacOS/Codex (Aperitif)": True,
            "/Applications/Codex.app/Contents/Resources/codex": True,
            "/opt/homebrew/lib/node_modules/@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex": True,
            "/Applications/Comet.app/Contents/MacOS/Comet": False,
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome": False,
            "/opt/homebrew/Cellar/node/26.0.0/bin/node": False,
            "/opt/homebrew/bin/sing-box": False,
            "/Applications/ChatGPT.app.backup/Contents/MacOS/ChatGPT": False,
        }
        for path, expected in paths.items():
            with self.subTest(path=path):
                self.assertEqual(any(re.search(pattern, path) for pattern in patterns), expected)

    def test_matched_flows_have_one_proxy_and_unmatched_flows_go_direct(self):
        route = self.config["route"]
        outbounds = {item["tag"]: item for item in self.config["outbounds"]}
        self.assertEqual(route["final"], "direct")
        self.assertEqual(len(route["rules"]), 1)
        self.assertEqual(route["rules"][0]["action"], "route")
        self.assertEqual(outbounds[route["rules"][0]["outbound"]], {
            "type": "socks", "tag": "kg", "server": "127.0.0.1",
            "server_port": 7890, "version": "5", "bind_interface": "lo0",
        })
        self.assertTrue(route["auto_detect_interface"])

    def test_tun_keeps_system_dns_and_loopback(self):
        inbound, = self.config["inbounds"]
        self.assertEqual(inbound["type"], "tun")
        self.assertTrue(inbound["auto_route"])
        self.assertEqual(inbound["dns_mode"], "disabled")
        self.assertTrue(any(":" in address for address in inbound["address"]))
        self.assertIn("127.0.0.0/8", inbound["route_exclude_address"])
        self.assertIn("::1/128", inbound["route_exclude_address"])


class CodexTunTrialTest(unittest.TestCase):
    def test_no_ipv6_routes_without_native_ipv6(self):
        probe = Path("/private/tmp/codex-probe")
        rendered = json.loads(TUN.render_config(probe, "en0", False, True))
        inbound, = rendered["inbounds"]
        self.assertEqual(inbound["address"], ["198.18.222.1/30"])
        self.assertEqual(inbound["stack"], "gvisor")
        self.assertTrue(all(":" not in prefix for prefix in inbound["route_exclude_address"]))
        self.assertEqual(rendered["outbounds"][1]["bind_interface"], "en0")
        self.assertNotIn("auto_detect_interface", rendered["route"])
        self.assertEqual(rendered["route"]["rules"][-1]["process_name"], [probe.name])

    def test_ipv6_routes_are_retained_when_available(self):
        rendered = json.loads(TUN.render_config(Path("/private/tmp/probe"), "en1", True, False))
        self.assertIn("fdfe:dcba:9876::1/126", rendered["inbounds"][0]["address"])
        self.assertEqual(rendered["outbounds"][1]["bind_interface"], "en1")
        self.assertEqual(rendered["log"]["level"], "warn")

    def test_both_tun_routes_are_checked_when_direct_fails(self):
        def egress(label, curl=TUN.CURL, proxy="", address=TUN.CONTROL_IP):
            if proxy or address == TUN.TARGET_IP:
                return TUN.KG_IP
            raise RuntimeError(f"{label}: timeout")

        with mock.patch.object(TUN, "public_ip", side_effect=egress) as public_ip:
            with self.assertRaisesRegex(RuntimeError, "Контрольный прямой маршрут: timeout"):
                TUN.verify_routes("/tmp/probe", TUN.ipaddress.IPv4Address("192.0.2.1"))
        public_ip.assert_any_call("Маршрут тестового процесса", "/tmp/probe", address=TUN.TARGET_IP)

    def test_trial_diagnostic_handles_colored_connection_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.log"
            path.write_text(
                "INFO [\x1b[35m42\x1b[0m 0ms] inbound/tun[codex-tun]: "
                "inbound connection to 1.1.1.1:443\n"
                "INFO [\x1b[35m42\x1b[0m 2ms] outbound/socks[kg]: "
                "outbound connection to 1.1.1.1:443\n"
            )
            with mock.patch("builtins.print") as print_line:
                TUN.trial_diagnostic(path)
        self.assertIn("SOCKS KG", print_line.call_args_list[0].args[0])

    def test_failed_egress_verification_stops_child(self):
        with (
            mock.patch.object(TUN.subprocess, "Popen") as spawn,
            mock.patch.object(TUN, "wait_for_tun"),
            mock.patch.object(TUN, "verify_routes", side_effect=RuntimeError("wrong exit")),
            mock.patch.object(TUN, "stop") as stop,
            mock.patch("builtins.print"),
        ):
            with self.assertRaisesRegex(RuntimeError, "wrong exit"):
                TUN.run_tun("{}", "/tmp/probe", TUN.KG_IP, 1)
            stop.assert_called_once_with(spawn.return_value)

    def test_trial_timeout_stops_child(self):
        with (
            mock.patch.object(TUN.subprocess, "Popen") as spawn,
            mock.patch.object(TUN, "wait_for_tun"),
            mock.patch.object(TUN, "verify_routes"),
            mock.patch.object(TUN, "stop") as stop,
            mock.patch("builtins.print"),
        ):
            process = spawn.return_value
            process.wait.side_effect = TUN.subprocess.TimeoutExpired("sing-box", 1)
            TUN.run_tun("{}", "/tmp/probe", TUN.KG_IP, 1)
            process.wait.assert_called_once_with(timeout=1)
            stop.assert_called_once_with(process)


if __name__ == "__main__":
    unittest.main()
