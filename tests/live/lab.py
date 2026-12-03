"""Helpers for tests against the running containerlab topology."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from typing import Any

from netlab import model

DATA = model.load()
LAB = DATA["lab"]["name"]


def container(node: str) -> str:
    return f"clab-{LAB}-{node}"


def sh(node: str, cmd: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "exec", container(node), "sh", "-c", cmd], capture_output=True, text=True, timeout=timeout)


def out(node: str, cmd: str, timeout: int = 60) -> str:
    proc = sh(node, cmd, timeout)
    assert proc.returncode == 0, f"{node}: `{cmd}` failed ({proc.returncode}): {proc.stderr or proc.stdout}"
    return proc.stdout


def vtysh_json(node: str, cmd: str) -> Any:
    return json.loads(out(node, f"vtysh -c '{cmd} json'") or "{}")


def eventually(fn: Callable[[], Any], timeout: float = 60, interval: float = 1, what: str = "condition") -> Any:
    """Retry fn until it returns a truthy value or stops raising AssertionError."""
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            result = fn()
            if result:
                return result
        except AssertionError as exc:
            last = exc
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}: {last}")


def lab_running() -> bool:
    proc = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True)
    names = set(proc.stdout.split())
    return all(container(n) in names for n in DATA["nodes"])


def global_ipv6(node: str, dev: str = "eth1") -> str | None:
    text = out(node, f"ip -6 -o addr show dev {dev} scope global")
    m = re.search(r"inet6 ([0-9a-f:]+)/64", text)
    return m.group(1) if m else None


def ping(node: str, dst: str, count: int = 3, family: int = 4) -> bool:
    flag = "-6" if family == 6 else "-4"
    return sh(node, f"ping {flag} -c {count} -i 0.2 -W 2 {dst}").returncode == 0


def tcp_open(node: str, dst: str, port: int, family: int = 4, wait: int = 3) -> bool:
    flag = "-6" if family == 6 else "-4"
    return sh(node, f"nc {flag} -z -w {wait} {dst} {port}").returncode == 0


def prom_query(expr: str) -> list[dict[str, Any]]:
    mon = DATA["monitoring"]["node"]
    addr = DATA["nodes"][mon]["mgmt_ipv4"]
    from urllib.parse import quote

    raw = out(mon, f"curl -sf 'http://{addr}:9090/api/v1/query?query={quote(expr)}'")
    body = json.loads(raw)
    assert body["status"] == "success", body
    return body["data"]["result"]
