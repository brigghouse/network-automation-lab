"""Data plane: end-to-end reachability, NAT, MTU over the tunnel, IPv6."""

from __future__ import annotations

import ipaddress
import re

import pytest

from . import lab

PING_MATRIX = [
    ("lon-pc1", "10.1.20.10"),  # users -> servers (inter-VLAN via lon-fw)
    ("lon-pc1", "10.1.30.10"),  # users -> DMZ
    ("lon-pc1", "10.2.10.50"),  # London -> Manchester over WireGuard
    ("lon-pc1", "203.0.113.10"),  # users -> internet (SNAT)
    ("man-pc1", "10.1.20.10"),  # Manchester -> London servers
    ("man-pc1", "203.0.113.10"),  # Manchester -> internet (SNAT)
    ("lon-srv1", "10.2.255.3"),  # servers -> remote router loopback
    ("man-pc1", "10.1.255.1"),  # Manchester -> London edge loopback
]


@pytest.mark.parametrize("src,dst", PING_MATRIX, ids=[f"{s}->{d}" for s, d in PING_MATRIX])
def test_ping_ipv4(src, dst):
    lab.eventually(lambda: lab.ping(src, dst), timeout=30, what=f"{src} ping {dst}")


def test_slaac_address_from_router_advertisement():
    addr = lab.eventually(lambda: lab.global_ipv6("lon-pc1"), timeout=30, what="SLAAC address on lon-pc1")
    assert addr.startswith("2001:db8:10:10:"), addr
    routes = lab.out("lon-pc1", "ip -6 route show default")
    assert "proto ra" in routes, f"no RA-learned default route: {routes}"


@pytest.mark.parametrize("dst", ["2001:db8:10:20::10", "2001:db8:10:ffff::1", "2001:db8:10:ffff::2"])
def test_ping_ipv6(dst):
    lab.eventually(lambda: lab.ping("lon-pc1", dst, family=6), timeout=30, what=f"lon-pc1 ping6 {dst}")


def test_web_over_ipv6():
    body = lab.out("lon-pc1", "curl -6 -sf -m 5 'http://[2001:db8:10:20::10]/'")
    assert "lon-srv1" in body


def test_cross_site_path_uses_tunnel():
    hops = lab.out("lon-pc1", "traceroute -n -w 1 -q 1 -m 8 10.2.10.50", timeout=60)
    seen = re.findall(r"^\s*\d+\s+(\S+)", hops, re.M)
    assert seen[:3] == ["10.1.10.1", "10.1.254.0", "172.16.0.1"], hops


def _seen_source(node: str) -> str:
    """Source address reported by inet1's echo service. Its listener is dual-stack, so an IPv4
    client can be reported in IPv4-mapped form ([::ffff:198.51.100.1], possibly zero-padded)."""
    seen = ipaddress.ip_address(lab.out(node, "nc -w 3 203.0.113.10 8080 </dev/null").strip().strip("[]"))
    if isinstance(seen, ipaddress.IPv6Address) and seen.ipv4_mapped:
        seen = seen.ipv4_mapped
    return str(seen)


def test_snat_hides_london_behind_public_address():
    # inet1 runs a tiny service that replies with the source address it sees
    assert _seen_source("lon-pc1") == "198.51.100.1"
    assert _seen_source("man-pc1") == "198.51.100.17"


def test_dnat_publishes_dmz_web_server():
    body = lab.out("inet1", "curl -sf -m 5 http://198.51.100.1/")
    assert "lon-dmz1" in body


def test_tunnel_mtu_and_pmtud():
    """wg0 has MTU 1420: 1392 bytes of ICMP payload + 28 header bytes fit with
    DF set; 1400 does not, and the sender gets told (Frag needed)."""
    assert lab.sh("lon-pc1", "ping -c 2 -M do -s 1392 -W 2 10.2.10.50").returncode == 0
    big = lab.sh("lon-pc1", "ping -c 2 -M do -s 1400 -W 2 10.2.10.50")
    assert big.returncode != 0
    assert re.search(r"(?i)frag needed|message too long|mtu", big.stdout + big.stderr), big.stdout + big.stderr


def test_tcp_mss_clamped_on_tunnel():
    """A full-size HTTP transfer across the tunnel works (MSS clamping), and
    the clamp rule is present in the running ruleset."""
    for node in ("lon-edge", "man-edge"):
        rules = lab.out(node, "nft list chain inet filter forward")
        assert "tcp option maxseg size set rt mtu" in rules
    lab.out("man-pc1", "curl -sf -m 10 -o /dev/null http://10.1.20.10/")
