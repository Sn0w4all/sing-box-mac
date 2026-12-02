"""Test live installer readiness without changing Mac services or network settings."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
JOBS = {"singbox", "pac", "monitor", "failover"}
AWG_JOB = "mihomo"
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
        if { [ "$FAKE_CASE" = port-collision ] && [ "$job" = singbox ]; } ||
           { [ "$FAKE_CASE" = mihomo-crashed ] && [ "$job" = mihomo ]; }; then
          if grep -q '^<?xml' "$3"; then state=waiting; fi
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
  nc) [ "$3" != 17920 ] || [ -f "$FAKE_JOBS/mihomo" ] ;;
  sleep) exit 0 ;;
  sing-box) [ "$1" = check ] ;;
  mihomo) [ "$1" = -t ] && [ "$2" = -d ] && [ "$4" = -f ] && [ -f "$5" ] ;;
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
        for name in ("launchctl", "sing-box", "mihomo", "curl", "nc", "sleep", "networksetup"):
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

    def install(self, case="healthy", selector=None, awg=False):
        arguments = [REPO / "scripts/install.sh", "--secrets", REPO / "secrets.env.example"]
        tags = ["vps-grpc", "vps-reality"]
        if awg:
            awg_profile = runpy.run_path(str(REPO / "tests/test_profiles.py"))["awg_profile"]
            profile = self.root / "from-kg.json"
            profile.write_text(json.dumps(awg_profile()))
            arguments.extend(("--mihomo-config", profile))
            tags.append("vps-amneziawg")
        if selector is None:
            selector = json.dumps({"type": "Selector", "now": "vps-grpc", "all": tags})
        return subprocess.run(
            arguments,
            env=dict(self.env, FAKE_CASE=case, FAKE_SELECTOR=selector), text=True,
            capture_output=True, timeout=15, check=False,
        )

    def assert_rolled_back(self, result, prior_jobs=("singbox",)):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Откат выполнен", output)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, set(prior_jobs))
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

    def test_mihomo_starts_only_when_explicitly_configured(self):
        result = self.install(awg=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, JOBS | {AWG_JOB})
        self.assertEqual((self.config / "mihomo.json").stat().st_mode & 0o777, 0o600)

    def test_mihomo_failure_restores_previous_profile_and_job_state(self):
        old_awg = {
            self.config / "mihomo.json": "previous AWG profile",
            self.launch_agents / "com.anton.claude-vps.mihomo.plist": "previous AWG job",
        }
        for file, content in old_awg.items():
            file.write_text(content)
        self.old_files.update(old_awg)
        (self.jobs / AWG_JOB).write_text("running\n")
        self.assert_rolled_back(self.install(case="mihomo-crashed", awg=True), ("singbox", AWG_JOB))

    def test_legacy_reinstall_removes_optional_mihomo_service(self):
        config = self.config / "mihomo.json"
        plist = self.launch_agents / "com.anton.claude-vps.mihomo.plist"
        config.write_text("previous AWG profile")
        plist.write_text("previous AWG job")
        (self.jobs / AWG_JOB).write_text("running\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, JOBS)
        self.assertFalse(config.exists())
        self.assertFalse(plist.exists())


if __name__ == "__main__":
    unittest.main()
