"""Offline analysis of the generated FRR configs with Batfish.

What Batfish covers here and what it does not is listed in
docs/batfish-coverage.md. In short: control plane (OSPF, BGP, route policy)
and forwarding are modelled; nftables, WireGuard crypto, OSPF timers, the
OSPF default route and IPv6 are not, and are tested elsewhere.
"""

from __future__ import annotations

import re

import pytest
from pybatfish.datamodel import Interface

from . import checks


def test_configs_parse_with_only_known_gaps(bf, snapshot):
    checks.check_parse(bf, snapshot)


def test_no_undefined_references(bf, snapshot):
    checks.check_no_undefined_references(bf, snapshot)


def test_no_unused_structures(bf, snapshot):
    checks.check_no_unused_structures(bf, snapshot)


def test_ospf_adjacencies_compatible(bf, snapshot, data):
    checks.check_ospf(bf, snapshot, data)


def test_bgp_sessions_compatible_and_established(bf, snapshot, data):
    checks.check_bgp(bf, snapshot, data)


def test_no_unintended_default_routes(bf, snapshot, data):
    checks.check_default_routes(bf, snapshot, data)


def test_isp_receives_only_public_blocks(bf, snapshot, data):
    checks.check_isp_sees_only_public(bf, snapshot, data)


def test_route_maps_permit_exactly_the_expected_prefixes(bf, snapshot):
    checks.check_route_policies(bf, snapshot)


def test_vpn_carries_only_site_aggregates(bf, snapshot, data):
    checks.check_vpn_prefixes(bf, snapshot, data)


def test_remote_site_redistributed_into_ospf(bf, snapshot, data):
    checks.check_remote_site_in_igp(bf, snapshot, data)


def test_cross_site_path_uses_the_vpn(bf, snapshot):
    trace = checks.check_reachable(bf, snapshot, "lon-pc1", "10.2.10.50", via=["lon-fw", "lon-edge", "man-edge", "man-dist2"])
    edge_hop = next(h for h in trace.hops if h.node == "lon-edge")
    assert "wg0" in str(edge_hop), f"LON -> MAN should leave lon-edge on wg0:\n{edge_hop}"


def test_internal_networks_not_routable_from_internet(bf, snapshot):
    """No route exists from the internet to RFC 1918 space; the firewall is a
    second layer, not the only one."""
    for dst in ("10.1.20.10", "10.1.10.50", "10.2.10.50", "10.1.30.10"):
        checks.check_unreachable(bf, snapshot, "inet1", dst)


@pytest.mark.xfail(
    strict=True,
    reason="Batfish does not parse FRR `default-information originate`, so internal routers have no default route in the model (covered by tests/live)",
)
def test_users_reach_internet_in_model(bf, snapshot):
    checks.check_reachable(bf, snapshot, "lon-pc1", "203.0.113.10")


# --- failure analysis: what if a link goes down? ---------------------------------

MAN_INTERNAL_LINKS = [
    ("man-edge", "eth2", "man-dist1", "eth1"),
    ("man-edge", "eth3", "man-dist2", "eth1"),
    ("man-dist1", "eth2", "man-dist2", "eth2"),
]


@pytest.mark.parametrize("a,ai,b,bi", MAN_INTERNAL_LINKS, ids=[f"{a}:{ai}--{b}:{bi}" for a, ai, b, bi in MAN_INTERNAL_LINKS])
def test_manchester_survives_any_single_link_failure(bf, snapshot, a, ai, b, bi):
    name = f"fail-{a}-{ai}"
    bf.fork_snapshot(snapshot, name=name, deactivate_interfaces=[Interface(a, ai), Interface(b, bi)], overwrite=True)
    checks.check_reachable(bf, name, "lon-pc1", "10.2.10.50")


def test_vpn_is_a_single_point_of_failure(bf, snapshot):
    """Documented limitation: one tunnel, no backup path between the sites."""
    bf.fork_snapshot(
        snapshot, name="fail-vpn", deactivate_interfaces=[Interface("lon-edge", "wg0"), Interface("man-edge", "wg0")], overwrite=True
    )
    checks.check_unreachable(bf, "fail-vpn", "lon-pc1", "10.2.10.50")


