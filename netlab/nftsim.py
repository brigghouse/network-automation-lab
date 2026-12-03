"""Evaluate a packet against an nftables ruleset, offline.

Batfish cannot read nftables, so this module fills that gap for the zone
firewall. It does not parse nft syntax itself: it reads the JSON that the
real `nft` binary produces after loading the ruleset into the kernel
(`nft -j list ruleset` inside a throwaway network namespace). What is tested
is therefore what the kernel accepted, not what we think the template says.

Scope is deliberately small: the expressions this lab uses. Anything else
raises UnsupportedExpression instead of being silently treated as a match,
so a new kind of rule cannot make a test pass by accident.
"""

from __future__ import annotations

import ipaddress
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any


class UnsupportedExpression(Exception):
    pass


L4_NAMES = {"tcp": "tcp", "udp": "udp", "icmp": "icmp", "icmpv6": "ipv6-icmp", "ospf": "ospf"}


@dataclass
class Packet:
    iifname: str
    oifname: str
    src: str
    dst: str
    proto: str  # tcp | udp | icmp | icmpv6
    dport: int | None = None
    icmp_type: str = "echo-request"
    ct_state: str = "new"
    ct_status: set[str] = field(default_factory=set)
    tcp_flags: set[str] = field(default_factory=lambda: {"syn"})

    @property
    def family(self) -> int:
        return ipaddress.ip_address(self.src).version


@dataclass
class Verdict:
    action: str  # accept | drop | reject
    rule: str  # rule comment, or "policy"
    index: int | None


def load_ruleset(path: str) -> list[dict[str, Any]]:
    """Load an nft file into a throwaway netns and return the kernel's JSON view."""
    cmd = ["unshare", "--net", "sh", "-c", f"nft -f '{path}' && nft -j list ruleset"]
    if shutil.which("unshare") is None or shutil.which("nft") is None:
        raise RuntimeError("needs unshare and nft")
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["nftables"]


def _value_matches(value: Any, right: Any) -> bool:
    """Compare a scalar packet value with an nft right-hand side."""
    if isinstance(right, dict) and "set" in right:
        return any(_value_matches(value, r) for r in right["set"])
    if isinstance(right, list):
        return any(_value_matches(value, r) for r in right)
    if isinstance(right, dict) and "prefix" in right:
        p = right["prefix"]
        try:
            return ipaddress.ip_address(value) in ipaddress.ip_network(f"{p['addr']}/{p['len']}", strict=False)
        except ValueError:
            return False
    if isinstance(right, dict) and "range" in right:
        lo, hi = right["range"]
        try:
            v = ipaddress.ip_address(value)
            return ipaddress.ip_address(lo) <= v <= ipaddress.ip_address(hi)
        except ValueError:
            return lo <= value <= hi
    if isinstance(right, dict):
        raise UnsupportedExpression(f"right-hand side {right}")
    if isinstance(value, str) and isinstance(right, str) and _is_ip(value) and _is_ip(right):
        return ipaddress.ip_address(value) == ipaddress.ip_address(right)
    return value == right


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def _match(expr: dict[str, Any], pkt: Packet) -> bool:
    op = expr["op"]
    left, right = expr["left"], expr["right"]
    if "meta" in left:
        key = left["meta"]["key"]
        if key == "iifname":
            value = pkt.iifname
        elif key == "oifname":
            value = pkt.oifname
        elif key == "l4proto":
            value = L4_NAMES[pkt.proto]
        elif key == "nfproto":
            value = "ipv4" if pkt.family == 4 else "ipv6"
        else:
            raise UnsupportedExpression(f"meta {key}")
    elif "ct" in left:
        key = left["ct"]["key"]
        if key == "state":
            states = right if isinstance(right, list) else [right]
            hit = pkt.ct_state in states
            return hit if op in ("in", "==") else not hit
        if key == "status":
            statuses = right if isinstance(right, list) else [right]
            hit = any(s in pkt.ct_status for s in statuses)
            return hit if op in ("in", "==") else not hit
        raise UnsupportedExpression(f"ct {key}")
    elif "payload" in left:
        proto, fld = left["payload"]["protocol"], left["payload"]["field"]
        # implicit dependencies: matching a header field implies that header
        if proto == "ip":
            if pkt.family != 4:
                return False
        elif proto == "ip6":
            if pkt.family != 6:
                return False
        elif proto in ("tcp", "udp", "icmp", "icmpv6"):
            if pkt.proto != proto:
                return False
        elif proto == "th":
            if pkt.proto not in ("tcp", "udp"):
                return False
        else:
            raise UnsupportedExpression(f"payload {proto}")
        if fld == "saddr":
            value: Any = pkt.src
        elif fld == "daddr":
            value = pkt.dst
        elif fld == "dport":
            value = pkt.dport
        elif fld == "type":
            value = pkt.icmp_type
        elif fld == "flags" and proto == "tcp":
            flags = right if isinstance(right, list) else [right]
            hit = any(f in pkt.tcp_flags for f in flags)
            return hit if op in ("in", "==") else not hit
        else:
            raise UnsupportedExpression(f"payload {proto} {fld}")
    else:
        raise UnsupportedExpression(f"left-hand side {left}")

    if op in ("==", "in"):
        return _value_matches(value, right)
    if op == "!=":
        return not _value_matches(value, right)
    raise UnsupportedExpression(f"operator {op}")


PASS_THROUGH = {"counter", "log", "limit", "mangle", "notrack"}
TERMINAL = {"accept", "drop", "reject"}


def evaluate(ruleset: list[dict[str, Any]], pkt: Packet, family: str = "inet", table: str = "filter", chain: str = "forward") -> Verdict:
    policy = None
    rules = []
    for obj in ruleset:
        if "chain" in obj:
            c = obj["chain"]
            if (c["family"], c["table"], c["name"]) == (family, table, chain):
                policy = c.get("policy", "accept")
        if "rule" in obj:
            r = obj["rule"]
            if (r["family"], r["table"], r["chain"]) == (family, table, chain):
                rules.append(r)
    if policy is None:
        raise ValueError(f"chain {family} {table} {chain} not found")
    for idx, rule in enumerate(rules):
        matched = True
        for expr in rule["expr"]:
            if "match" in expr:
                if not _match(expr["match"], pkt):
                    matched = False
                    break
                continue
            (stmt,) = expr.keys()
            if stmt in PASS_THROUGH:
                continue
            if stmt in TERMINAL:
                return Verdict(stmt, rule.get("comment", f"rule #{idx}"), idx)
            raise UnsupportedExpression(f"statement {stmt}")
        if not matched:
            continue
    return Verdict(policy, "policy", None)
