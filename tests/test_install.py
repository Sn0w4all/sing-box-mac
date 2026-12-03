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
        if [ "$job" = singbox ]; then
          grep -q '^<?xml' "$3" && touch "$FAKE_DATA/new" || rm -f "$FAKE_DATA/new"
          rm -f "$FAKE_DATA/selected"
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
      http://127.0.0.1:9090/proxies/proxy)
        if [ "$1" = '-q' ] && [ "$2" = '-X' ]; then
          printf '%s' "$5" | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])' > "$FAKE_DATA/selected"
        elif [ -f "$FAKE_DATA/selected" ]; then
          printf '%s' "$FAKE_SELECTOR" | python3 -c 'import json,sys; print(json.dumps({**json.load(sys.stdin), "now":sys.argv[1]}))' "$(cat "$FAKE_DATA/selected")"
        else
          printf '%s\n' "$FAKE_SELECTOR"
        fi
        ;;
      https://api.ipify.org|https://1.0.0.1/cdn-cgi/trace)
        ip=192.0.2.10
        if [ -f "$FAKE_DATA/new" ]; then
          case "$FAKE_CASE" in
            no-egress) exit 28 ;;
            wrong-ip) ip=192.0.2.11 ;;
            reserve)
              [ -f "$FAKE_DATA/selected" ] && [ "$(cat "$FAKE_DATA/selected")" = vps-reality ] || exit 28
              ;;
          esac
        fi
        if [ "$url" = https://api.ipify.org ]; then printf '%s\n' "$ip"; else printf 'ip=%s\n' "$ip"; fi
        ;;
      *) exit 1 ;;
    esac
    ;;
  nc) [ "$3" != 17920 ] || [ -f "$FAKE_JOBS/mihomo" ] ;;
  pgrep)
    [ "$FAKE_CASE" != process-list-denied ] || exit 3
    exit 1
    ;;
  sleep) exit 0 ;;
  sing-box) [ "$1" = check ] ;;
  mihomo) [ "$1" = -t ] && [ "$2" = -d ] && [ "$4" = -f ] && [ -f "$5" ] ;;
  networksetup)
    case "$1" in
      -getautoproxyurl) printf 'URL: https://old.example/pac\nEnabled: No\n' ;;
      -setautoproxyurl)
        printf '%s\n' "$3" > "$FAKE_DATA/pac-url"
        if [ "$FAKE_CASE" = pac-interrupted ] && [ "$3" = http://127.0.0.1:7891/proxy.pac ]; then
          kill -TERM "$PPID"
        fi
        ;;
      -setautoproxystate)
        [ "$3" != on ] || exit 1
        printf '%s\n' "$3" > "$FAKE_DATA/pac-state"
        ;;
      *) exit 1 ;;
    esac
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
        for name in ("launchctl", "sing-box", "mihomo", "curl", "nc", "pgrep", "sleep", "networksetup"):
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
        self.env = dict(os.environ, HOME=str(self.home), FAKE_JOBS=str(self.jobs), FAKE_DATA=str(self.root))
        self.env.pop("CVPS_EXPECTED_EXIT_IP", None)
        self.env["PATH"] = f"{shims}:{os.environ['PATH']}"

    def install(self, case="healthy", selector=None, awg=False, options=()):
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
            [*arguments, *options],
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

    def test_outbound_failure_rolls_back_despite_ready_local_services(self):
        self.assert_rolled_back(self.install(case="no-egress"))

    def test_unexpected_egress_ip_rolls_back(self):
        self.assert_rolled_back(self.install(
            case="wrong-ip", options=("--expected-exit-ip", "192.0.2.10"),
        ))

    def test_auto_can_accept_a_working_reserve(self):
        result = self.install(case="reserve")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "selected").read_text().strip(), "vps-reality")

    def test_manual_channel_does_not_switch_to_a_working_reserve(self):
        state = self.config / "failover" / "state.json"
        state.parent.mkdir()
        pinned = {"mode": "manual", "manual_target": "vps-grpc"}
        state.write_text(json.dumps(pinned))
        self.assert_rolled_back(self.install(case="reserve"))
        self.assertEqual(json.loads(state.read_text()), pinned)

    def test_pac_failure_restores_only_pac_and_reports_partial_success(self):
        result = self.install(options=("--system-proxy",))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Частичный результат", result.stderr)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, JOBS)
        self.assertEqual((self.root / "pac-url").read_text().strip(), "https://old.example/pac")
        self.assertEqual((self.root / "pac-state").read_text().strip(), "off")

    def test_pac_interruption_restores_option_only(self):
        result = self.install(case="pac-interrupted", options=("--system-proxy",))
        self.assertEqual(result.returncode, 143, result.stdout + result.stderr)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, JOBS)
        self.assertEqual((self.root / "pac-url").read_text().strip(), "https://old.example/pac")
        self.assertEqual((self.root / "pac-state").read_text().strip(), "off")

    def test_unknown_thunderbird_state_stops_before_core_restart(self):
        profile = self.root / "thunderbird"
        profile.mkdir()
        result = self.install(case="process-list-denied", options=("--thunderbird", str(profile)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Не удалось определить состояние Thunderbird", result.stderr)
        self.assertEqual({job.name for job in self.jobs.iterdir()}, {"singbox"})
        self.assertEqual((self.config / "singbox.json").read_text(), "previous profile")

    def test_thunderbird_keeps_private_backup_of_existing_settings(self):
        profile = self.root / "thunderbird profile"
        profile.mkdir()
        user_js = profile / "user.js"
        user_js.write_text("previous Thunderbird preferences")
        result = self.install(options=("--thunderbird", str(profile)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(user_js.read_text(), (REPO / "thunderbird/user.js").read_text())
        backup, = profile.glob("user.js.bak-*")
        self.assertEqual(backup.read_text(), "previous Thunderbird preferences")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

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
