"""Batfish fixtures. Needs a Batfish service (batfish/allinone) on
BATFISH_HOST (default localhost). Set BATFISH_REQUIRED=1 (CI does) to fail
instead of skip when the service is not reachable."""

from __future__ import annotations

import os
import socket

import pytest

from netlab import batfish, model, render

NETWORK = "network-automation-lab"


def _reachable(host: str, port: int = 9996) -> bool:
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def data():
    return model.load()


@pytest.fixture(scope="session")
def bf():
    host = os.environ.get("BATFISH_HOST", "localhost")
    if not _reachable(host):
        if os.environ.get("BATFISH_REQUIRED") == "1":
            pytest.fail(f"Batfish is not reachable on {host}:9996")
        pytest.skip(f"Batfish is not reachable on {host}:9996 (start it with `make batfish-up`)")
    from pybatfish.client.session import Session

    session = Session(host=host)
    session.set_network(NETWORK)
    return session


@pytest.fixture(scope="session")
def snapshot(bf, data, tmp_path_factory):
    path = batfish.build_snapshot(data, render.GENERATED, tmp_path_factory.mktemp("snapshot"))
    bf.init_snapshot(str(path), name="base", overwrite=True)
    return "base"


@pytest.fixture(scope="session")
def make_snapshot(bf, data, tmp_path_factory):
    """Build a snapshot with some FRR configs replaced (mutation tests)."""

    def _make(name: str, overrides: dict[str, str]) -> str:
        path = batfish.build_snapshot(data, render.GENERATED, tmp_path_factory.mktemp(name), overrides=overrides)
        bf.init_snapshot(str(path), name=name, overwrite=True)
        return name

    return _make
