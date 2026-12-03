"""Idempotency logic for Linux state (no lab needed)."""

from __future__ import annotations

from netlab import linux


def veth(name, up=True, **extra):
    d = {"ifname": name, "flags": ["BROADCAST", "MULTICAST"] + (["UP", "LOWER_UP"] if up else []), "linkinfo": {"info_kind": "veth"}}
    d.update(extra)
    return d


def cmds(changes):
    return [c for ch in changes for c in ch.commands]


def test_sysctl_path_handles_vlan_interfaces():
    assert linux.sysctl_path("net.ipv6.conf.eth2/10.accept_ra") == "/proc/sys/net/ipv6/conf/eth2.10/accept_ra"


def test_sysctls():
    ch = linux.plan_sysctls({"net.ipv4.ip_forward": "1"}, {"net.ipv4.ip_forward": "0"})
    assert cmds(ch) == ["echo 1 > /proc/sys/net/ipv4/ip_forward"]
    assert linux.plan_sysctls({"net.ipv4.ip_forward": "1"}, {"net.ipv4.ip_forward": "1"}) == []


VLAN = {"type": "vlan", "name": "eth2.10", "parent": "eth2", "id": 10}


def test_vlan_created_when_missing():
    assert cmds(linux.plan_links([VLAN], [veth("eth2")], [])) == [
        "ip link add link eth2 name eth2.10 type vlan id 10",
        "ip link set eth2.10 up",
    ]


def test_vlan_in_sync():
    have = {"ifname": "eth2.10", "link": "eth2", "flags": ["UP"], "linkinfo": {"info_kind": "vlan", "info_data": {"id": 10}}}
    assert linux.plan_links([VLAN], [veth("eth2"), have], []) == []


def test_vlan_wrong_id_recreated():
    have = {"ifname": "eth2.10", "link": "eth2", "flags": ["UP"], "linkinfo": {"info_kind": "vlan", "info_data": {"id": 11}}}
    assert cmds(linux.plan_links([VLAN], [have], []))[0] == "ip link del eth2.10"


def test_down_interface_brought_up():
    have = {"ifname": "eth2.10", "link": "eth2", "flags": [], "linkinfo": {"info_kind": "vlan", "info_data": {"id": 10}}}
    assert cmds(linux.plan_links([VLAN], [have], [])) == ["ip link set eth2.10 up"]


BRIDGE = {"type": "bridge", "name": "br0", "stp": True, "forward_delay": 4}
ACCESS = {"type": "bridge_port", "name": "eth2", "master": "br0", "mode": "access", "vlans": [10], "bpdu_guard": True}
TRUNK = {"type": "bridge_port", "name": "eth1", "master": "br0", "mode": "trunk", "vlans": [10, 20], "bpdu_guard": False}
BR_OK = {
    "ifname": "br0",
    "flags": ["UP"],
    "linkinfo": {"info_kind": "bridge", "info_data": {"vlan_filtering": 1, "vlan_default_pvid": 0, "stp_state": 1, "forward_delay": 400}},
}


def port(name, guard):
    return {
        "ifname": name,
        "master": "br0",
        "flags": ["UP"],
        "linkinfo": {"info_kind": "veth", "info_slave_kind": "bridge", "info_slave_data": {"guard": guard}},
    }


def test_bridge_from_scratch():
    out = cmds(linux.plan_links([BRIDGE, TRUNK, ACCESS], [veth("eth1"), veth("eth2")], []))
    assert out[0] == "ip link add br0 type bridge vlan_filtering 1 vlan_default_pvid 0 stp_state 1 forward_delay 400"
    assert "ip link set eth2 master br0" in out
    assert "bridge link set dev eth2 guard on" in out
    assert "bridge vlan add dev eth2 vid 10 pvid untagged" in out
    assert "bridge vlan add dev eth1 vid 10" in out and "bridge vlan add dev eth1 vid 20" in out
    assert "bridge link set dev eth1 guard on" not in out


