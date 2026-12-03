"""Layer 2: 802.1Q trunk, access ports, STP/BPDU guard and VLAN isolation."""

from __future__ import annotations

import json

from . import lab


def bridge_vlans() -> dict[str, dict[int, set[str]]]:
    data = json.loads(lab.out("lon-sw", "bridge -j vlan show"))
    return {e["ifname"]: {v["vlan"]: set(v.get("flags", [])) for v in e["vlans"]} for e in data}


def test_trunk_carries_only_tagged_user_and_server_vlans():
    vl = bridge_vlans()
    assert vl["eth1"] == {10: set(), 20: set()}, vl["eth1"]  # tagged, no native VLAN


def test_access_ports_untagged_in_one_vlan():
    vl = bridge_vlans()
    assert vl["eth2"] == {10: {"PVID", "Egress Untagged"}}
    assert vl["eth3"] == {20: {"PVID", "Egress Untagged"}}
    assert vl["eth4"] == {20: {"PVID", "Egress Untagged"}}


def test_no_port_in_default_vlan_1():
    assert all(1 not in v for v in bridge_vlans().values())


def test_stp_and_bpdu_guard():
    br = json.loads(lab.out("lon-sw", "ip -j -d link show br0"))[0]["linkinfo"]["info_data"]
    assert br["stp_state"] == 1 and br["vlan_filtering"] == 1
    for port in ("eth2", "eth3", "eth4"):
        info = json.loads(lab.out("lon-sw", f"ip -j -d link show {port}"))[0]["linkinfo"]["info_slave_data"]
        assert info["guard"] is True, port
        assert info["state"] == "forwarding", info


def test_vlan_isolation():
    """A user who sets a server-subnet address by hand still cannot reach a
    server: their switch port is in VLAN 10, the server is in VLAN 20."""
    lab.out("lon-pc1", "ip addr add 10.1.20.99/24 dev eth1")
    try:
        assert lab.sh("lon-pc1", "ping -c 2 -W 1 -I 10.1.20.99 10.1.20.10").returncode != 0
    finally:
        lab.sh("lon-pc1", "ip addr del 10.1.20.99/24 dev eth1")
