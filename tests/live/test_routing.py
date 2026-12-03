"""Control plane: OSPF, OSPFv3 and BGP state on the running routers."""

from __future__ import annotations

import ipaddress

import pytest

from netlab.render import expected_ospf6_neighbors, expected_ospf_neighbors

from . import lab

ROUTERS = sorted(n for n, v in lab.DATA["nodes"].items() if v["kind"] == "frr")
OSPF_ROUTERS = [n for n in ROUTERS if expected_ospf_neighbors(lab.DATA["nodes"][n])]
OSPF6_ROUTERS = [n for n in ROUTERS if expected_ospf6_neighbors(lab.DATA["nodes"][n])]


def ospf_peers(node: str) -> dict[str, str]:
    """router-id -> state for every OSPFv2 neighbour."""
    nbrs = lab.vtysh_json(node, "show ip ospf neighbor").get("neighbors", {})
    return {rid: entries[0].get("nbrState", entries[0].get("state", "")) for rid, entries in nbrs.items()}


def expected_ospf_peer_ids(node: str) -> set[str]:
    peers = set()
    for a, b in lab.DATA["links"]:
        for mine, other in ((a, b), (b, a)):
            n, i = mine.split(":")
            on, oi = other.split(":")
            if n == node:
                me = lab.DATA["nodes"][n]["interfaces"][i].get("ospf")
                them = lab.DATA["nodes"][on]["interfaces"][oi].get("ospf")
                if me and them and not me.get("passive"):
                    peers.add(lab.DATA["nodes"][on]["ospf"]["router_id"])
    return peers


@pytest.mark.parametrize("node", OSPF_ROUTERS)
def test_ospf_neighbours_full(node):
    want = expected_ospf_peer_ids(node)

    def check():
        got = ospf_peers(node)
        full = {rid for rid, state in got.items() if state.startswith("Full")}
        assert full == want, f"{node}: Full={sorted(full)} all={got} expected={sorted(want)}"
        return True

    lab.eventually(check, timeout=60, what=f"{node} OSPF adjacencies")


@pytest.mark.parametrize("node", OSPF6_ROUTERS)
def test_ospf6_neighbours_full(node):
    want = expected_ospf6_neighbors(lab.DATA["nodes"][node])

    def check():
        nbrs = lab.vtysh_json(node, "show ipv6 ospf6 neighbor").get("neighbors", [])
        full = [n for n in nbrs if n.get("state") == "Full"]
        assert len(full) == want, f"{node}: {nbrs}"
        return True

    lab.eventually(check, timeout=60, what=f"{node} OSPFv3 adjacencies")


# (node, neighbour address) -> prefixes that must be received after policy
EXPECTED_BGP_RECEIVED = {
    ("isp1", "192.0.2.1"): {"198.51.100.0/28"},
    ("isp1", "192.0.2.3"): {"198.51.100.16/28"},
    ("lon-edge", "192.0.2.0"): {"0.0.0.0/0", "203.0.113.0/24"},
    ("lon-edge", "172.16.0.1"): {"10.2.0.0/16"},
    ("man-edge", "192.0.2.2"): {"0.0.0.0/0", "203.0.113.0/24"},
    ("man-edge", "172.16.0.0"): {"10.1.0.0/16"},
}


@pytest.mark.parametrize("node,peer", sorted(EXPECTED_BGP_RECEIVED), ids=[f"{n}<-{p}" for n, p in sorted(EXPECTED_BGP_RECEIVED)])
def test_bgp_established_with_expected_prefixes(node, peer):
    want = EXPECTED_BGP_RECEIVED[(node, peer)]

    def check():
        summary = lab.vtysh_json(node, "show bgp ipv4 unicast summary")["peers"][peer]
        assert summary["state"] == "Established", f"{node} -> {peer}: {summary['state']}"
        routes = lab.vtysh_json(node, f"show bgp ipv4 unicast neighbors {peer} routes").get("routes", {})
        got = set(routes)
        assert got == want, f"{node} from {peer}: got {sorted(got)}, expected {sorted(want)}"
        return True

    lab.eventually(check, timeout=90, interval=2, what=f"{node} BGP from {peer}")


def test_every_configured_bgp_peer_is_tested():
    configured = {(n, nb["address"]) for n, v in lab.DATA["nodes"].items() for nb in v.get("bgp", {}).get("neighbors", [])}
    assert configured == set(EXPECTED_BGP_RECEIVED)


def route_protocols(node: str, prefix: str) -> set[str]:
    entries = lab.vtysh_json(node, f"show ip route {prefix}").get(prefix, [])
    return {e["protocol"] for e in entries if e.get("selected")}


@pytest.mark.parametrize(
    "node,protocol",
    [
        ("lon-edge", "bgp"),
        ("man-edge", "bgp"),  # learned from the ISP
        ("lon-fw", "ospf"),
        ("man-dist1", "ospf"),
        ("man-dist2", "ospf"),  # default-information originate
    ],
)
def test_default_route_source(node, protocol):
    lab.eventually(lambda: route_protocols(node, "0.0.0.0/0") == {protocol}, timeout=60, what=f"{node} default via {protocol}")


def test_isp_has_no_default_and_no_private_routes():
    routes = lab.vtysh_json("isp1", "show ip route")
    assert "0.0.0.0/0" not in routes
    mgmt = ipaddress.ip_network(lab.DATA["lab"]["mgmt"]["ipv4_subnet"])
    rfc1918 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    private = [
        p for p in routes if any(ipaddress.ip_network(p).subnet_of(n) for n in rfc1918) and not ipaddress.ip_network(p).subnet_of(mgmt)
    ]
    assert not private, f"isp1 knows private prefixes: {private}"


def test_remote_site_via_ospf_external():
    assert route_protocols("lon-fw", "10.2.0.0/16") == {"ospf"}
    assert route_protocols("man-dist2", "10.1.0.0/16") == {"ospf"}


def test_ospfv3_carries_ipv6():
    routes = lab.vtysh_json("lon-edge", "show ipv6 route")
    for prefix in ("2001:db8:10:10::/64", "2001:db8:10:20::/64"):
        assert any(e["protocol"] == "ospf6" and e.get("selected") for e in routes.get(prefix, [])), f"lon-edge: no OSPFv3 route to {prefix}"
    routes = lab.vtysh_json("lon-fw", "show ipv6 route")
    assert any(e["protocol"] == "ospf6" for e in routes.get("2001:db8:10:ffff::1/128", []))
