"""Load, validate and enrich the source of truth (sot/network.yaml).

Validation happens in two layers:

1. JSON Schema (schema/network.schema.json) checks structure and types.
2. ``semantic_errors`` checks the rules a schema cannot express, such as
   "both ends of a link are in the same subnet" or "OSPF timers match on both
   ends of a link". Batfish does not parse FRR OSPF timers, so this layer is
   the only offline check for that class of mistake.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOT = REPO_ROOT / "sot" / "network.yaml"
SCHEMA_PATH = REPO_ROOT / "schema" / "network.schema.json"

ROUTED_ROLES = {"isp", "edge", "firewall", "router"}


class ModelError(Exception):
    """Raised when the source of truth fails validation."""

    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


def load_yaml(path: Path | str = DEFAULT_SOT) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def schema_errors(data: dict[str, Any]) -> list[str]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    errors = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "<root>"
        errors.append(f"schema: {where}: {err.message}")
    return errors


def load(path: Path | str = DEFAULT_SOT) -> dict[str, Any]:
    """Load and fully validate the source of truth. Raises ModelError."""
    data = load_yaml(path)
    errors = schema_errors(data)
    if errors:
        raise ModelError(errors)
    errors = semantic_errors(data)
    if errors:
        raise ModelError(errors)
    return data


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def natural_key(name: str) -> list[Any]:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def iface(addr: str) -> ipaddress.IPv4Interface | ipaddress.IPv6Interface:
    return ipaddress.ip_interface(addr)


def subif_parts(ifname: str) -> tuple[str, int] | None:
    """'eth2.10' -> ('eth2', 10); 'eth1' -> None."""
    m = re.fullmatch(r"(eth\d+)\.(\d+)", ifname)
    return (m.group(1), int(m.group(2))) if m else None


def all_addresses(data: dict[str, Any]) -> Iterator[tuple[str, str, ipaddress._BaseAddress]]:
    """Yield (node, where, address) for every statically assigned address."""
    for name, node in data["nodes"].items():
        for fam in ("ipv4", "ipv6"):
            for cidr in node.get("loopback", {}).get(fam, []):
                yield name, "lo", iface(cidr).ip
        for ifname, i in node["interfaces"].items():
            for fam in ("ipv4", "ipv6"):
                if fam in i:
                    yield name, ifname, iface(i[fam]).ip
            for res in i.get("dhcp_server", {}).get("reservations", []):
                yield res["hostname"], f"dhcp-reservation@{name}:{ifname}", ipaddress.ip_address(res["ipv4"])


def address_owner(data: dict[str, Any]) -> dict[str, str]:
    return {str(addr): node for node, _where, addr in all_addresses(data)}


def link_peers(data: dict[str, Any]) -> dict[tuple[str, str], tuple[str, str]]:
    peers = {}
    for a, b in data["links"]:
        an, ai = a.split(":")
        bn, bi = b.split(":")
        peers[(an, ai)] = (bn, bi)
        peers[(bn, bi)] = (an, ai)
    return peers


def used_route_maps(node: dict[str, Any]) -> list[str]:
    names: set[str] = set()
    for nb in node.get("bgp", {}).get("neighbors", []):
        names.update([nb["route_map_in"], nb["route_map_out"]])
    rm = node.get("ospf", {}).get("redistribute_bgp_route_map")
    if rm:
        names.add(rm)
    return sorted(names)


def used_prefix_lists(data: dict[str, Any], node: dict[str, Any]) -> list[str]:
    names = set()
    for rm in used_route_maps(node):
        for entry in data["route_maps"].get(rm, []):
            if "match_prefix_list" in entry:
                names.add(entry["match_prefix_list"])
    return sorted(names)


def connected_networks(node: dict[str, Any]) -> list[ipaddress._BaseNetwork]:
    nets = []
    for fam in ("ipv4", "ipv6"):
        for cidr in node.get("loopback", {}).get(fam, []):
            nets.append(iface(cidr).network)
    for i in node["interfaces"].values():
        for fam in ("ipv4", "ipv6"):
            if fam in i:
                nets.append(iface(i[fam]).network)
    return nets


# --------------------------------------------------------------------------
# semantic checks
# --------------------------------------------------------------------------


def semantic_errors(data: dict[str, Any]) -> list[str]:  # noqa: C901 - a flat list of checks reads best
    errs: list[str] = []
    nodes = data["nodes"]
    sites = data["sites"]
    vlans = {(v["site"], v["id"]): v for v in data["vlans"]}
    peers = link_peers(data)

    # --- links ------------------------------------------------------------
    seen_endpoints: Counter[str] = Counter()
    for a, b in data["links"]:
        for ep in (a, b):
            seen_endpoints[ep] += 1
            n, i = ep.split(":")
            if n not in nodes:
                errs.append(f"link {a} -- {b}: unknown node {n}")
            elif i not in nodes[n]["interfaces"]:
                errs.append(f"link {a} -- {b}: {n} has no interface {i}")
    for ep, count in seen_endpoints.items():
        if count > 1:
            errs.append(f"interface {ep} is used by {count} links")
    if errs:
        return errs  # the remaining checks assume a consistent topology

    for a, b in data["links"]:
        an, ai = a.split(":")
        bn, bi = b.split(":")
        ia, ib = nodes[an]["interfaces"][ai], nodes[bn]["interfaces"][bi]
        for fam in ("ipv4", "ipv6"):
            if fam in ia and fam in ib:
                na, nb = iface(ia[fam]), iface(ib[fam])
                if na.network != nb.network:
                    errs.append(f"link {a} -- {b}: {fam} {na} and {nb} are in different subnets")
                if na.ip == nb.ip:
                    errs.append(f"link {a} -- {b}: both ends use {na.ip}")
        for proto in ("ospf", "ospf6"):
            oa, ob = ia.get(proto), ib.get(proto)
            both_routers = {nodes[an]["role"], nodes[bn]["role"]} <= ROUTED_ROLES
            if both_routers and bool(oa) != bool(ob):
                errs.append(f"link {a} -- {b}: {proto} enabled on one end only")
            if oa and ob:
                for key in ("area", "network", "hello", "dead"):
                    if oa.get(key) != ob.get(key):
                        errs.append(f"link {a} -- {b}: {proto} {key} mismatch ({oa.get(key)} vs {ob.get(key)})")
                if oa.get("passive") or ob.get("passive"):
                    errs.append(f"link {a} -- {b}: {proto} is passive on a transit link")

    # --- addresses ----------------------------------------------------------
    owners: dict[str, list[str]] = {}
    for name, where, addr in all_addresses(data):
        owners.setdefault(str(addr), []).append(f"{name}:{where}")
    for addr, users in owners.items():
        if len(users) > 1:
            errs.append(f"address {addr} assigned more than once: {', '.join(users)}")

    mgmt_net = ipaddress.ip_network(data["lab"]["mgmt"]["ipv4_subnet"])
    mgmt_seen: Counter[str] = Counter(n["mgmt_ipv4"] for n in nodes.values())
    for name, node in nodes.items():
        if ipaddress.ip_address(node["mgmt_ipv4"]) not in mgmt_net:
            errs.append(f"{name}: mgmt_ipv4 {node['mgmt_ipv4']} outside {mgmt_net}")
    for addr, count in mgmt_seen.items():
        if count > 1:
            errs.append(f"mgmt address {addr} used by {count} nodes")

    # --- per node -----------------------------------------------------------
    router_ids: dict[str, str] = {}
    for name, node in nodes.items():
        if node["site"] not in sites:
            errs.append(f"{name}: unknown site {node['site']}")
            continue
        routed = node["role"] in ROUTED_ROLES
        if routed and node["kind"] != "frr":
            errs.append(f"{name}: role {node['role']} needs kind frr")
        if not routed and node["kind"] != "host":
            errs.append(f"{name}: role {node['role']} needs kind host")

        for ifname, i in node["interfaces"].items():
            sub = subif_parts(ifname)
            if sub:
                parent, vid = sub
                if parent not in node["interfaces"]:
                    errs.append(f"{name}:{ifname}: parent {parent} is not defined")
                vlan = vlans.get((node["site"], vid))
                if not vlan:
                    errs.append(f"{name}:{ifname}: VLAN {vid} is not defined for site {node['site']}")
                else:
                    for fam in ("ipv4", "ipv6"):
                        if fam in i:
                            if fam not in vlan:
                                errs.append(f"{name}:{ifname}: VLAN {vid} has no {fam} subnet")
                            elif iface(i[fam]).network != ipaddress.ip_network(vlan[fam]):
                                errs.append(f"{name}:{ifname}: {i[fam]} not in VLAN {vid} subnet {vlan[fam]}")
            if not sub and not ifname.startswith("wg") and (name, ifname) not in peers:
                errs.append(f"{name}:{ifname}: interface is not attached to any link")
            for gw_key, fam in (("gateway4", "ipv4"), ("gateway6", "ipv6")):
                if gw_key in i:
                    if fam not in i:
                        errs.append(f"{name}:{ifname}: {gw_key} without {fam} address")
                    elif ipaddress.ip_address(i[gw_key]) not in iface(i[fam]).network:
                        errs.append(f"{name}:{ifname}: {gw_key} {i[gw_key]} outside {i[fam]}")
                    elif i[gw_key] not in owners:
                        errs.append(f"{name}:{ifname}: {gw_key} {i[gw_key]} is not assigned to any node")
            if (i.get("ospf") or i.get("ospf6")) and not routed:
                errs.append(f"{name}:{ifname}: OSPF on a non-router node")
            if i.get("ospf") and "ospf" not in node:
                errs.append(f"{name}:{ifname}: OSPF interface but no ospf process")
            if i.get("ospf6") and "ospf6" not in node:
                errs.append(f"{name}:{ifname}: OSPFv3 interface but no ospf6 process")
            if i.get("ra") and "ipv6" not in i:
                errs.append(f"{name}:{ifname}: router advertisements need an IPv6 address")
            if i.get("slaac") and node["role"] not in ("client", "server", "monitor"):
                errs.append(f"{name}:{ifname}: SLAAC is for hosts only")
            if "dhcp_server" in i:
                errs.extend(_dhcp_errors(name, ifname, i, owners))
            if node["role"] == "switch":
                errs.extend(_switch_port_errors(name, ifname, i, node, vlans, nodes, peers))

        for proc in ("ospf", "ospf6"):
            if proc in node:
                rid = node[proc]["router_id"]
                if rid in router_ids and router_ids[rid] != name:
                    errs.append(f"{name}: {proc} router-id {rid} already used by {router_ids[rid]}")
                router_ids[rid] = name

        for sr in node.get("static_routes", []):
            if sr["nexthop"] != "blackhole":
                nh = ipaddress.ip_address(sr["nexthop"])
                if not any(nh in n for n in connected_networks(node)):
                    errs.append(f"{name}: static route {sr['prefix']} next hop {nh} is not on a connected subnet")

        if "bgp" in node:
            errs.extend(_bgp_errors(data, name, node))
        if "wireguard" in node:
            errs.extend(_wireguard_errors(data, name, node))
        if "firewall" in node:
            errs.extend(_firewall_errors(name, node))
        if "nat" in node:
            mine = {str(a) for n, _w, a in all_addresses(data) if n == name}
            for s in node["nat"].get("snat", []):
                if s["to"] not in mine:
                    errs.append(f"{name}: SNAT address {s['to']} is not configured on the node")
            for d in node["nat"].get("dnat", []):
                if d["destination"] not in mine:
                    errs.append(f"{name}: DNAT address {d['destination']} is not configured on the node")
                if d["to"] not in owners:
                    errs.append(f"{name}: DNAT target {d['to']} is not assigned to any node")
        if "edge_filter" in node:
            for ifn in node["edge_filter"]["inside_interfaces"]:
                if ifn not in node["interfaces"]:
                    errs.append(f"{name}: edge_filter inside interface {ifn} does not exist")
        for rm in used_route_maps(node):
            if rm not in data["route_maps"]:
                errs.append(f"{name}: route-map {rm} is not defined")
        for rm in used_route_maps(node):
            for entry in data["route_maps"].get(rm, []):
                pl = entry.get("match_prefix_list")
                if pl and pl not in data["prefix_lists"]:
                    errs.append(f"route-map {rm}: prefix-list {pl} is not defined")
        if node.get("services") and "web" in node["services"] and "web_content" not in node:
            errs.append(f"{name}: web service without web_content")

    # --- services -------------------------------------------------------------
    for key in ("dns", "ntp", "monitoring"):
        server = data[key]["server"] if key != "monitoring" else data[key]["node"]
        if server not in nodes:
            errs.append(f"{key}: server {server} is not a node")
    if data["dns"]["server"] in nodes and "dns" not in nodes[data["dns"]["server"]].get("services", []):
        errs.append("dns: server node does not run the dns service")
    if data["ntp"]["server"] in nodes and "ntp" not in nodes[data["ntp"]["server"]].get("services", []):
        errs.append("ntp: server node does not run the ntp service")
    mon = data["monitoring"]["node"]
    if mon in nodes and not {"prometheus", "blackbox"} <= set(nodes[mon].get("services", [])):
        errs.append("monitoring: node must run prometheus and blackbox")
    for rec in data["dns"]["records"]:
        for addr in rec["addresses"]:
            if str(ipaddress.ip_address(addr)) not in owners:
                errs.append(f"dns record {rec['name']}: {addr} is not assigned to any node")
    for t in data["monitoring"]["icmp_targets"]:
        if str(ipaddress.ip_address(t["address"])) not in owners:
            errs.append(f"monitoring target {t['name']}: {t['address']} is not assigned to any node")

    # --- prefix lists -----------------------------------------------------------
    for pl_name, entries in data["prefix_lists"].items():
        seqs = [e["seq"] for e in entries]
        if len(seqs) != len(set(seqs)):
            errs.append(f"prefix-list {pl_name}: duplicate sequence numbers")
        for e in entries:
            plen = ipaddress.ip_network(e["prefix"]).prefixlen
            if "le" in e and e["le"] < plen:
                errs.append(f"prefix-list {pl_name} seq {e['seq']}: le {e['le']} shorter than /{plen}")
    for rm_name, entries in data["route_maps"].items():
        seqs = [e["seq"] for e in entries]
        if len(seqs) != len(set(seqs)):
            errs.append(f"route-map {rm_name}: duplicate sequence numbers")
    return errs


def _dhcp_errors(name: str, ifname: str, i: dict, owners: dict[str, str]) -> list[str]:
    errs = []
    d = i["dhcp_server"]
    if "ipv4" not in i:
        return [f"{name}:{ifname}: DHCP server on an interface without IPv4"]
    net = iface(i["ipv4"]).network
    gw = iface(i["ipv4"]).ip
    lo, hi = (ipaddress.ip_address(x) for x in d["range"])
    if lo not in net or hi not in net or lo > hi:
        errs.append(f"{name}:{ifname}: DHCP range {lo}-{hi} invalid for {net}")
    if lo <= gw <= hi:
        errs.append(f"{name}:{ifname}: gateway {gw} inside the DHCP range")
    for r in d.get("reservations", []):
        ip = ipaddress.ip_address(r["ipv4"])
        if ip not in net:
            errs.append(f"{name}:{ifname}: reservation {ip} outside {net}")
        if lo <= ip <= hi:
            errs.append(f"{name}:{ifname}: reservation {ip} inside the dynamic range")
    for srv in d["dns"] + d.get("ntp", []):
        if srv not in owners:
            errs.append(f"{name}:{ifname}: DHCP option server {srv} is not assigned to any node")
    return errs


def _switch_port_errors(name, ifname, i, node, vlans, nodes, peers) -> list[str]:
    errs = []
    if "bridge" not in node:
        return [f"{name}: switch without bridge definition"]
    mode = i.get("mode")
    if mode is None:
        return [f"{name}:{ifname}: switch port needs a mode"]
    wanted = [i["vlan"]] if mode == "access" else i.get("vlans", [])
    if mode == "access" and "vlan" not in i:
        errs.append(f"{name}:{ifname}: access port without vlan")
    if mode == "trunk" and not wanted:
        errs.append(f"{name}:{ifname}: trunk without vlans")
    for vid in wanted:
        if (node["site"], vid) not in vlans:
            errs.append(f"{name}:{ifname}: VLAN {vid} not defined for site {node['site']}")
    if mode == "trunk" and (name, ifname) in peers:
        pn, pi = peers[(name, ifname)]
        subs = {f"{pi}.{vid}" for vid in wanted}
        missing = sorted(subs - set(nodes[pn]["interfaces"]))
        if missing:
            errs.append(f"{name}:{ifname}: trunk peer {pn} lacks subinterfaces {', '.join(missing)}")
    return errs


def _bgp_errors(data: dict, name: str, node: dict) -> list[str]:
    errs = []
    nodes = data["nodes"]
    bgp = node["bgp"]
    if bgp["asn"] != data["sites"][node["site"]]["asn"]:
        errs.append(f"{name}: BGP AS {bgp['asn']} differs from site AS {data['sites'][node['site']]['asn']}")
    my_addrs = {str(a) for n, _w, a in all_addresses(data) if n == name}
    for nb in bgp["neighbors"]:
        peer = nodes.get(nb["peer"])
        if not peer:
            errs.append(f"{name}: BGP neighbor {nb['address']} peer {nb['peer']} is not a node")
            continue
        peer_addrs = {str(a) for n, _w, a in all_addresses(data) if n == nb["peer"]}
        if nb["address"] not in peer_addrs:
            errs.append(f"{name}: BGP neighbor {nb['address']} is not an address of {nb['peer']}")
        if "bgp" not in peer:
            errs.append(f"{name}: BGP peer {nb['peer']} has no BGP process")
            continue
        if nb["remote_as"] != peer["bgp"]["asn"]:
            errs.append(f"{name}: neighbor {nb['address']} remote-as {nb['remote_as']} but {nb['peer']} is AS {peer['bgp']['asn']}")
        back = [p for p in peer["bgp"]["neighbors"] if p["peer"] == name]
        if not back:
            errs.append(f"{name}: {nb['peer']} has no BGP neighbor statement back to {name}")
        elif back[0]["address"] not in my_addrs:
            errs.append(f"{nb['peer']}: BGP neighbor {back[0]['address']} is not an address of {name}")
        elif back[0]["remote_as"] != bgp["asn"]:
            errs.append(f"{nb['peer']}: neighbor {back[0]['address']} remote-as {back[0]['remote_as']} but {name} is AS {bgp['asn']}")
        if back and "timers" in nb and back[0].get("timers") != nb["timers"]:
            errs.append(f"{name}: BGP timers to {nb['peer']} differ from the peer's side")
        if back and nb.get("ttl_security") != back[0].get("ttl_security"):
            errs.append(f"{name}: ttl-security must be enabled on both sides of the session with {nb['peer']}")
    statics = {sr["prefix"] for sr in node.get("static_routes", [])}
    connected = {str(n) for n in connected_networks(node)}
    for prefix in bgp.get("originate", []):
        if prefix not in statics and prefix not in connected:
            errs.append(f"{name}: BGP network {prefix} has no matching static or connected route")
    return errs


def _wireguard_errors(data: dict, name: str, node: dict) -> list[str]:
    errs = []
    wg = node["wireguard"]
    peer = data["nodes"].get(wg["peer"])
    if wg["interface"] not in node["interfaces"]:
        errs.append(f"{name}: WireGuard interface {wg['interface']} has no interface entry")
    if wg["underlay_interface"] not in node["interfaces"]:
        errs.append(f"{name}: WireGuard underlay {wg['underlay_interface']} does not exist")
    if not peer or "wireguard" not in peer:
        return errs + [f"{name}: WireGuard peer {wg['peer']} has no WireGuard config"]
    pwg = peer["wireguard"]
    if pwg["peer"] != name:
        errs.append(f"{name}: WireGuard peer {wg['peer']} points at {pwg['peer']}")
    ep_ip, ep_port = wg["endpoint"].split(":")
    underlay = peer["interfaces"].get(pwg["underlay_interface"], {})
    if "ipv4" not in underlay or str(iface(underlay["ipv4"]).ip) != ep_ip:
        errs.append(f"{name}: WireGuard endpoint {ep_ip} is not {wg['peer']}'s underlay address")
    if int(ep_port) != pwg["listen_port"]:
        errs.append(f"{name}: WireGuard endpoint port {ep_port} != peer listen port {pwg['listen_port']}")
    tunnel_net = iface(node["interfaces"][wg["interface"]]["ipv4"]).network
    allowed = [ipaddress.ip_network(a) for a in wg["allowed_ips"]]
    if tunnel_net not in allowed:
        errs.append(f"{name}: WireGuard allowed_ips must include the tunnel subnet {tunnel_net}")
    peer_site = data["sites"][peer["site"]].get("aggregate_v4")
    if peer_site and ipaddress.ip_network(peer_site) not in allowed:
        errs.append(f"{name}: WireGuard allowed_ips must include the peer site {peer_site}")
    return errs


def _firewall_errors(name: str, node: dict) -> list[str]:
    errs = []
    fw = node["firewall"]
    zones = fw["zones"]
    groups = fw.get("address_groups", {})
    zone_of: dict[str, str] = {}
    for zone, ifs in zones.items():
        for ifn in ifs:
            if ifn not in node["interfaces"]:
                errs.append(f"{name}: zone {zone} lists unknown interface {ifn}")
            if ifn in zone_of:
                errs.append(f"{name}: interface {ifn} is in zones {zone_of[ifn]} and {zone}")
            zone_of[ifn] = zone
    for ifn, i in node["interfaces"].items():
        if ("ipv4" in i or "ipv6" in i) and ifn not in zone_of:
            errs.append(f"{name}: routed interface {ifn} is not in any firewall zone")
    names = Counter(r["name"] for r in fw["rules"])
    for rname, count in names.items():
        if count > 1:
            errs.append(f"{name}: firewall rule name {rname} used {count} times")
    for r in fw["rules"]:
        for key in ("from", "to"):
            vals = r[key] if isinstance(r[key], list) else [r[key]]
            for z in vals:
                if z != "any" and z not in zones:
                    errs.append(f"{name}: rule {r['name']} {key} unknown zone {z}")
                if z == "any" and key == "from":
                    errs.append(f"{name}: rule {r['name']} must name a source zone")
        for key in ("src", "dst"):
            if key in r and r[key] not in groups:
                errs.append(f"{name}: rule {r['name']} {key} unknown address group {r[key]}")
        if "dport" in r and r.get("proto") not in ("tcp", "udp"):
            errs.append(f"{name}: rule {r['name']} has dport without tcp/udp")
    return errs
