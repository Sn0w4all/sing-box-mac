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

    def test_targets_desktop_bundles_and_the_native_cli(self):
        patterns = self.config["route"]["rules"][0]["process_path_regex"]
        paths = {
            "/Applications/ChatGPT.app/Contents/MacOS/ChatGPT": True,
            "/Applications/ChatGPT.app/Contents/Frameworks/Codex (Aperitif).app/Contents/MacOS/Codex (Aperitif)": True,
            "/Applications/Codex.app/Contents/Resources/codex": True,
            "/opt/homebrew/lib/node_modules/@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex": True,
            "/Applications/Grok Build.app/Contents/MacOS/Cursor": True,
            "/Applications/Grok Build.app/Contents/Frameworks/Cursor Helper.app/Contents/MacOS/Cursor Helper": True,
            "/Applications/Grok Build.app/Contents/Frameworks/Cursor Helper (Plugin).app/Contents/MacOS/Cursor Helper (Plugin)": True,
            "/Applications/Grok Build.app/Contents/Frameworks/Electron Framework.framework/Helpers/chrome_crashpad_handler": True,
            "/Applications/Cursor.app/Contents/MacOS/Cursor": True,
            "/Applications/Grok Build.app.backup/Contents/MacOS/Cursor": False,
            "/usr/bin/curl": False,
            "/usr/bin/ssh": False,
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


class NetworkObservationTest(unittest.TestCase):
    def test_signature_uses_physical_state_for_both_ip_versions(self):
        ipv4 = "  PrimaryInterface : en0\n  PrimaryService : wifi\n  Router : 192.0.2.1\n"
        ipv6 = "  PrimaryInterface : en0\n  Router : fe80::1\n"
        with mock.patch.object(TUN, "scutil_value", side_effect=(ipv4, ipv6)):
            signature = TUN.network_signature()
        self.assertEqual(signature.interface, "en0")
        self.assertEqual(signature.service, "wifi")
        self.assertEqual(signature.gateway, "192.0.2.1")
        self.assertEqual(signature.ipv6_gateway, "fe80::1")

    def test_signature_ignores_ipv6_gateway_on_vpn_interface(self):
        ipv4 = "  PrimaryInterface : en0\n  PrimaryService : wifi\n  Router : 192.0.2.1\n"
        ipv6 = "  PrimaryInterface : utun3\n  Router : fe80::1\n"
        with mock.patch.object(TUN, "scutil_value", side_effect=(ipv4, ipv6)):
            self.assertFalse(TUN.network_signature().ipv6_gateway)

    def exercise_watcher(self, snapshots, recover):
        process = mock.Mock(returncode=0)
        process.wait.side_effect = [
            TUN.subprocess.TimeoutExpired("sing-box", 5) for _ in snapshots
        ] + [0]
        baseline = TUN.NetworkSignature("en0", "wifi", "192.0.2.1", "")
        with (
            mock.patch.object(TUN, "network_signature", side_effect=snapshots),
            mock.patch("builtins.print") as output,
        ):
            result = TUN.watch_network(process, baseline, recover)
        return result, output

    def test_stable_change_is_observed_without_restarting_by_default(self):
        ethernet = TUN.NetworkSignature("en1", "ethernet", "192.0.2.2", "")
        result, output = self.exercise_watcher([ethernet, ethernet, ethernet], recover=False)
        self.assertFalse(result)
        self.assertEqual(output.call_count, 1)
        self.assertIn("en1", output.call_args.args[0])

    def test_recovery_waits_for_stable_physical_network_and_detects_ipv6(self):
        ethernet = TUN.NetworkSignature("en1", "ethernet", "192.0.2.2", "")
        wifi_v6 = TUN.NetworkSignature("en0", "wifi", "192.0.2.1", "fe80::1")
        result, output = self.exercise_watcher(
            [ethernet, None, None, wifi_v6, wifi_v6], recover=True,
        )
        self.assertTrue(result)
        self.assertEqual(output.call_count, 2)
        self.assertIn("IPv6", output.call_args.args[0])

    def test_transient_change_or_unavailable_state_does_not_restart(self):
        baseline = TUN.NetworkSignature("en0", "wifi", "192.0.2.1", "")
        ethernet = TUN.NetworkSignature("en1", "ethernet", "192.0.2.2", "")
        result, _ = self.exercise_watcher([ethernet, baseline, None, None], recover=True)
        self.assertFalse(result)

    def test_tun_identity_ignores_physical_and_unrelated_tun_interfaces(self):
        interfaces = (
            "en0: flags=8863<UP> mtu 1500\n\tinet 198.18.222.1 netmask 0xfffffffc\n"
            "utun2: flags=8051<UP> mtu 1400\n\tinet 192.0.2.2 netmask 0xfffffffc\n"
        )
        with mock.patch.object(TUN.subprocess, "check_output", return_value=interfaces):
            self.assertEqual(TUN.owned_tun_interface(), "")
        own = "utun7: flags=8051<UP> mtu 1400\n\tinet 198.18.222.1 netmask 0xfffffffc\n"
        with mock.patch.object(TUN.subprocess, "check_output", return_value=interfaces + own):
            self.assertEqual(TUN.owned_tun_interface(), "utun7")


class CodexTunTrialTest(unittest.TestCase):
    def test_always_renders_dual_stack_even_without_native_ipv6(self):
        probe = Path("/private/tmp/codex-probe")
        rendered = json.loads(TUN.render_config(probe, "en0", True))
        inbound, = rendered["inbounds"]
        self.assertEqual(inbound["address"], ["198.18.222.1/30", "fdfe:dcba:9876::1/126"])
        self.assertEqual(inbound["stack"], "gvisor")
        self.assertIn("::1/128", inbound["route_exclude_address"])
        self.assertEqual(rendered["outbounds"][1]["bind_interface"], "en0")
        self.assertNotIn("auto_detect_interface", rendered["route"])
        self.assertEqual(rendered["route"]["rules"][-1]["process_name"], [probe.name])

    def test_ipv6_routes_are_retained_when_available(self):
        rendered = json.loads(TUN.render_config(Path("/private/tmp/probe"), "en1", False))
        self.assertIn("fdfe:dcba:9876::1/126", rendered["inbounds"][0]["address"])
        self.assertEqual(rendered["outbounds"][1]["bind_interface"], "en1")
        self.assertEqual(rendered["log"]["level"], "warn")

    def test_both_tun_routes_are_checked_when_direct_fails(self):
        def egress(label, curl=TUN.CURL, proxy="", address=TUN.CONTROL_IP, family=4):
            if proxy or address == TUN.TARGET_IP:
                return TUN.KG_IP
            raise RuntimeError(f"{label}: timeout")

        with mock.patch.object(TUN, "public_ip", side_effect=egress) as public_ip:
            with self.assertRaisesRegex(RuntimeError, "Контрольный прямой маршрут: timeout"):
                TUN.verify_routes("/tmp/probe", TUN.ipaddress.IPv4Address("192.0.2.1"))
        public_ip.assert_any_call("Маршрут тестового процесса", "/tmp/probe", address=TUN.TARGET_IP, family=4)

    def test_scoped_ipv6_route_lookup_uses_explicit_family_and_interface(self):
        result = mock.Mock(returncode=0, stdout="  interface: en0\n")
        with mock.patch.object(TUN.subprocess, "run", return_value=result) as run:
            self.assertEqual(TUN.internet_interface(TUN.IPV6_CONTROL_IP, scope="en0"), "en0")
        self.assertEqual(run.call_args.args[0], [
            "/sbin/route", "-n", "get", "-inet6", "-ifscope", "en0", TUN.IPV6_CONTROL_IP,
        ])

    def test_ipv6_probe_rejects_direct_exit(self):
        direct_ipv4 = TUN.ipaddress.ip_address("192.0.2.1")
        direct_ipv6 = TUN.ipaddress.ip_address("2001:db8::1")

        def egress(label, curl=TUN.CURL, proxy="", address=TUN.CONTROL_IP, family=4):
            if proxy or address == TUN.TARGET_IP:
                return TUN.KG_IP
            return direct_ipv6 if family == 6 else direct_ipv4

        with mock.patch.object(TUN, "public_ip", side_effect=egress):
            with self.assertRaisesRegex(RuntimeError, "ChatGPT по IPv6: получен неожиданный IP"):
                TUN.verify_routes("/tmp/probe", direct_ipv4, direct_ipv6)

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

    def test_service_publishes_readiness_only_after_verification_and_cleans_up(self):
        baseline = TUN.NetworkSignature("en0", "wifi", "192.0.2.1", "")
        calls = []
        with (
            mock.patch.object(TUN.subprocess, "Popen"),
            mock.patch.object(TUN, "wait_for_tun"),
            mock.patch.object(TUN, "verify_routes", side_effect=lambda *_: calls.append("verify")),
            mock.patch.object(TUN, "watch_network", return_value=True) as watch,
            mock.patch.object(TUN, "stop", side_effect=lambda *_: calls.append("stop")),
            mock.patch("builtins.print", side_effect=lambda line, **_: calls.append(line)),
        ):
            TUN.run_tun("{}", "/tmp/probe", TUN.KG_IP, None,
                        service=True, baseline=baseline, recover_network=True)
        watch.assert_called_once()
        self.assertEqual(calls[0], "verify")
        self.assertTrue(any(line.startswith("Codex TUN ready pid=") for line in calls[1:]))
        self.assertIn("stop", calls[-2:])

    def test_check_uses_explicit_staged_binary_for_all_profiles(self):
        binary = "/private/tmp/staged/sing-box"
        with (
            mock.patch.object(TUN.sys, "argv", ["codex-tun.py", "check", "--sing-box", binary]),
            mock.patch.object(TUN, "check_config") as check,
            mock.patch.object(TUN.signal, "signal"),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(TUN.main(), 0)
        self.assertEqual(check.call_count, 2)
        self.assertTrue(all(call.args[1] == binary for call in check.call_args_list))


if __name__ == "__main__":
    unittest.main()
