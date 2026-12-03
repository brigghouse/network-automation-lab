"""Pull running state from every node into backups/<node>/.

Outputs are made git-friendly: no timestamps, uptimes, counters, random MAC
addresses, link-local addresses or keys, so two backups of an unchanged lab
are byte-identical and `git diff` shows only real changes.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .deploy import load_states
from .transport import DockerExec


def _frr_running(raw: str) -> str:
    keep = []
    for line in raw.splitlines():
        if line.startswith(("Building configuration", "Current configuration", "frr version")):
            continue
        keep.append(line)
    return "\n".join(keep).strip() + "\n"


def _strip_volatile(obj: Any) -> Any:
    volatile = {
        "uptime",
        "internalNextHopNum",
        "internalNextHopActiveNum",
        "internalStatus",
        "internalFlags",
        "nexthopGroupId",
        "installedNexthopGroupId",
        "table",
        "vrfId",
        "routeId",
    }
    if isinstance(obj, dict):
        return {k: _strip_volatile(v) for k, v in sorted(obj.items()) if k not in volatile}
    if isinstance(obj, list):
        return [_strip_volatile(x) for x in obj]
    return obj


def _routes(raw: str) -> str:
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw
    return json.dumps(_strip_volatile(data), indent=1, sort_keys=True) + "\n"


def _addresses(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        cols = line.split()
        if not cols:
            continue
        name = cols[0].split("@")[0]
        if name == "eth0":
            continue  # management addresses are assigned by docker
        addrs = [a for a in cols[2:] if not a.startswith("fe80:")]
        lines.append(f"{name:<10} {' '.join(addrs)}".rstrip())
    return "\n".join(sorted(lines)) + "\n"


def _wireguard(raw: str) -> str:
    rows = [r.split("\t") for r in raw.strip().splitlines()]
    if not rows:
        return ""
    out = [f"listen-port {rows[0][2]}"]
    for r in rows[1:]:
        out.append(f"peer <public key redacted> endpoint {r[2]} allowed-ips {r[3]} keepalive {r[7]}")
    return "\n".join(out) + "\n"


def backup_node(st: dict[str, Any], dest: Path) -> list[str]:
    dx = DockerExec(st["container"])
    files: dict[str, str] = {}
    files["addresses.txt"] = _addresses(dx.out("ip -br addr show", check=False))
    if st["kind"] == "frr":
        files["running-config.txt"] = _frr_running(dx.out("vtysh -c 'show running-config'", check=False))
        files["ipv4-routes.json"] = _routes(dx.out("vtysh -c 'show ip route json'", check=False))
        if any(link["type"] == "vlan" for link in st["links"]) or "ipv6" in json.dumps(st):
            files["ipv6-routes.json"] = _routes(dx.out("vtysh -c 'show ipv6 route json'", check=False))
    if any(f["dest"] == "/etc/nftables.nft" for f in st["files"]):
        # -s: stateless listing, so packet counters do not create diffs
        files["nftables.txt"] = dx.out("nft -s list ruleset", check=False)
    if any(link["type"] == "bridge" for link in st["links"]):
        files["bridge-vlans.txt"] = re.sub(r"[ \t]+\n", "\n", dx.out("bridge vlan show", check=False))
    if "wireguard" in st:
        files["wireguard.txt"] = _wireguard(dx.out(f"wg show {st['wireguard']['interface']} dump", check=False))
    node_dir = dest / st["node"]
    node_dir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (node_dir / name).write_text(content, encoding="utf-8")
    return sorted(files)


def run(generated: Path, dest: Path, nodes: list[str] | None = None) -> dict[str, list[str]]:
    states = load_states(generated, nodes)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(states, pool.map(lambda st: backup_node(st, dest), states.values()), strict=True))
    return results
