"""Firewall policy, live: every flow in tests/flows.yaml sent through the lab.

The same list is evaluated offline against the kernel-parsed nftables ruleset
in tests/policy. A TCP deny first proves the port is open on the destination,
so it can only pass because the firewall dropped the traffic.
"""

from __future__ import annotations

import pytest

from netlab import flows as fl

from . import lab

FLOWS = fl.load_flows()


def target(flow) -> str:
    fam = flow.get("family", 4)
    if "via" in flow:
        return flow["via"]
    if fam == 6 and flow["dst"] == "lon-pc1":
        return lab.global_ipv6("lon-pc1")
    return fl.node_address(lab.DATA, flow["dst"], fam)


def attempt(flow) -> bool:
    fam = flow.get("family", 4)
    src, dst, proto = flow["src"], target(flow), flow["proto"]
    if proto == "icmp":
        return lab.ping(src, dst, count=2, family=fam)
    if proto == "tcp":
        return lab.tcp_open(src, dst, flow["port"], family=fam)
    if proto == "udp" and flow["port"] == 53:
        r = lab.sh(src, f"dig +time=2 +tries=1 +short @{dst} www.lab.internal A")
        return r.returncode == 0 and "10.1.20.10" in r.stdout
    if proto == "udp" and flow["port"] == 123:
        return lab.sh(src, f"chronyd -Q -t 4 'server {dst} iburst maxsamples 1'", timeout=20).returncode == 0
    raise AssertionError(f"no live probe for {proto}/{flow.get('port')}")


@pytest.mark.parametrize("flow", FLOWS, ids=[f["name"] for f in FLOWS])
def test_flow(flow):
    if flow["expect"] == "deny" and flow["proto"] == "tcp":
        dst_node = flow["dst"]
        listening = lab.sh(dst_node, f"nc -z -w 2 127.0.0.1 {flow['port']} || netstat -ltn | grep -q ':{flow['port']} '")
        assert listening.returncode == 0, f"{dst_node} is not listening on {flow['port']}: the deny test would prove nothing"
    if flow["expect"] == "allow":
        lab.eventually(lambda: attempt(flow), timeout=20, interval=2, what=flow["name"])
    else:
        assert not attempt(flow), f"{flow['name']}: traffic was allowed but should be denied"


def test_denied_flows_hit_the_firewall_counters():
    """The explicit deny rule for user -> management ports counts packets, so
    an operator can see the policy working (nft list ruleset)."""
    lab.tcp_open("lon-pc1", "10.1.20.10", 22, wait=1)
    rules = lab.out("lon-fw", "nft -a list chain inet filter forward")
    line = next(r for r in rules.splitlines() if 'comment "users-mgmt-deny"' in r)
    packets = int(line.split("packets ")[1].split()[0])
    assert packets > 0, line
