"""Test the TUN filesystem transaction without sudo or live launchd."""
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/install-codex-tun.sh"
HARNESS = r'''
source "$1"
target="$2/TUN"
plist="$2/service.plist"
support="$2"
mkdir -p "$target"
echo previous > "$target/identity"
echo old > "$plist"
scenario="$3"
if [[ "$scenario" != inactive ]]; then touch "$2/loaded"; fi
mode=update
loaded() { [[ -e "$support/loaded" ]]; }
disabled_state() { echo no; }
set_disabled() { return 0; }
stop_service() { rm -f "$support/loaded"; }
wait_for_tun_down() { return 0; }
prepare_candidate() {
  mkdir -p "$stage/new/files"
  echo candidate > "$stage/new/files/identity"
  echo updated > "$stage/new/launchd.plist"
}
probe_proxy() { return 0; }
mv() {
  /bin/mv "$@" || return 1
  if [[ "$scenario" == interrupted && "$1" == "$stage/new/files" ]]; then
    kill -TERM "$$"
  fi
}
start_service() {
  touch "$support/loaded"
  [[ "$(cat "$target/identity")" == previous || "$scenario" == success ]]
}
run_transaction
'''


READINESS_HARNESS = r'''
source "$1"
target="$2"
plist="$2/fake.plist"
log="$target/service.log"
echo 'Codex TUN ready pid=101' > "$log"
set_disabled() { return 0; }
sleep() { return 0; }
launchctl() {
  if [[ "$1" == bootstrap && "$3" == "$plist" ]]; then
    if [[ "$scenario" == fresh ]]; then echo 'Codex TUN ready pid=101' >> "$log"; fi
  elif [[ "$1" == print && "$2" == "$job" ]]; then
    echo 'pid = 101'
  else
    return 1
  fi
}
scenario="$3"
start_service no pid
'''


class TunUpdateTest(unittest.TestCase):
    def run_update(self, scenario):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.run(
                ["/bin/bash", "-c", HARNESS, "test", SCRIPT, root, scenario],
                capture_output=True, text=True, check=False,
            )
            return (
                result,
                (root / "TUN/identity").read_text().strip(),
                (root / "service.plist").read_text().strip(),
                (root / "loaded").exists(),
                len(list(root.glob("CodexTUN-backup.*"))),
            )

    def test_candidate_files_remain_private_after_promotion(self):
        command = r"""
            source "$1"
            umask 077
            stage="$2"
            mode=install
            new_readiness=pid
            install() {
                local destination="${@: -1}"
                if [[ "$1" == -d ]]; then
                    mkdir -p -m 0755 "$destination"
                else
                    touch "$destination"
                fi
            }
            check_candidate() { return 0; }
            prepare_candidate
        """
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["/bin/bash", "-c", command, "test", SCRIPT, directory], check=True)
            installed = Path(directory) / "new/files"
            self.assertEqual(installed.stat().st_mode & 0o777, 0o700)

    def test_success_retains_previous_snapshot(self):
        result, installed, plist, loaded, backups = self.run_update("success")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((installed, plist, loaded, backups), ("candidate", "updated", True, 1))

    def test_failed_launch_restores_previous_tree_and_loaded_state(self):
        result, installed, plist, loaded, backups = self.run_update("failed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Предыдущий TUN восстановлен", result.stderr)
        self.assertEqual((installed, plist, loaded, backups), ("previous", "old", True, 0))


    def test_signal_after_replacing_tree_restores_original(self):
        result, installed, plist, loaded, backups = self.run_update("interrupted")
        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertIn("Предыдущий TUN восстановлен", result.stderr)
        self.assertEqual((installed, plist, loaded, backups), ("previous", "old", True, 0))

    def test_inactive_update_does_not_start_service(self):
        result, installed, plist, loaded, backups = self.run_update("inactive")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((installed, plist, loaded, backups), ("candidate", "updated", False, 1))

    def test_running_pid_requires_readiness_emitted_after_bootstrap(self):
        with tempfile.TemporaryDirectory() as directory:
            for scenario, expected in (("stale", 1), ("fresh", 0)):
                with self.subTest(scenario=scenario):
                    result = subprocess.run(
                        ["/bin/bash", "-c", READINESS_HARNESS, "test", SCRIPT, directory, scenario],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)


if __name__ == "__main__":
    unittest.main()
