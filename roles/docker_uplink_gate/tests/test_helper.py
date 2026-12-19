"""Offline helper and Ansible configuration checks; no host service changes."""

import configparser
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from ansible.plugins.filter.core import quote
from jinja2 import Environment, FileSystemLoader, StrictUndefined
import yaml


ROLE = Path(__file__).resolve().parents[1]
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".helper-test-", dir=ROLE / "tests")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.curl = self.state / "curl"
        shutil.copyfile(ROLE / "tests/fixtures/curl.py", self.curl)
        self.curl.chmod(0o755)
        self.env = dict(os.environ, DOCKER_UPLINK_TEST_STATE=str(self.state))
        self.jinja = Environment(
            loader=FileSystemLoader(ROLE / "templates"),
            undefined=StrictUndefined,
            keep_trailing_newline=True,
            trim_blocks=True,
        )
        self.jinja.filters["quote"] = quote
        self.respond(status="204")

    def respond(self, **response):
        config = {"default": response}
        pending = self.state / "response.tmp"
        pending.write_text(json.dumps(config))
        pending.replace(self.state / "response.json")

    def render(self, **overrides):
        settings = dict(DEFAULTS)
        settings.update(overrides)
        script = self.jinja.get_template("docker-uplink-wait.j2").render(settings)
        curl_command = "if status=$(/usr/bin/curl -q \\\n"
        retry_sleep = "    sleep 5\n"
        self.assertEqual(script.count(curl_command), 1)
        self.assertIn("        --ipv4 \\\n", script)
        self.assertIn("        --connect-timeout 3 \\\n", script)
        self.assertIn("        --max-time 7 \\\n", script)
        self.assertEqual(script.count(retry_sleep), 1)
        # Substitute fixtures only after checking the unmodified production policy.
        script = script.replace(curl_command, f"if status=$({quote(str(self.curl))} -q \\\n", 1)
        script = script.replace(retry_sleep, "    sleep 0.1\n", 1)
        helper = self.state / "wait"
        helper.write_text(script)
        return helper

    def run_helper(self, **overrides):
        return subprocess.run(
            ["/bin/sh", str(self.render(**overrides))],
            env=self.env, cwd=self.state, capture_output=True, text=True, timeout=5, check=True,
        )

    def start_helper(self):
        process = subprocess.Popen(
            ["/bin/sh", str(self.render())],
            env=self.env, cwd=self.state, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        )

        def cleanup():
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)

        self.addCleanup(cleanup)
        return process

    def calls(self):
        log = self.state / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def wait_for_calls(self, count):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if len(self.calls()) >= count:
                return
            time.sleep(0.02)
        self.fail(f"Expected {count} curl calls, got {len(self.calls())}")

    def test_shell_syntax_and_curl_arguments(self):
        script = self.render()
        subprocess.run(["/bin/sh", "-n", str(script)], check=True)
        result = self.run_helper()
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.calls()[0], [
            "-q", "--ipv4", "--silent", "--proto", "=https", "--globoff",
            "--proxy", "", "--noproxy", "*", "--connect-timeout", "3",
            "--max-time", "7", "--output", "/dev/null", "--write-out", "%{http_code}",
            "--url", DEFAULTS["docker_uplink_gate_endpoints"][0],
        ])
        self.assertIn("HTTPS uplink ready", result.stdout)

    def test_endpoint_fallback_and_exact_status(self):
        first, second = DEFAULTS["docker_uplink_gate_endpoints"]
        for response in ({"status": "204", "exit": 60}, {"status": "302"}, {"status": "200"}, {"status": "204 "}):
            with self.subTest(response=response):
                (self.state / "response.json").write_text(json.dumps({
                    "responses": {first: response, second: {"status": "204"}},
                }))
                before = len(self.calls())
                self.run_helper()
                self.assertEqual(len(self.calls()), before + 2)

    def test_indefinite_wait_then_recovery(self):
        self.respond(status="204", exit=7)
        process = self.start_helper()
        self.wait_for_calls(6)
        self.assertIsNone(process.poll())
        self.respond(status="204")
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(stdout.count("waiting for HTTPS uplink"), 1)
        self.assertEqual(stdout.count("HTTPS uplink ready"), 1)
        self.assertEqual(stderr, "")

    def test_cancellation_of_inflight_probe(self):
        self.respond(status="000", delay=7)
        process = self.start_helper()
        self.wait_for_calls(1)
        started = time.monotonic()
        os.killpg(process.pid, signal.SIGTERM)
        stdout, _ = process.communicate(timeout=2)
        self.assertNotEqual(process.returncode, 0)
        self.assertLess(time.monotonic() - started, 2)
        self.assertNotIn("HTTPS uplink ready", stdout)

    def test_interpolated_url_is_one_literal_argument(self):
        url = "https://fixture.invalid/[a-z]?q=';$(touch${IFS}injected);echo&x=*"
        self.run_helper(docker_uplink_gate_endpoints=[url])
        self.assertEqual(self.calls()[0][-1], url)
        self.assertFalse((self.state / "injected").exists())


