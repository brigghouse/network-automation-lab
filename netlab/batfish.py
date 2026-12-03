"""Build a Batfish snapshot from the generated FRR configs.

Batfish reads FRR through its Cumulus "concatenated" format: an interfaces
section followed by the frr.conf text. The frr.conf part is copied from
generated/ with exactly one rewrite, documented in docs/batfish-coverage.md:

* FRR 10 stores OSPF passive interfaces as ``ip ospf passive`` under the
  interface. Batfish only understands the older ``passive-interface IFNAME``
  under ``router ospf``, so the builder moves those lines. The meaning is the
  same; without the rewrite Batfish would treat user LANs as non-passive.

End hosts with fixed addresses are added as Batfish host files so reachability
questions can start from a real host (lon-pc1, man-pc1, inet1, ...).
Firewall rules are NOT modelled: Batfish cannot read nftables. The policy is
tested by tests/policy (nft JSON evaluator) and by the live tests instead.
"""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
from pathlib import Path
from typing import Any

from . import model as m

INTERFACES_HEADER = (
    "# This file describes the network interfaces available on your system\n"
    "# and how to activate them. For more information, see interfaces(5).\n"
)


def move_passive_interfaces(frr_conf: str) -> str:
    """Rewrite `ip ospf passive` (FRR >= 8) to `passive-interface X` (what Batfish parses)."""
    out: list[str] = []
    passive: list[str] = []
    current_if: str | None = None
    for line in frr_conf.splitlines():
        m_if = re.match(r"^interface (\S+)", line)
        if m_if:
            current_if = m_if.group(1)
        elif not line.startswith(" "):
            current_if = None
        if line.strip() == "ip ospf passive" and current_if:
            passive.append(current_if)
            continue
        out.append(line)
    if passive:
        idx = next((i for i, line in enumerate(out) if line.strip() == "router ospf"), None)
        if idx is None:
            raise ValueError("passive OSPF interfaces but no 'router ospf' stanza")
        # insert after the router-id line to mirror classic config order
        insert_at = idx + 1
        while insert_at < len(out) and out[insert_at].startswith(" ospf router-id"):
            insert_at += 1
        out[insert_at:insert_at] = [f" passive-interface {name}" for name in passive]
    return "\n".join(out) + "\n"


def cumulus_concatenated(data: dict[str, Any], name: str, frr_conf: str) -> str:
    node = data["nodes"][name]
    parts = [name, INTERFACES_HEADER.rstrip("\n"), "auto lo", "iface lo inet loopback", ""]
    for ifname in sorted(node["interfaces"], key=m.natural_key):
        parts += [f"auto {ifname}", f"iface {ifname}", ""]
    parts += ["# ports.conf --", f"frr version {data['lab']['frr_version']}"]
    return "\n".join(parts) + "\n" + move_passive_interfaces(frr_conf)


def host_files(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Batfish host definitions for end hosts with a known address."""
    hosts: dict[str, dict[str, Any]] = {}
    reservations = {}
    gateways = {}
    for node in data["nodes"].values():
        for i in node["interfaces"].values():
            d = i.get("dhcp_server")
            if d:
                for r in d.get("reservations", []):
                    reservations[r["hostname"]] = f"{r['ipv4']}/{m.iface(i['ipv4']).network.prefixlen}"
                    gateways[r["hostname"]] = str(m.iface(i["ipv4"]).ip)
    for name, node in sorted(data["nodes"].items()):
        if node["role"] not in ("client", "server", "monitor", "internet"):
            continue
        ifs = {}
        for ifname, i in node["interfaces"].items():
            prefix = i.get("ipv4") or reservations.get(name)
            gw = i.get("gateway4") or gateways.get(name)
            if not prefix:
                continue
            entry = {"name": ifname, "prefix": str(ipaddress.ip_interface(prefix))}
            if gw:
                entry["gateway"] = gw
            ifs[ifname] = entry
        if ifs:
            hosts[name] = {"hostname": name, "hostInterfaces": ifs}
    return hosts


def build_snapshot(data: dict[str, Any], generated: Path, dest: Path, overrides: dict[str, str] | None = None) -> Path:
    """Write a snapshot directory. `overrides` maps node -> frr.conf text and
    is used by the mutation tests to inject deliberate mistakes."""
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "configs").mkdir(parents=True)
    (dest / "hosts").mkdir()
    for name in sorted(data["nodes"]):
        if data["nodes"][name]["kind"] != "frr":
            continue
        frr_conf = (overrides or {}).get(name) or (generated / "configs" / name / "frr.conf").read_text(encoding="utf-8")
        (dest / "configs" / f"{name}.cfg").write_text(cumulus_concatenated(data, name, frr_conf), encoding="utf-8")
    for name, h in host_files(data).items():
        (dest / "hosts" / f"{name}.json").write_text(json.dumps(h, indent=2) + "\n", encoding="utf-8")
    return dest