# --- mutation tests: prove each check fails when it should ------------------------


def _mutate(data, node, pattern, repl, count=1):
    from netlab import render

    text = (render.GENERATED / "configs" / node / "frr.conf").read_text()
    new, n = re.subn(pattern, repl, text, count=count, flags=re.M)
    assert n == count, f"mutation pattern {pattern!r} did not match in {node}"
    return new


def test_mutation_ospf_area_mismatch_is_caught(bf, data, make_snapshot):
    cfg = _mutate(data, "man-dist1", r"(interface eth2\n(?: .*\n)*?) ip ospf area 0", r"\1 ip ospf area 1")
    snap = make_snapshot("mut-ospf-area", {"man-dist1": cfg})
    with pytest.raises(AssertionError, match="OSPF"):
        checks.check_ospf(bf, snap, data)


def test_mutation_route_leak_to_isp_is_caught(bf, data, make_snapshot):
    cfg = _mutate(
        data,
        "lon-edge",
        r"^route-map RM-LON-ISP-OUT permit 10\n match ip address prefix-list PL-LON-PUBLIC",
        "route-map RM-LON-ISP-OUT permit 10",
    )
    snap = make_snapshot("mut-leak", {"lon-edge": cfg})
    with pytest.raises(AssertionError, match="RM-LON-ISP-OUT"):
        checks.check_route_policies(bf, snap)
    # Defence in depth: the ISP's own inbound filter still stops the leak.
    checks.check_isp_sees_only_public(bf, snap, data)


def test_mutation_default_leaked_over_vpn_is_caught(bf, data, make_snapshot):
    cfg = _mutate(
        data,
        "lon-edge",
        r"^route-map RM-LON-VPN-OUT permit 10\n match ip address prefix-list PL-LON-SITE",
        "route-map RM-LON-VPN-OUT permit 10",
    )
    snap = make_snapshot("mut-vpn-default", {"lon-edge": cfg})
    with pytest.raises(AssertionError, match="RM-LON-VPN-OUT"):
        checks.check_route_policies(bf, snap)
    # man-edge's inbound VPN filter still keeps the default route out.
    checks.check_default_routes(bf, snap, data)


def test_mutation_both_vpn_filters_removed_is_caught(bf, data, make_snapshot):
    """With both sides' VPN filters gone, LON's default reaches MAN over the
    tunnel and the default-route check fails."""
    lon = _mutate(
        data,
        "lon-edge",
        r"^route-map RM-LON-VPN-OUT permit 10\n match ip address prefix-list PL-LON-SITE",
        "route-map RM-LON-VPN-OUT permit 10",
    )
    man = _mutate(
        data,
        "man-edge",
        r"^route-map RM-MAN-VPN-IN permit 10\n match ip address prefix-list PL-LON-SITE",
        "route-map RM-MAN-VPN-IN permit 10",
    )
    snap = make_snapshot("mut-vpn-both", {"lon-edge": lon, "man-edge": man})
    with pytest.raises(AssertionError, match="unexpected default routes|prefixes over the VPN"):
        checks.check_default_routes(bf, snap, data)
        checks.check_vpn_prefixes(bf, snap, data)


def test_mutation_wrong_remote_as_is_caught(bf, data, make_snapshot):
    cfg = _mutate(data, "man-edge", r"neighbor 192\.0\.2\.2 remote-as 64500", "neighbor 192.0.2.2 remote-as 64501")
    snap = make_snapshot("mut-remote-as", {"man-edge": cfg})
    with pytest.raises(AssertionError, match="BGP"):
        checks.check_bgp(bf, snap, data)


def test_mutation_undefined_route_map_is_caught(bf, data, make_snapshot):
    cfg = _mutate(data, "man-edge", r"route-map RM-MAN-VPN-IN in", "route-map RM-MAN-VPN-IN-TYPO in")
    snap = make_snapshot("mut-undefined", {"man-edge": cfg})
    with pytest.raises(AssertionError, match="undefined references"):
        checks.check_no_undefined_references(bf, snap)
