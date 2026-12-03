#!/usr/bin/env python3
"""Export FRR routing-protocol state as Prometheus metrics.

FRR has no built-in Prometheus endpoint, so this script polls vtysh's JSON
output and writes a file for node_exporter's textfile collector. It runs on
every FRR node, needs only the Python standard library, and writes the file
atomically (write to a temp file, then rename) so node_exporter never reads a
half-written file.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import time


def vtysh_json(cmd: str) -> dict:
    out = subprocess.run(["vtysh", "-c", cmd], capture_output=True, text=True, timeout=10, check=True)
    return json.loads(out.stdout or "{}")


def esc(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def collect(expected_ospf: int, expected_ospf6: int) -> list[str]:
    lines = [
        "# HELP frr_bgp_peer_up 1 if the BGP session is Established.",
        "# TYPE frr_bgp_peer_up gauge",
        "# HELP frr_bgp_peer_prefixes_received Prefixes accepted from the peer.",
        "# TYPE frr_bgp_peer_prefixes_received gauge",
    ]
    try:
        summary = vtysh_json("show bgp ipv4 unicast summary json")
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        summary = {}
    for peer, info in sorted(summary.get("peers", {}).items()):
        labels = f'peer="{esc(peer)}",peer_as="{info.get("remoteAs", "")}",description="{esc(info.get("desc", ""))}"'
        up = 1 if info.get("state") == "Established" else 0
        lines.append(f"frr_bgp_peer_up{{{labels}}} {up}")
        lines.append(f"frr_bgp_peer_prefixes_received{{{labels}}} {int(info.get('pfxRcd', 0))}")

    lines += [
        "# HELP frr_ospf_neighbors_full OSPFv2 neighbours in state Full.",
        "# TYPE frr_ospf_neighbors_full gauge",
        "# HELP frr_ospf_neighbors_expected OSPFv2 neighbours this router should have (from the source of truth).",
        "# TYPE frr_ospf_neighbors_expected gauge",
    ]
    full = 0
    try:
        nbrs = vtysh_json("show ip ospf neighbor json").get("neighbors", {})
        for entries in nbrs.values():
            for n in entries:
                if str(n.get("nbrState", n.get("state", ""))).startswith("Full"):
                    full += 1
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        pass
    lines.append(f"frr_ospf_neighbors_full {full}")
    lines.append(f"frr_ospf_neighbors_expected {expected_ospf}")

    lines += [
        "# HELP frr_ospf6_neighbors_full OSPFv3 neighbours in state Full.",
        "# TYPE frr_ospf6_neighbors_full gauge",
        "# HELP frr_ospf6_neighbors_expected OSPFv3 neighbours this router should have.",
        "# TYPE frr_ospf6_neighbors_expected gauge",
    ]
    full6 = 0
    if expected_ospf6:
        try:
            for n in vtysh_json("show ipv6 ospf6 neighbor json").get("neighbors", []):
                if n.get("state") == "Full":
                    full6 += 1
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            pass
    lines.append(f"frr_ospf6_neighbors_full {full6}")
    lines.append(f"frr_ospf6_neighbors_expected {expected_ospf6}")

    lines += [
        "# HELP frr_metrics_last_success_timestamp_seconds When this exporter last finished a poll.",
        "# TYPE frr_metrics_last_success_timestamp_seconds gauge",
        f"frr_metrics_last_success_timestamp_seconds {time.time():.0f}",
    ]
    return lines


def write_atomic(path: str, lines: list[str]) -> None:
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".frr.", suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--expected-ospf", type=int, default=0)
    ap.add_argument("--expected-ospf6", type=int, default=0)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    while True:
        write_atomic(args.out, collect(args.expected_ospf, args.expected_ospf6))
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
