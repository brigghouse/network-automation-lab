"""Reusable Batfish assertions.

Each check takes a session and a snapshot name and raises AssertionError on
failure. The tests run them against the real snapshot, and the mutation
tests run them against deliberately broken snapshots to prove they fail.
"""

from __future__ import annotations

import ipaddress
import re

from netlab import model as m

PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")]

# FRR syntax that Batfish (Cumulus/FRR grammar) does not parse yet. Each entry
# is explained in docs/batfish-coverage.md and covered by another test layer.
KNOWN_UNSUPPORTED = [
    r"^ip ospf (hello|dead)-interval \d+$",  # timers: SoT semantic check + live OSPF test
    r"^neighbor \S+ ttl-security hops 1$",  # GTSM: live BGP test
    r"^neighbor \S+ maximum-prefix \d+$",  # max-prefix: live BGP test
    r"^default-information originate$",  # OSPF default: live routing test
    r"^router ospf6$",  # OSPFv3: live tests only
    r"^ospf6 router-id \S+$",
    r"^ipv6 ospf6 (area \S+|cost \d+|network point-to-point|passive)$",
    r"^ipv6 nd prefix \S+$",  # SLAAC: live IPv6 test
    r"^ipv6 nd ra-interval \d+$",
    r"^no ipv6 nd suppress-ra$",
]


def nh_ip(next_hop) -> str | None:
    """Batfish returns next hops as objects; return the IP for 'ip x.x.x.x' hops."""
    ip = getattr(next_hop, "ip", None)
    return str(ip) if ip else None


def frr_nodes(data):
    return sorted(n for n, v in data["nodes"].items() if v["kind"] == "frr")


def check_parse(bf, snapshot):
    status = bf.q.fileParseStatus().answer(snapshot=snapshot).frame()
    failed = status[~status.Status.isin(["PASSED", "PARTIALLY_UNRECOGNIZED"])]
    assert failed.empty, f"files Batfish could not parse:\n{failed}"
    issues = bf.q.initIssues().answer(snapshot=snapshot).frame()
    unexpected = []
    for _, row in issues.iterrows():
        text = (row.Line_Text or "").strip()
        if row.Type == "Parse warning" and any(re.match(p, text) for p in KNOWN_UNSUPPORTED):
            continue
        unexpected.append(f"{row.Type}: {row.Details} | {text}")
    assert not unexpected, "unexpected Batfish issues:\n" + "\n".join(unexpected)


def check_no_undefined_references(bf, snapshot):
    df = bf.q.undefinedReferences().answer(snapshot=snapshot).frame()
    assert df.empty, f"undefined references:\n{df}"


def check_no_unused_structures(bf, snapshot):
    df = bf.q.unusedStructures().answer(snapshot=snapshot).frame()
    assert df.empty, f"unused structures:\n{df}"


def expected_ospf_adjacencies(data):
    adj = set()
    for a, b in data["links"]:
        an, ai = a.split(":")
        bn, bi = b.split(":")
        ia, ib = data["nodes"][an]["interfaces"][ai], data["nodes"][bn]["interfaces"][bi]
        if ia.get("ospf") and ib.get("ospf") and not ia["ospf"].get("passive"):
            adj.add((f"{an}[{ai}]", f"{bn}[{bi}]"))
            adj.add((f"{bn}[{bi}]", f"{an}[{ai}]"))
    return adj


def check_ospf(bf, snapshot, data):
    df = bf.q.ospfSessionCompatibility().answer(snapshot=snapshot).frame()
    bad = df[df.Session_Status != "ESTABLISHED"]
    assert bad.empty, f"OSPF sessions not compatible:\n{bad[['Interface', 'Remote_Interface', 'Session_Status']]}"
    got = {(str(r.Interface), str(r.Remote_Interface)) for r in df.itertuples()}
    want = expected_ospf_adjacencies(data)
    assert got == want, f"OSPF adjacencies differ from the SoT. missing={sorted(want - got)} extra={sorted(got - want)}"


def expected_bgp_sessions(data):
    sessions = set()
    for name, node in data["nodes"].items():
        for nb in node.get("bgp", {}).get("neighbors", []):
            sessions.add((name, nb["peer"], nb["address"]))
    return sessions


