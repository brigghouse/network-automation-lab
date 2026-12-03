"""Live tests run against a deployed and configured lab (`make up configure`).

Set LAB_REQUIRED=1 (CI does) to fail instead of skip when the lab is not up.
Measured timings are collected into build/measurements.json and printed in
the CI job summary.
"""

from __future__ import annotations

import json
import os
import warnings
from pathlib import Path

import pytest

from netlab.model import REPO_ROOT

from . import lab

MEASUREMENTS = REPO_ROOT / "build" / "measurements.json"


def pytest_collection_modifyitems(config, items):
    if lab.lab_running():
        # failure tests disturb the network, so they always run last
        items.sort(key=lambda it: 1 if "test_failover" in it.nodeid else 0)
        return
    if os.environ.get("LAB_REQUIRED") == "1":
        raise pytest.UsageError("LAB_REQUIRED=1 but the lab containers are not running")
    skip = pytest.mark.skip(reason="lab is not running (make up configure)")
    for item in items:
        item.add_marker(skip)


@pytest.fixture(scope="session")
def data():
    return lab.DATA


@pytest.fixture(scope="session")
def measurements():
    results: dict[str, dict] = {}
    yield results
    if results:
        MEASUREMENTS.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(MEASUREMENTS.read_text()) if MEASUREMENTS.exists() else {}
        existing.update(results)
        MEASUREMENTS.write_text(json.dumps(existing, indent=2, sort_keys=True) + "\n")


@pytest.fixture(scope="session", autouse=True)
def converged():
    """Wait until routing has converged before any assertion runs."""
    if not lab.lab_running():
        return

    def bgp_up():
        for node in ("lon-edge", "man-edge", "isp1"):
            peers = lab.vtysh_json(node, "show bgp ipv4 unicast summary").get("peers", {})
            assert peers and all(p["state"] == "Established" for p in peers.values()), f"{node} BGP not up"
        return True

    try:
        lab.eventually(bgp_up, timeout=120, interval=2, what="all BGP sessions Established")
    except AssertionError as exc:  # the tests themselves report what is wrong
        warnings.warn(f"lab did not converge before the tests started: {exc}", stacklevel=1)


def pytest_sessionfinish(session, exitstatus):
    Path(REPO_ROOT / "build").mkdir(exist_ok=True)
