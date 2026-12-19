#!/usr/bin/python3
"""Deterministic curl substitute shared by local and systemd tests."""

import json
import os
from pathlib import Path
import sys
import time


state = Path(os.environ.get("DOCKER_UPLINK_TEST_STATE", "/run/docker-uplink-test"))
config = json.loads((state / "response.json").read_text())
args = sys.argv[1:]
url = args[args.index("--url") + 1]
with (state / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(args) + "\n")
response = config.get("responses", {}).get(url, config.get("default", {}))
time.sleep(response.get("delay", 0))
sys.stdout.write(str(response.get("status", "000")))
sys.exit(response.get("exit", 0))
