"""The nftables evaluator itself."""

from __future__ import annotations

import pytest

from netlab.nftsim import Packet, UnsupportedExpression, evaluate


def chain(rules, policy="drop"):
    rs = [{"chain": {"family": "inet", "table": "filter", "name": "forward", "policy": policy}}]
    for i, (exprs, comment) in enumerate(rules):
        rs.append({"rule": {"family": "inet", "table": "filter", "chain": "forward", "handle": i, "expr": exprs, "comment": comment}})
    return rs


def m(left, right, op="=="):
    return {"match": {"op": op, "left": left, "right": right}}


IIF = {"meta": {"key": "iifname"}}
DADDR = {"payload": {"protocol": "ip", "field": "daddr"}}
TDPORT = {"payload": {"protocol": "tcp", "field": "dport"}}


def test_first_match_wins_and_policy_applies():
    rs = chain(
        [
            ([m(IIF, "eth3"), m(DADDR, {"prefix": {"addr": "10.0.0.0", "len": 8}}), {"drop": None}], "a"),
            ([m(IIF, "eth3"), {"accept": None}], "b"),
        ]
    )
    assert evaluate(rs, Packet("eth3", "eth1", "10.1.30.10", "10.2.0.1", "tcp", 80)).rule == "a"
    assert evaluate(rs, Packet("eth3", "eth1", "10.1.30.10", "203.0.113.10", "tcp", 80)).rule == "b"
    assert evaluate(rs, Packet("eth1", "eth3", "203.0.113.10", "10.1.30.10", "tcp", 80)).rule == "policy"


def test_transport_match_implies_protocol():
    rs = chain([([m(TDPORT, {"set": [53]}), {"accept": None}], "dns-tcp")])
    assert evaluate(rs, Packet("a", "b", "10.0.0.1", "10.0.0.2", "udp", 53)).action == "drop"
    assert evaluate(rs, Packet("a", "b", "10.0.0.1", "10.0.0.2", "tcp", 53)).action == "accept"


def test_ipv4_match_does_not_hit_ipv6():
    rs = chain([([m(DADDR, {"prefix": {"addr": "10.0.0.0", "len": 8}}), {"accept": None}], "v4")])
    assert evaluate(rs, Packet("a", "b", "2001:db8::1", "2001:db8::2", "tcp", 80)).action == "drop"


def test_unknown_expression_fails_closed():
    rs = chain([([m({"meta": {"key": "mark"}}, 1), {"accept": None}], "x")])
    with pytest.raises(UnsupportedExpression):
        evaluate(rs, Packet("a", "b", "10.0.0.1", "10.0.0.2", "tcp", 80))