def test_bridge_in_sync():
    vlans = [
        {"ifname": "eth1", "vlans": [{"vlan": 10}, {"vlan": 20}]},
        {"ifname": "eth2", "vlans": [{"vlan": 10, "flags": ["PVID", "Egress Untagged"]}]},
    ]
    assert linux.plan_links([BRIDGE, TRUNK, ACCESS], [BR_OK, port("eth1", False), port("eth2", True)], vlans) == []


def test_native_vlan_removed_from_trunk():
    vlans = [{"ifname": "eth1", "vlans": [{"vlan": 1, "flags": ["PVID", "Egress Untagged"]}, {"vlan": 10}, {"vlan": 20}]}]
    out = cmds(linux.plan_links([TRUNK], [port("eth1", False)], vlans))
    assert out == ["bridge vlan del dev eth1 vid 1"]


def test_mgmt_default_removed():
    out = cmds(linux.plan_mgmt_default([{"dst": "default", "gateway": "172.20.20.1", "dev": "eth0"}], [{"dst": "default", "dev": "eth0"}]))
    assert out == ["ip route del default dev eth0", "ip -6 route del default dev eth0"]
    assert linux.plan_mgmt_default([{"dst": "default", "gateway": "10.1.20.1", "dev": "eth1"}], []) == []


def test_addresses_and_routes():
    addr = [{"ifname": "eth1", "addr_info": [{"family": "inet", "local": "10.1.20.10", "prefixlen": 24}]}]
    want = [{"dev": "eth1", "address": "10.1.20.10/24"}, {"dev": "eth1", "address": "2001:db8:10:20::10/64"}]
    assert cmds(linux.plan_addresses(want, addr)) == ["ip addr add 2001:db8:10:20::10/64 dev eth1 nodad"]
    routes = [{"family": 4, "dst": "default", "via": "10.1.20.1", "dev": "eth1"}]
    assert linux.plan_routes(routes, [{"dst": "default", "gateway": "10.1.20.1", "dev": "eth1"}], []) == []
    assert cmds(linux.plan_routes(routes, [], [])) == ["ip route replace default via 10.1.20.1 dev eth1"]


def test_service_matching():
    ps = ["  12 socat TCP-LISTEN:8080,fork,reuseaddr SYSTEM:echo $SOCAT_PEERADDR", "  13 httpd -f -p 80 -h /srv/www"]
    assert linux.pids_for("socat TCP-LISTEN:8080,fork,reuseaddr SYSTEM:'echo $SOCAT_PEERADDR'", ps) == ["12"]
    assert linux.pids_for("httpd -f -p 80 -h /srv/www", ps) == ["13"]
    assert linux.pids_for("dropbear -F -R -s -p 22", ps) == []


def test_sysctls_of_interfaces_not_created_yet_wait_for_the_second_pass():
    # VLAN sub-interface eth2.10 does not exist before plan_links runs: its /proc file reads as ''.
    from netlab.deploy import existing_sysctls

    desired = {
        "net.ipv6.conf.all.disable_ipv6": "0",
        "net.ipv6.conf.eth2/10.disable_ipv6": "0",
    }
    observed = {"net.ipv6.conf.all.disable_ipv6": "1", "net.ipv6.conf.eth2/10.disable_ipv6": ""}
    first_pass = linux.plan_sysctls(existing_sysctls(desired, observed), observed)
    assert [c.commands for c in first_pass] == [["echo 0 > /proc/sys/net/ipv6/conf/all/disable_ipv6"]]
    # After the link exists, the second pass sets the rest.
    after_links = {"net.ipv6.conf.all.disable_ipv6": "0", "net.ipv6.conf.eth2/10.disable_ipv6": "1"}
    second_pass = linux.plan_sysctls(desired, after_links)
    assert [c.commands for c in second_pass] == [["echo 0 > /proc/sys/net/ipv6/conf/eth2.10/disable_ipv6"]]
