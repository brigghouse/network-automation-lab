"""Schema and semantic validation of the source of truth."""

from __future__ import annotations

import copy

import pytest

from netlab import model


@pytest.fixture(scope="module")
def sot():
    return model.load_yaml(model.DEFAULT_SOT)


def errors_for(data):
    return model.schema_errors(data) + (model.semantic_errors(data) if not model.schema_errors(data) else [])


def test_source_of_truth_is_valid(sot):
    assert model.schema_errors(sot) == []
    assert model.semantic_errors(sot) == []


def mutate(sot, fn):
    d = copy.deepcopy(sot)
    fn(d)
    return errors_for(d)


@pytest.mark.parametrize(
    "case,fn,expect",
    [
        ("bad IPv4", lambda d: d["nodes"]["lon-srv1"]["interfaces"]["eth1"].update(ipv4="10.1.20.300/24"), "schema"),
        ("unknown key", lambda d: d["nodes"]["isp1"].update(colour="blue"), "Additional properties"),
        ("bad role", lambda d: d["nodes"]["isp1"].update(role="core"), "schema"),
        ("bad interface name", lambda d: d["nodes"]["isp1"]["interfaces"].update({"Gi0/1": {}}), "schema"),
        ("route-map name", lambda d: d["nodes"]["isp1"]["bgp"]["neighbors"][0].update(route_map_in="from-lon"), "schema"),
    ],
)
def test_schema_rejects(sot, case, fn, expect):
    errs = mutate(sot, fn)
    assert errs and any(expect in e for e in errs), (case, errs)


def _set(path, value):
    def fn(d):
        target = d
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return fn


@pytest.mark.parametrize(
    "case,fn,expect",
    [
        ("OSPF hello mismatch", _set(["nodes", "man-dist1", "interfaces", "eth2", "ospf", "hello"], 10), "ospf hello mismatch"),
        ("OSPF dead mismatch", _set(["nodes", "man-dist1", "interfaces", "eth2", "ospf", "dead"], 40), "ospf dead mismatch"),
        ("OSPF area mismatch", _set(["nodes", "man-dist1", "interfaces", "eth2", "ospf", "area"], 1), "ospf area mismatch"),
        ("link subnet mismatch", _set(["nodes", "man-dist1", "interfaces", "eth2", "ipv4"], "10.2.254.6/31"), "different subnets"),
        ("duplicate address", _set(["nodes", "lon-dmz1", "interfaces", "eth1", "ipv4"], "10.1.30.1/24"), "assigned more than once"),
        ("gateway outside subnet", _set(["nodes", "lon-srv1", "interfaces", "eth1", "gateway4"], "10.1.10.1"), "outside"),
        (
            "DHCP range holds gateway",
            _set(["nodes", "lon-fw", "interfaces", "eth2.10", "dhcp_server", "range"], ["10.1.10.1", "10.1.10.9"]),
            "inside the DHCP range",
        ),
        (
            "reservation in pool",
            _set(
                ["nodes", "man-dist2", "interfaces", "eth3", "dhcp_server", "reservations"],
                [{"hostname": "man-pc1", "ipv4": "10.2.10.150"}],
            ),
            "inside the dynamic range",
        ),
        ("BGP remote-as wrong", _set(["nodes", "isp1", "bgp", "neighbors", 0, "remote_as"], 65999), "remote-as"),
        ("BGP timers one side", _set(["nodes", "lon-edge", "bgp", "neighbors", 1, "timers"], [10, 30]), "timers"),
        ("GTSM one side", _set(["nodes", "isp1", "bgp", "neighbors", 0, "ttl_security"], False), "ttl-security"),
        ("BGP network without route", _set(["nodes", "lon-edge", "bgp", "originate"], ["10.9.0.0/16"]), "no matching static or connected"),
        ("WireGuard wrong endpoint", _set(["nodes", "lon-edge", "wireguard", "endpoint"], "192.0.2.9:51820"), "underlay address"),
        ("WireGuard missing peer site", _set(["nodes", "lon-edge", "wireguard", "allowed_ips"], ["172.16.0.0/31"]), "peer site"),
        ("VLAN not defined", _set(["nodes", "lon-sw", "interfaces", "eth2", "vlan"], 30), "VLAN 30"),
        ("firewall unknown zone", _set(["nodes", "lon-fw", "firewall", "rules", 0, "to"], "guests"), "unknown zone"),
        ("interface not in a zone", _set(["nodes", "lon-fw", "firewall", "zones", "dmz"], ["eth1"]), "not in any firewall zone"),
        ("router-id reused", _set(["nodes", "man-dist2", "ospf", "router_id"], "10.2.255.2"), "router-id"),
        (
            "SNAT address not on node",
            _set(["nodes", "lon-edge", "nat", "snat"], [{"source": "10.1.0.0/16", "to": "198.51.100.9"}]),
            "SNAT address",
        ),
        ("unknown DNS target", _set(["dns", "records"], [{"name": "x", "addresses": ["10.9.9.9"]}]), "not assigned"),
    ],
)
def test_semantic_rejects(sot, case, fn, expect):
    errs = mutate(sot, fn)
    if expect is None:  # control case: a no-op mutation must stay valid
        assert errs == [], errs
        return
    assert any(expect in e for e in errs), (case, errs)


def test_trunk_vlan_without_router_subinterface(sot):
    d = copy.deepcopy(sot)
    d["vlans"].append({"id": 30, "name": "GUEST", "site": "lon", "ipv4": "10.1.31.0/24"})
    d["nodes"]["lon-sw"]["interfaces"]["eth1"]["vlans"] = [10, 20, 30]
    assert any("lacks subinterfaces eth2.30" in e for e in model.semantic_errors(d))
