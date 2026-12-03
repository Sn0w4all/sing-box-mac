"""Render optional transport profiles without starting anything."""

import base64
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
LEGACY_TAGS = ["vps-grpc", "vps-reality"]
SIX_TAGS = LEGACY_TAGS + [
    "vps-hysteria2", "vps-amneziawg", "vps-tailscale", "vps-hysteria2-gecko",
]
GECKO = """\
GECKO_SERVER=gecko.example.invalid
GECKO_PORT=5443
GECKO_PASSWORD=synthetic-gecko
GECKO_OBFS_PASSWORD=synthetic-obfs
GECKO_SERVER_NAME=gecko.example.invalid
"""
SALAMANDER = """\
HYSTERIA2_PORT=39876
HYSTERIA2_SNI=example.invalid
HYSTERIA2_PASSWORD=synthetic-salamander
HYSTERIA2_OBFS_PASSWORD=synthetic-obfs
"""
TAILSCALE = """\
TAILSCALE_EXIT_NODE=100.64.0.2
TAILSCALE_AUTH_KEY=tskey-auth-synthetic-test
TAILSCALE_CONTROL_URL=https://tailnet.example.invalid
"""


def awg_profile():
    key = base64.b64encode(bytes(range(32))).decode()
    return {
        "socks-port": 17920, "allow-lan": False, "bind-address": "127.0.0.1", "mode": "rule",
        "tun": {"enable": False}, "dns": {"enable": False}, "log-level": "warning",
        "proxies": [{
            "name": "kg-awg", "type": "wireguard", "server": "192.0.2.2", "port": 51820,
            "ip": "10.22.1.2", "private-key": key, "public-key": key, "udp": True,
            "allowed-ips": ["0.0.0.0/0"],
            "remote-dns-resolve": True, "dns": ["1.1.1.1", "8.8.8.8"],
            "amnezia-wg-option": {"jc": 4, "jmin": 50, "jmax": 100, "s1": 1, "s2": 2},
        }],
        "rules": ["MATCH,kg-awg"],
    }


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.secrets = self.root / "secrets.env"
        self.awg = self.root / "from-kg.json"
        self.output = self.root / "output"
        settings = (REPO / "secrets.env.example").read_text()
        self.base = (
            settings.replace("REALITY_PUBLIC_KEY=changeme", "REALITY_PUBLIC_KEY=" + "A" * 43)
            .replace("REALITY_SHORT_ID=changeme", "REALITY_SHORT_ID=0123abcd")
        )

    def render(self, more="", awg=None):
        self.secrets.write_text(self.base + "\n" + more)
        arguments = [REPO / "scripts/install.sh", "--secrets", self.secrets, "--render-only", self.output]
        if awg is not None:
            self.awg.write_text(json.dumps(awg))
            arguments.extend(("--mihomo-config", self.awg))
        return subprocess.run(arguments, capture_output=True, text=True, timeout=10, check=False)

    def rendered_config(self):
        return json.loads((self.output / "config" / "singbox.json").read_text())

    def test_old_three_and_two_channel_profiles_render_unchanged(self):
        for extras, tags in (("", LEGACY_TAGS), (SALAMANDER, SIX_TAGS[:3])):
            with self.subTest(tags=tags):
                result = self.render(extras)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = self.rendered_config()
                self.assertEqual(profile["outbounds"][0]["outbounds"], tags)
                self.assertNotIn("endpoints", profile)
                self.assertFalse((self.output / "LaunchAgents" / "com.anton.claude-vps.mihomo.plist").exists())

    def test_full_profile_is_app_only_and_optional_secrets_are_private(self):
        result = self.render(SALAMANDER + GECKO + TAILSCALE, awg=awg_profile())
        self.assertEqual(result.returncode, 0, result.stderr)
        profile = self.rendered_config()
        outbounds = {entry["tag"]: entry for entry in profile["outbounds"]}
        self.assertEqual(outbounds["proxy"]["outbounds"], SIX_TAGS)
        self.assertEqual(outbounds["vps-amneziawg"]["server"], "127.0.0.1")
        self.assertEqual(outbounds["vps-amneziawg"]["server_port"], 17920)
        self.assertEqual(outbounds["vps-hysteria2-gecko"]["obfs"]["type"], "gecko")
        self.assertNotIn("insecure", outbounds["vps-hysteria2-gecko"]["tls"])
        self.assertEqual(profile["inbounds"][0]["type"], "mixed")
        endpoint = profile["endpoints"][0]
        self.assertEqual(endpoint["tag"], "vps-tailscale")
        self.assertEqual(endpoint["exit_node"], "100.64.0.2")
        self.assertFalse(endpoint["system_interface"])
        self.assertEqual(Path(endpoint["state_directory"]), self.output / "config" / "tailscale")
        self.assertEqual(Path(endpoint["taildrop_directory"]), self.output / "config" / "tailscale" / "Taildrop")
        mihomo = self.output / "config" / "mihomo.json"
        self.assertEqual(mihomo.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.output / "LaunchAgents" / "com.anton.claude-vps.mihomo.plist").is_file())
        self.assertEqual(json.loads(mihomo.read_text()), awg_profile())

    @unittest.skipUnless(shutil.which("sing-box"), "sing-box binary unavailable")
    def test_six_channel_profile_passes_sing_box_check(self):
        rendered = self.render(SALAMANDER + GECKO + TAILSCALE, awg=awg_profile())
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        checked = subprocess.run(
            ["sing-box", "check", "-c", self.output / "config" / "singbox.json"],
            env=dict(os.environ, HOME=str(self.root)), cwd=self.root, capture_output=True,
            text=True, timeout=10, check=False,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_export_retains_gecko_and_tailscale_secrets(self):
        result = self.render(GECKO + TAILSCALE)
        self.assertEqual(result.returncode, 0, result.stderr)
        home = self.root / "home"
        fake_config = home / ".config" / "claude-vps"
        fake_config.mkdir(parents=True)
        shutil.copyfile(self.output / "config" / "singbox.json", fake_config / "singbox.json")
        exported = self.root / "exported.env"
        result = subprocess.run(
            [REPO / "scripts/export-secrets.sh", exported], env=dict(os.environ, HOME=str(home)),
            capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        exported_profile = self.root / "round-trip.json"
        result = subprocess.run(
            ["python3", "-I", REPO / "scripts/render.py", "json",
             REPO / "config/singbox.json.template", exported_profile, exported,
             f"TAILSCALE_STATE_DIR={self.output / 'config' / 'tailscale'}"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(exported_profile.read_text()), self.rendered_config())
        self.assertEqual(exported.stat().st_mode & 0o777, 0o600)

    def test_tailscale_login_can_use_existing_state_without_auth_key(self):
        result = self.render("TAILSCALE_EXIT_NODE=kg-exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        endpoint = self.rendered_config()["endpoints"][0]
        self.assertNotIn("auth_key", endpoint)
        self.assertNotIn("control_url", endpoint)

    def test_partial_optional_credentials_fail_without_leaking_their_values(self):
        for value, missing in (
            ("GECKO_PASSWORD=do-not-print\n", "GECKO_SERVER"),
            ("TAILSCALE_AUTH_KEY=do-not-print\n", "TAILSCALE_EXIT_NODE"),
        ):
            with self.subTest(missing=missing):
                result = self.render(value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(missing, result.stderr)
                self.assertNotIn("do-not-print", result.stderr)

    def test_mihomo_rejects_global_settings_or_non_awg_routing(self):
        for key, value in (
            ("tun", {"enable": True}), ("dns", {"enable": True}),
            ("allow-lan", True), ("bind-address", "0.0.0.0"),
            ("external-controller", "0.0.0.0:9090"), ("rules", ["MATCH,DIRECT"]),
        ):
            with self.subTest(key=key):
                result = self.render(awg={**awg_profile(), key: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Mihomo", result.stderr)
                self.assertFalse((self.output / "config" / "mihomo.json").exists())

    def test_mihomo_rejects_unsafe_wireguard_resolvers(self):
        for change in ({"remote-dns-resolve": False}, {"dns": ["not-an-ip"]}):
            with self.subTest(change=change):
                profile = awg_profile()
                profile["proxies"][0].update(change)
                result = self.render(awg=profile)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Mihomo", result.stderr)


class SelectorStub:
    def __init__(self):
        self.current_tag = "vps-grpc"
        self.delays = dict.fromkeys(SIX_TAGS, 12)

    def current(self):
        return self.current_tag, SIX_TAGS

    def check(self, _names):
        return self.delays

    def select(self, target):
        self.current_tag = target
        return True


class IntegratedPolicyTest(unittest.TestCase):
    def test_optional_channels_reach_selector_telegram_and_monitor(self):
        policy = runpy.run_path(str(REPO / "scripts/failover.py"))
        dashboard = runpy.run_path(str(REPO / "scripts/monitor.py"))["render_dashboard"]
        selector = SelectorStub()
        state = {
            "mode": "auto", "manual_target": None, "checked_at": None, "selected": "vps-grpc",
            "health": "healthy", "channels": {},
        }
        now = 1_800_000_000
        for old, new in zip(SIX_TAGS, SIX_TAGS[1:]):
            selector.delays[old] = None
            earlier = policy["cycle"](selector, state, 2, 3, now)
            state = policy["cycle"](selector, earlier, 2, 3, now + 30)
            now += 60
            self.assertEqual(earlier["selected"], old)
            self.assertEqual(state["selected"], new)
            self.assertEqual(list(state["channels"]), SIX_TAGS)
            self.assertIn(f"{old} -> {new}", policy["transition"](earlier, state))
        panel = dashboard(state, now)
        for name in ("AmneziaWG", "Tailscale", "Hysteria2 Gecko"):
            self.assertIn(name, panel)


if __name__ == "__main__":
    unittest.main()