def check_bgp(bf, snapshot, data):
    compat = bf.q.bgpSessionCompatibility().answer(snapshot=snapshot).frame()
    bad = compat[compat.Configured_Status != "UNIQUE_MATCH"]
    assert bad.empty, f"BGP sessions misconfigured:\n{bad[['Node', 'Remote_IP', 'Configured_Status']]}"
    status = bf.q.bgpSessionStatus().answer(snapshot=snapshot).frame()
    down = status[status.Established_Status != "ESTABLISHED"]
    assert down.empty, f"BGP sessions that would not establish:\n{down[['Node', 'Remote_IP', 'Established_Status']]}"
    got = {(r.Node, r.Remote_Node, str(r.Remote_IP)) for r in status.itertuples()}
    assert got == expected_bgp_sessions(data)


def check_default_routes(bf, snapshot, data):
    """0.0.0.0/0 may only exist on the edges, learned by BGP from the ISP.

    Internal routers get their default from OSPF (default-information
    originate), which Batfish does not model; the live tests cover that.
    """
    routers = frr_nodes(data)
    df = bf.q.routes(nodes="/" + "|".join(routers) + "/", network="0.0.0.0/0").answer(snapshot=snapshot).frame()
    isp_addrs = {nb["address"] for n in data["nodes"].values() for nb in n.get("bgp", {}).get("neighbors", []) if nb["peer"] == "isp1"}
    got = {(r.Node, r.Protocol, nh_ip(r.Next_Hop)) for r in df.itertuples()}
    want = {
        (n, "bgp", nb["address"]) for n in routers for nb in data["nodes"][n].get("bgp", {}).get("neighbors", []) if nb["peer"] == "isp1"
    }
    assert got == want, f"unexpected default routes: {sorted(got - want)}; missing: {sorted(want - got)} (ISP peers {sorted(isp_addrs)})"


def check_isp_sees_only_public(bf, snapshot, data):
    df = bf.q.routes(nodes="isp1", protocols="bgp").answer(snapshot=snapshot).frame()
    got = {str(r.Network) for r in df.itertuples()}
    want = {s["public_v4"] for s in data["sites"].values() if "public_v4" in s}
    leaked = sorted(n for n in got if any(ipaddress.ip_network(n).subnet_of(p) for p in PRIVATE))
    assert not leaked, f"private prefixes leaked to the ISP: {leaked}"
    assert got == want, f"ISP BGP table {sorted(got)} != site public blocks {sorted(want)}"


def check_vpn_prefixes(bf, snapshot, data):
    """Over the WireGuard tunnel each edge learns exactly the other site's aggregate."""
    for name, node in data["nodes"].items():
        wg = node.get("wireguard")
        if not wg:
            continue
        peer_tunnel_ip = next(nb["address"] for nb in node["bgp"]["neighbors"] if nb["peer"] == wg["peer"])
        df = bf.q.routes(nodes=name, protocols="bgp").answer(snapshot=snapshot).frame()
        got = {str(r.Network) for r in df.itertuples() if nh_ip(r.Next_Hop) == peer_tunnel_ip}
        want = {data["sites"][data["nodes"][wg["peer"]]["site"]]["aggregate_v4"]}
        assert got == want, f"{name}: prefixes over the VPN {sorted(got)} != {sorted(want)}"


def check_remote_site_in_igp(bf, snapshot, data):
    """Each internal router knows the other site's /16 via OSPF (redistributed at the edge)."""
    for name, node in data["nodes"].items():
        if node["role"] not in ("firewall", "router"):
            continue
        other = [s["aggregate_v4"] for k, s in data["sites"].items() if k not in (node["site"], "isp") and "aggregate_v4" in s]
        df = bf.q.routes(nodes=name).answer(snapshot=snapshot).frame()
        routes = {(str(r.Network), r.Protocol) for r in df.itertuples()}
        for prefix in other:
            assert (prefix, "ospfE2") in routes, f"{name} has no OSPF E2 route to {prefix}"


