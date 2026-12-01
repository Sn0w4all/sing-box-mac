"""Test live installer readiness without changing Mac services or network settings."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
JOBS = {"singbox", "pac", "monitor", "failover"}
SHIM = r'''#!/bin/bash
case "${0##*/}" in
  launchctl)
    case "$1" in
      print)
        job="${2##*.}"
        [ -f "$FAKE_JOBS/$job" ] || exit 1
        printf '    state = %s\n' "$(cat "$FAKE_JOBS/$job")"
        ;;
      bootout) rm -f "$FAKE_JOBS/${2##*.}" ;;
      bootstrap)
        [ -f "$3" ] || exit 1
        job="${3%.plist}"; job="${job##*.}"
        state=running
        if [ "$FAKE_CASE" = port-collision ] && [ "$job" = singbox ] && grep -q '^<?xml' "$3"; then
          state=waiting
        fi
        printf '%s\n' "$state" > "$FAKE_JOBS/$job"
        ;;
      *) exit 1 ;;
    esac
    ;;
  curl)
    for argument; do url="$argument"; done
    case "$url" in
      http://127.0.0.1:7891/proxy.pac|http://127.0.0.1:7892/) exit 0 ;;
      http://127.0.0.1:9090/proxies/proxy) printf '%s\n' "$FAKE_SELECTOR" ;;
      *) exit 1 ;;
    esac
    ;;
  nc|sleep) exit 0 ;;
  sing-box) [ "$1" = check ] ;;
  networksetup)
    touch "$FAKE_JOBS/networksetup"
    exit 1
    ;;
  *) exit 1 ;;
esac
'''


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"
        self.config = self.home / ".config" / "claude-vps"
        self.launch_agents = self.home / "Library" / "LaunchAgents"
        self.jobs = self.root / "launchd-state"
        shims = self.root / "bin"
        for directory in (self.config / "pac", self.launch_agents, self.jobs, shims):
            directory.mkdir(parents=True)
        for name in ("launchctl", "sing-box", "curl", "nc", "sleep", "networksetup"):
            shim = shims / name
            shim.write_text(SHIM)
            shim.chmod(0o700)
        self.old_files = {
            self.config / "singbox.json": "previous profile",
            self.config / "pac" / "proxy.pac": "previous PAC",
            self.launch_agents / "com.anton.claude-vps.singbox.plist": "previous launch agent",
        }
        for file, content in self.old_files.items():
            file.write_text(content)
        (self.jobs / "singbox").write_text("running\n")
        self.env = dict(os.environ, HOME=str(self.home), FAKE_JOBS=str(self.jobs))
        self.env["PATH"] = f"{shims}:{os.environ['PATH']}"

    def install(self, case="healthy", selector=None):
        if selector is None:
            selector = '{"type":"Selector","now":"vps-grpc","all":["vps-grpc","vps-reality"]}'
        return subprocess.run(
            [REPO / "scripts/install.sh", "--secrets", REPO / "secrets.env.example", "--no-system-proxy"],
            env=dict(self.env, FAKE_CASE=case, FAKE_SELECTOR=selector), text=True,
            capture_output=True, timeout=15, check=False,
        )

    def assert_rolled_back(self, result):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Откат выполнен", output)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, {"singbox"})
        self.assertEqual((self.jobs / "singbox").read_text(), "running\n")
        for file, content in self.old_files.items():
            self.assertEqual(file.read_text(), content)
        self.assertFalse((self.config / "monitor.py").exists())

    def test_port_collision_with_a_crashed_service_rolls_back(self):
        self.assert_rolled_back(self.install(case="port-collision"))

    def test_unrelated_clash_selector_rolls_back(self):
        self.assert_rolled_back(self.install(
            selector='{"type":"Selector","now":"unrelated","all":["unrelated"]}',
        ))

    def test_expected_services_and_clash_selector_are_ready(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, JOBS)
        self.assertTrue((self.config / "monitor.py").is_file())


if __name__ == "__main__":
    unittest.main()