class ConfigurationTests(unittest.TestCase):
    def test_unit_contract_and_reload_only_handler(self):
        unit = configparser.ConfigParser(interpolation=None)
        unit.read(ROLE / "templates/docker-uplink.service.j2")
        self.assertEqual(unit["Unit"]["Wants"], "network-online.target")
        self.assertEqual(unit["Unit"]["After"].split(), ["network-online.target", "nss-lookup.target"])
        self.assertEqual(unit["Unit"]["PartOf"], "docker.service")
        self.assertEqual(unit["Service"]["Type"], "oneshot")
        self.assertEqual(unit["Service"]["TimeoutStartSec"], "infinity")
        self.assertEqual(unit["Service"]["TimeoutStopSec"], "10s")
        self.assertNotIn("RemainAfterExit", unit["Service"])
        self.assertNotIn("PrivateNetwork", unit["Service"])
        self.assertNotIn("Install", unit)
        for name in ("NoNewPrivileges", "PrivateTmp", "ProtectHome"):
            self.assertEqual(unit["Service"][name], "true")
        self.assertEqual(unit["Service"]["ProtectSystem"], "full")
        dropin = configparser.ConfigParser()
        dropin.read(ROLE / "templates/20-internet-uplink.conf.j2")
        self.assertEqual(dict(dropin["Unit"]), {
            "requires": "docker-uplink.service", "after": "docker-uplink.service",
        })
        handlers = yaml.safe_load((ROLE / "handlers/main.yml").read_text())
        self.assertEqual(len(handlers), 1)
        self.assertEqual(handlers[0]["ansible.builtin.systemd_service"], {"daemon_reload": True})
        tasks = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
        self.assertEqual(tasks[-1]["ansible.builtin.meta"], "flush_handlers")
        self.assertFalse(any("ansible.builtin.systemd_service" in task for task in tasks))

    def test_ansible_validation_accepts_defaults_and_rejects_invalid_settings(self):
        executable = Path(sys.executable).with_name("ansible-playbook")
        self.assertTrue(executable.is_file(), "Run with the Ansible development environment's Python")
        invalid = [
            {"ansible_facts": {"os_family": "RedHat", "service_mgr": "systemd"}},
            {"ansible_facts": {"os_family": "Debian", "service_mgr": "sysvinit"}},
            {"docker_uplink_gate_endpoints": []},
            {"docker_uplink_gate_endpoints": "https://fixture.invalid/"},
            {"docker_uplink_gate_endpoints": {"url": "https://fixture.invalid/"}},
            {"docker_uplink_gate_endpoints": None},
            {"docker_uplink_gate_endpoints": [204]},
            {"docker_uplink_gate_endpoints": [{"url": "https://fixture.invalid/", "status": 204}]},
            {"docker_uplink_gate_endpoints": [""]},
            {"docker_uplink_gate_endpoints": ["http://fixture.invalid/"]},
            {"docker_uplink_gate_endpoints": ["https://"]},
            {"docker_uplink_gate_endpoints": ["https://user:password@fixture.invalid/"]},
            {"docker_uplink_gate_endpoints": ["https://fixture.invalid/with space"]},
            {"docker_uplink_gate_endpoints": ["https://fixture.invalid/\n"]},
            {"docker_uplink_gate_endpoints": ["https://fixture.invalid/#fragment"]},
        ]
        valid = [{}, {"docker_uplink_gate_endpoints": ["https://fixture.invalid/path?probe=204"]}]
        with tempfile.TemporaryDirectory(prefix=".validation-test-", dir=ROLE / "tests") as temporary:
            env = dict(
                os.environ, ANSIBLE_LOCAL_TEMP=temporary,
                ANSIBLE_ROLES_PATH=str(ROLE.parent), ANSIBLE_INVENTORY_ENABLED="host_list",
            )
            for settings in [*valid, *invalid]:
                with self.subTest(settings=settings):
                    result = subprocess.run(
                        [str(executable), "-i", "localhost,", "-c", "local", "--check",
                         "--tags", "docker_uplink_validate", "-e", json.dumps(settings),
                         str(ROLE / "tests/validate.yml")],
                        env=env, capture_output=True, text=True, timeout=15,
                    )
                    self.assertEqual(result.returncode == 0, settings in valid, result.stdout + result.stderr)
                    self.assertIn("TASK [docker_uplink_gate : Validate", result.stdout)


if __name__ == "__main__":
    unittest.main()