def traceroute(bf, snapshot, src_host, dst_ip, dport=80):
    from pybatfish.datamodel import HeaderConstraints

    ans = (
        bf.q.traceroute(
            startLocation=src_host,
            headers=HeaderConstraints(dstIps=dst_ip, ipProtocols="tcp", dstPorts=str(dport)),
        )
        .answer(snapshot=snapshot)
        .frame()
    )
    return ans.Traces[0]


def check_reachable(bf, snapshot, src_host, dst_ip, via=None):
    traces = traceroute(bf, snapshot, src_host, dst_ip)
    ok = [t for t in traces if t.disposition in ("ACCEPTED", "DELIVERED_TO_SUBNET", "EXITS_NETWORK")]
    assert ok, f"{src_host} -> {dst_ip}: {[t.disposition for t in traces]}\n{traces[0]}"
    if via:
        hops = [h.node for h in ok[0].hops]
        for v in via:
            assert v in hops, f"{src_host} -> {dst_ip} does not pass {v}: {hops}"
    return ok[0]


def check_unreachable(bf, snapshot, src_host, dst_ip):
    traces = traceroute(bf, snapshot, src_host, dst_ip)
    ok = [t for t in traces if t.disposition in ("ACCEPTED", "DELIVERED_TO_SUBNET")]
    assert not ok, f"{src_host} -> {dst_ip} is reachable but should not be:\n{ok[0]}"
    return traces


def is_private(prefix: str) -> bool:
    return any(ipaddress.ip_network(prefix).subnet_of(p) for p in PRIVATE)


__all__ = [name for name in dir() if name.startswith("check_")] + ["m"]


# Route-policy unit tests: which candidate prefixes each route-map permits.
CANDIDATES = [
    "0.0.0.0/0",
    "10.1.0.0/16",
    "10.1.10.0/24",
    "10.2.0.0/16",
    "172.16.0.0/31",
    "192.168.1.0/24",
    "198.51.100.0/28",
    "198.51.100.16/28",
    "203.0.113.0/24",
]
EXPECTED_PERMITS = {
    ("isp1", "RM-FROM-LON"): {"198.51.100.0/28"},
    ("isp1", "RM-FROM-MAN"): {"198.51.100.16/28"},
    ("isp1", "RM-TO-CUSTOMER"): {"203.0.113.0/24"},
    ("lon-edge", "RM-LON-ISP-IN"): {"0.0.0.0/0", "203.0.113.0/24"},
    ("lon-edge", "RM-LON-ISP-OUT"): {"198.51.100.0/28"},
    ("lon-edge", "RM-LON-VPN-IN"): {"10.2.0.0/16"},
    ("lon-edge", "RM-LON-VPN-OUT"): {"10.1.0.0/16"},
    ("lon-edge", "RM-LON-BGP-TO-OSPF"): {"10.2.0.0/16"},
    ("man-edge", "RM-MAN-ISP-IN"): {"0.0.0.0/0", "203.0.113.0/24"},
    ("man-edge", "RM-MAN-ISP-OUT"): {"198.51.100.16/28"},
    ("man-edge", "RM-MAN-VPN-IN"): {"10.1.0.0/16"},
    ("man-edge", "RM-MAN-VPN-OUT"): {"10.2.0.0/16"},
    ("man-edge", "RM-MAN-BGP-TO-OSPF"): {"10.1.0.0/16"},
}


def check_route_policies(bf, snapshot, expected=None):
    from pybatfish.datamodel.route import BgpRoute

    routes = [BgpRoute(network=p, originatorIp="0.0.0.0", originType="igp", protocol="bgp") for p in CANDIDATES]
    problems = []
    for (node, policy), want in sorted((expected or EXPECTED_PERMITS).items()):
        df = bf.q.testRoutePolicies(nodes=node, policies=policy, direction="in", inputRoutes=routes).answer(snapshot=snapshot).frame()
        got = {r.Input_Route.network for r in df.itertuples() if r.Action == "PERMIT"}
        if got != want:
            problems.append(f"{node} {policy}: permits {sorted(got)}, expected {sorted(want)}")
    assert not problems, "route policy mismatch:\n" + "\n".join(problems)
