"""Expected traffic flows (tests/flows.yaml) and address resolution."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

import yaml

from . import model as m

FLOWS_FILE = m.REPO_ROOT / "tests" / "flows.yaml"


def load_flows(path: Path = FLOWS_FILE) -> list[dict[str, Any]]:
    flows = yaml.safe_load(path.read_text(encoding="utf-8"))["flows"]
    names = [f["name"] for f in flows]
    if len(names) != len(set(names)):
        raise ValueError("duplicate flow names in tests/flows.yaml")
    return flows


def node_address(data: dict[str, Any], node: str, family: int = 4) -> str:
    """The address a node uses on the data plane.

    Static addresses come from the interface, DHCP clients from their
    reservation. SLAAC addresses are not known offline, so a stand-in
    address inside the advertised /64 is returned (the live tests read the
    real one from the host).
    """
    key = "ipv4" if family == 4 else "ipv6"
    n = data["nodes"][node]
    for i in n["interfaces"].values():
        if key in i:
            return str(m.iface(i[key]).ip)
    if family == 4:
        for other in data["nodes"].values():
            for i in other["interfaces"].values():
                for r in i.get("dhcp_server", {}).get("reservations", []):
                    if r["hostname"] == node:
                        return r["ipv4"]
    if family == 6 and any(i.get("slaac") for i in n["interfaces"].values()):
        for other in data["nodes"].values():
            for i in other["interfaces"].values():
                if i.get("ra"):
                    gw = m.iface(i["ipv6"])
                    # the RA interface serving this host's VLAN
                    if node_address(data, node, 4) and ipaddress.ip_address(node_address(data, node, 4)) in m.iface(i["ipv4"]).network:
                        return str(gw.network.network_address + 0x5EED)
    raise KeyError(f"no IPv{family} address known for {node}")


def firewall_interface(data: dict[str, Any], fw: str, address: str) -> str:
    """Which firewall interface faces `address` (connected subnet, else the default route)."""
    node = data["nodes"][fw]
    ip = ipaddress.ip_address(address)
    for ifname, i in node["interfaces"].items():
        for fam in ("ipv4", "ipv6"):
            if fam in i and ip in m.iface(i[fam]).network:
                return ifname
    # not connected: reached through the zone that holds the default route
    return node["firewall"]["zones"]["outside"][0]
