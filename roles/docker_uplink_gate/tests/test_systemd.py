"""Run only inside the disposable Molecule systemd target, never on a host."""

import json
from pathlib import Path
import socket
import subprocess
import time
import unittest


STATE = Path("/run/docker-uplink-test")


def require_fixture():
    # Global failure resets are appropriate only in this disposable container.
    if not Path("/.dockerenv").is_file():
        raise RuntimeError("These tests require the disposable Molecule Docker container")
    unit = Path("/etc/systemd/system/docker.service").read_text()
    if "Dummy Docker daemon for uplink gate tests" not in unit:
        raise RuntimeError("These tests require the Molecule dummy Docker unit")


def ctl(*args, check=True):
    require_fixture()
    command = ["systemctl", *args]
    try:
        result = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=15,
        )
    except subprocess.TimeoutExpired as error:
        raise AssertionError(
            f"{command!r} timed out after {error.timeout}s\n"
            f"stdout: {error.stdout!r}\nstderr: {error.stderr!r}"
        ) from error
    if check and result.returncode:
        raise AssertionError(
            f"{command!r} exited with {result.returncode}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def prop(unit, name):
    return ctl("show", unit, "--property", name, "--value").stdout.strip()


def wait_until(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for fixture state")


def respond(status="204", delay=0):
    pending = STATE / "response.tmp"
    pending.write_text(json.dumps({"default": {"status": status, "delay": delay}}))
    pending.replace(STATE / "response.json")


def call_count():
    path = STATE / "calls.jsonl"
    return len(path.read_text().splitlines()) if path.exists() else 0


class SystemdTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_fixture()
        if prop("docker.service", "ActiveState") != "inactive" or call_count():
            raise AssertionError("Converge unexpectedly started Docker or the gate")

    def setUp(self):
        ctl("stop", "docker.socket", "docker.service", "docker-uplink.service")
        # An inactive gate may already have been unloaded by systemd's GC.
        ctl("reset-failed")
        (STATE / "daemon-fail").unlink(missing_ok=True)
        respond()

    def tearDown(self):
        ctl("stop", "docker.socket", "docker.service", "docker-uplink.service")
        (STATE / "daemon-fail").unlink(missing_ok=True)

    def assert_gate_inactive(self):
        self.assertEqual(prop("docker-uplink.service", "ActiveState"), "inactive")
        self.assertEqual(prop("docker-uplink.service", "Result"), "success")

    def assert_gate_cancelled(self):
        state = prop("docker-uplink.service", "ActiveState")
        self.assertIn(state, ("inactive", "failed"))
        if state == "failed":
            self.assertEqual(prop("docker-uplink.service", "Result"), "exit-code")
            self.assertEqual(prop("docker-uplink.service", "ExecMainStatus"), "143")
        for unit in ("docker-uplink.service", "docker.service"):
            self.assertEqual(prop(unit, "MainPID"), "0")
            self.assertNotIn(unit, ctl("list-jobs", "--no-legend").stdout)

    def test_normal_start_stop_start_and_restart_reprobe(self):
        helper = Path("/usr/local/sbin/docker-uplink-wait").stat()
        self.assertEqual((helper.st_uid, helper.st_gid, helper.st_mode & 0o777), (0, 0, 0o755))
        self.assertEqual(prop("docker-uplink.service", "UnitFileState"), "static")
        self.assertEqual(prop("docker-uplink.service", "RemainAfterExit"), "no")
        self.assertIn("docker-uplink.service", prop("docker.service", "Requires"))
        self.assertIn("docker-uplink.service", prop("docker.service", "After"))
        self.assertIn("docker.service", prop("docker-uplink.service", "PartOf"))
        before = call_count()
        ctl("start", "docker.service")
        self.assertEqual(prop("docker.service", "ActiveState"), "active")
        self.assert_gate_inactive()
        self.assertEqual(call_count(), before + 1)
        ctl("stop", "docker.service")
        ctl("start", "docker.service")
        self.assert_gate_inactive()
        self.assertEqual(call_count(), before + 2)
        # The fixture start limit is deliberately small; restart is a new check.
        ctl("reset-failed")
        ctl("restart", "docker.service")
        self.assert_gate_inactive()
        self.assertEqual(call_count(), before + 3)
        journal = subprocess.run(
            ["journalctl", "-u", "docker-uplink.service", "--no-pager"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        self.assertIn("docker-uplink: HTTPS uplink ready", journal.stdout)

    def test_waiting_start_recovers_without_daemon_starting_early(self):
        respond(status="302")
        before = call_count()
        ctl("start", "--no-block", "docker.service")
        wait_until(lambda: call_count() >= before + 4)
        self.assertEqual(prop("docker-uplink.service", "ActiveState"), "activating")
        self.assertEqual(prop("docker.service", "MainPID"), "0")
        respond()
        wait_until(lambda: prop("docker.service", "ActiveState") == "active")
        self.assert_gate_inactive()

    def test_waiting_start_is_cancelled_with_docker(self):
        respond(status="000", delay=7)
        before = call_count()
        ctl("start", "--no-block", "docker.service")
        wait_until(lambda: call_count() > before)
        started = time.monotonic()
        ctl("stop", "docker.service")
        self.assertLess(time.monotonic() - started, 3)
        self.assert_gate_cancelled()

    def test_socket_activation_waits_and_rechecks(self):
        for unavailable in (False, True):
            with self.subTest(unavailable=unavailable):
                before = call_count()
                respond(status="503" if unavailable else "204")
                ctl("start", "docker.socket")
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect("/run/docker-uplink-test.sock")
                    wait_until(lambda: call_count() >= before + (2 if unavailable else 1))
                    if unavailable:
                        self.assertEqual(prop("docker-uplink.service", "ActiveState"), "activating")
                        self.assertEqual(prop("docker.service", "MainPID"), "0")
                        respond()
                    wait_until(lambda: prop("docker.service", "ActiveState") == "active")
                    self.assert_gate_inactive()
                ctl("stop", "docker.socket", "docker.service")

    def test_retry_sleep_is_cancelled_with_docker(self):
        def gate_is_sleeping():
            gate_pid = prop("docker-uplink.service", "MainPID")
            try:
                children = Path(f"/proc/{gate_pid}/task/{gate_pid}/children").read_text().split()
                return any(Path(f"/proc/{pid}/comm").read_text().strip() == "sleep" for pid in children)
            except FileNotFoundError:
                return False

        respond(status="503")
        before = call_count()
        ctl("start", "--no-block", "docker.service")
        wait_until(lambda: call_count() >= before + 2 and gate_is_sleeping())
        started = time.monotonic()
        ctl("stop", "docker.service")
        self.assertLess(time.monotonic() - started, 3)
        self.assert_gate_cancelled()

    def test_automatic_daemon_restart_reprobes(self):
        dropin = Path("/run/systemd/system/docker.service.d/90-uplink-test-restart.conf")
        self.assertFalse(dropin.exists(), "Unexpected leftover fixture restart policy")
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text("[Service]\nRestart=on-failure\nRestartSec=1s\n")

        def restore_restart_policy():
            dropin.unlink(missing_ok=True)
            ctl("daemon-reload")

        self.addCleanup(restore_restart_policy)
        ctl("daemon-reload")
        ctl("start", "docker.service")
        self.assert_gate_inactive()
        original_pid = prop("docker.service", "MainPID")
        self.assertNotEqual(original_pid, "0")
        before = call_count()
        respond(status="503")
        ctl("kill", "--signal=SIGKILL", "--kill-who=main", "docker.service")
        wait_until(lambda: call_count() >= before + 2)
        self.assertEqual(prop("docker-uplink.service", "ActiveState"), "activating")
        self.assertEqual(prop("docker.service", "MainPID"), "0")
        respond()
        wait_until(lambda: prop("docker.service", "ActiveState") == "active")
        self.assertNotEqual(prop("docker.service", "MainPID"), original_pid)
        self.assertGreaterEqual(int(prop("docker.service", "NRestarts")), 1)
        self.assert_gate_inactive()

    def test_failed_daemon_and_start_limit_leave_no_stale_gate(self):
        (STATE / "daemon-fail").touch()
        before = call_count()
        for _ in range(2):
            self.assertNotEqual(ctl("start", "docker.service", check=False).returncode, 0)
            self.assert_gate_inactive()
        self.assertEqual(call_count(), before + 2)
        (STATE / "daemon-fail").unlink()
        self.assertNotEqual(ctl("start", "docker.service", check=False).returncode, 0)
        self.assertEqual(prop("docker.service", "MainPID"), "0")
        journal = subprocess.run(
            ["journalctl", "-u", "docker.service", "--no-pager", "--lines=20"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        self.assertIn("Start request repeated too quickly", journal.stdout)
        self.assert_gate_inactive()
        ctl("reset-failed")
        respond(status="503")
        before = call_count()
        ctl("start", "--no-block", "docker.service")
        wait_until(lambda: call_count() > before)
        self.assertEqual(prop("docker.service", "MainPID"), "0")
        respond()
        wait_until(lambda: prop("docker.service", "ActiveState") == "active")
        self.assert_gate_inactive()


if __name__ == "__main__":
    unittest.main()
