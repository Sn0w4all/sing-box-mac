import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
JOBS = ("singbox", "pac", "monitor", "failover")
SHIM = r'''
import json
import os
import sys
from pathlib import Path

command, *args = sys.argv
command = Path(command).name
state = Path(os.environ["TEST_STATE"])
with (state / "calls").open("a") as log:
    log.write(" ".join([command, *args]) + "\n")

def fail(name):
    return (state / name).exists()

if command == "launchctl":
    job = args[-1].removesuffix(".plist").rsplit(".", 1)[-1]
    loaded = state / f"loaded-{job}"
    if args[0] == "print":
        if loaded.exists():
            print("    state = running")
        raise SystemExit(not loaded.exists())
    if args[0] == "bootstrap" and not fail(f"fail-bootstrap-{job}"):
        loaded.touch()
        raise SystemExit(0)
    if args[0] == "bootout" and loaded.exists() and not fail(f"fail-bootout-{job}"):
        loaded.unlink()
        raise SystemExit(0)
    raise SystemExit(1)
if command == "networksetup":
    if args[0] == "-getautoproxyurl":
        print("URL: http://127.0.0.1:7891/proxy.pac")
        print("Enabled: " + ("Yes" if fail("pac-enabled") else "No"))
    elif not fail("fail-pac"):
        (state / "pac-enabled").unlink(missing_ok=True)
    else:
        raise SystemExit(1)
if command == "pgrep":
    if fail("pgrep-denied"):
        raise SystemExit(3)
    raise SystemExit(not fail("thunderbird"))
if command == "osascript" and not fail("leave-thunderbird-open"):
    (state / "thunderbird").unlink()
if command == "ifconfig" and fail("manual-tun"):
    print("inet 198.18.222.1 netmask 0xfffffffc")
if command == "python3":
    if "check-egress.py" in args[1]:
        action = args[2]
        if action == "snapshot":
            source = Path(args[3])
            state_data = json.loads(source.read_text()) if source.exists() else {}
            print(json.dumps({"manual": state_data.get("manual_target")}))
        elif action == "accept":
            snapshot = json.load(sys.stdin)
            (state / "accepted").write_text(str(snapshot["manual"]))
        raise SystemExit((action in ("probe", "accept") and fail("fail-egress"))
                         or (action == "probe" and fail("default-down")))
    os.execv(os.environ["REAL_PYTHON"], [os.environ["REAL_PYTHON"], *args])
'''


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir()
        self.home = self.root / "home"
        self.settings = self.home / ".claude" / "settings.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text('{"env":{"OTHER":"keep"}}\n')
        self.agents = self.home / "Library" / "LaunchAgents"
        self.agents.mkdir(parents=True)
        for name in JOBS:
            (self.agents / f"com.anton.claude-vps.{name}.plist").touch()
        shims = self.root / "bin"
        shims.mkdir()
        for name in ("launchctl", "networksetup", "pgrep", "osascript", "ifconfig", "nc", "sleep", "python3"):
            path = shims / name
            path.write_text(f"#!{sys.executable}\n{SHIM}")
            path.chmod(0o700)
        self.env = dict(os.environ, HOME=str(self.home), TEST_STATE=str(self.state),
                        REAL_PYTHON=sys.executable, PATH=f"{shims}:{os.environ['PATH']}")

    def run_action(self, action):
        return subprocess.run(
            ["zsh", "-fc", 'source "$1"; "claude-vps-$2"', "lifecycle-test",
             REPO / "shell" / "claude-vps.zsh", action],
            env=self.env, capture_output=True, text=True, timeout=15,
        )

    def mark(self, *names):
        for name in names:
            (self.state / name).touch()

    def loaded(self):
        return {path.name.removeprefix("loaded-") for path in self.state.glob("loaded-*")}

    def calls(self):
        return (self.state / "calls").read_text().splitlines()

    def test_on_is_idempotent_and_preserves_other_settings(self):
        self.mark("loaded-singbox")
        self.assertEqual(self.run_action("on").returncode, 0)
        self.assertEqual(self.run_action("on").returncode, 0)
        self.assertEqual(self.loaded(), set(JOBS))
        calls = self.calls()
        self.assertEqual(sum("launchctl bootstrap" in line for line in calls), 3)
        self.assertFalse(any(line.startswith("networksetup") for line in calls))
        env = json.loads(self.settings.read_text())["env"]
        self.assertEqual(env["OTHER"], "keep")
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:7890")

    def test_on_rolls_back_only_new_jobs_on_bootstrap_or_egress_failure(self):
        self.mark("loaded-singbox", "fail-bootstrap-monitor")
        first = self.run_action("on")
        self.assertNotEqual(first.returncode, 0)
        self.assertIn("monitor", first.stderr)
        self.assertEqual(self.loaded(), {"singbox"})
        (self.state / "fail-bootstrap-monitor").unlink()
        self.mark("fail-egress")
        self.assertNotEqual(self.run_action("on").returncode, 0)
        self.assertEqual(self.loaded(), {"singbox"})
        self.assertEqual(json.loads(self.settings.read_text()), {"env": {"OTHER": "keep"}})

    def test_on_accepts_reserve_before_starting_failover_and_preserves_manual_mode(self):
        self.mark("default-down")
        state_file = self.home / ".config/claude-vps/failover/state.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_text('{"mode":"manual","manual_target":"vps-hysteria2"}')
        result = self.run_action("on")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.state / "accepted").read_text(), "vps-hysteria2")
        self.assertEqual(json.loads(state_file.read_text())["mode"], "manual")
        calls = self.calls()
        accept = next(i for i, line in enumerate(calls) if "check-egress.py accept" in line)
        watcher = next(i for i, line in enumerate(calls)
                       if "launchctl bootstrap" in line and "failover.plist" in line)
        self.assertLess(accept, watcher)

    def test_off_waits_for_thunderbird_and_honors_active_tun(self):
        self.mark("loaded-singbox", "thunderbird", "pac-enabled", "manual-tun")
        result = self.run_action("off")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TUN", result.stderr)
        (self.state / "manual-tun").unlink()
        self.mark("leave-thunderbird-open")
        result = self.run_action("off")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Thunderbird", result.stderr)
        self.assertEqual(self.loaded(), {"singbox"})
        self.assertTrue((self.state / "pac-enabled").exists())
        calls = self.calls()
        self.assertFalse(any("launchctl bootout" in line or "-setautoproxystate" in line for line in calls))

    def test_off_reports_errors_and_retry_finishes(self):
        self.mark(*(f"loaded-{job}" for job in JOBS), "pac-enabled", "fail-bootout-singbox", "thunderbird")
        self.settings.write_text('{"env":{"HTTPS_PROXY":"http://127.0.0.1:7890","OTHER":"keep"}}')
        result = self.run_action("off")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("singbox", result.stderr)
        self.assertNotIn("ВЫКЛ.", result.stdout)
        self.assertIn("HTTPS_PROXY", json.loads(self.settings.read_text())["env"])
        (self.state / "fail-bootout-singbox").unlink()
        self.assertEqual(self.run_action("off").returncode, 0)
        self.assertEqual(self.run_action("off").returncode, 0)
        self.assertEqual(json.loads(self.settings.read_text()), {"env": {"OTHER": "keep"}})
        self.assertFalse(self.loaded())
        calls = self.calls()
        quit_index = next(i for i, line in enumerate(calls) if line.startswith("osascript "))
        bootout_index = next(i for i, line in enumerate(calls) if "launchctl bootout" in line)
        self.assertLess(quit_index, bootout_index)
        self.assertEqual(sum("-setautoproxystate" in line for line in calls), 1)

    def test_off_refuses_to_stop_proxy_when_process_listing_fails(self):
        self.mark("pgrep-denied", "loaded-singbox", "pac-enabled")
        result = self.run_action("off")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Thunderbird", result.stderr)
        self.assertEqual(self.loaded(), {"singbox"})
        self.assertTrue((self.state / "pac-enabled").exists())


if __name__ == "__main__":
    unittest.main()
