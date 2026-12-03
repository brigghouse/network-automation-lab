"""DHCP, DNS, NTP, web and WireGuard."""

from __future__ import annotations

import time

import pytest

from . import lab

DHCP_CLIENTS = [("lon-pc1", "lon-fw", "10.1.10.50", "10.1.10.1"), ("man-pc1", "man-dist2", "10.2.10.50", "10.2.10.1")]


@pytest.mark.parametrize("client,server,ip,router", DHCP_CLIENTS, ids=[c[0] for c in DHCP_CLIENTS])
def test_dhcp_lease_and_options(client, server, ip, router):
    lease = lab.eventually(lambda: lab.sh(client, "cat /run/udhcpc-eth1.lease").stdout, timeout=40, what=f"{client} DHCP lease")
    opts = dict(line.split("=", 1) for line in lease.strip().splitlines())
    assert opts["ip"] == ip, opts  # reservation by hostname
    assert opts["router"] == router
    assert opts["dns"].split() == ["10.1.20.10"]
    assert opts["domain"] == "lab.internal"
    assert opts["ntpsrv"].split() == ["10.1.20.10"]
    leases = lab.out(server, "cat /var/lib/misc/dnsmasq.leases")
    assert any(ip in line and client in line for line in leases.splitlines()), leases
    resolv = lab.out(client, "cat /etc/resolv.conf")
    assert "nameserver 10.1.20.10" in resolv and "search lab.internal" in resolv


@pytest.mark.parametrize(
    "name,rtype,want",
    [
        ("www.lab.internal", "A", "10.1.20.10"),
        ("www.lab.internal", "AAAA", "2001:db8:10:20::10"),
        ("lon-edge.lab.internal", "A", "10.1.255.1"),
        ("man-pc1.lab.internal", "A", "10.2.10.50"),
    ],
)
def test_dns_records(name, rtype, want):
    answer = lab.out("lon-pc1", f"dig +short +time=2 +tries=2 {name} {rtype}").split()
    assert want in answer, answer


def test_dns_reverse_lookup():
    answer = lab.out("lon-pc1", "dig +short +time=2 -x 10.1.255.1").strip()
    assert answer == "lon-edge.lab.internal.", answer


def test_dns_from_branch_over_vpn():
    """man-pc1 uses the London resolver through the tunnel and lon-fw."""
    assert lab.out("man-pc1", "nslookup www.lab.internal").count("10.1.20.10") >= 1


def test_ntp_served():
    proc = lab.sh("lon-pc1", "chronyd -Q -t 5 'server 10.1.20.10 iburst maxsamples 1'", timeout=20)
    assert proc.returncode == 0 and "System clock wrong by" in proc.stderr + proc.stdout, proc.stderr


def test_web_content():
    assert "lon-srv1" in lab.out("lon-pc1", "curl -sf -m 5 http://www.lab.internal/")


@pytest.mark.parametrize("node,peer_endpoint", [("lon-edge", "192.0.2.3:51820"), ("man-edge", "192.0.2.1:51820")])
def test_wireguard_handshake(node, peer_endpoint):
    def check():
        dump = lab.out(node, "wg show wg0 dump").strip().splitlines()
        peers = [row.split("\t") for row in dump[1:]]  # row 0 holds the private key: never printed
        assert len(peers) == 1, f"{node}: expected one peer, got {len(peers)}"
        _pub, _psk, endpoint, allowed, handshake, rx, tx, _ka = peers[0]
        assert endpoint == peer_endpoint
        age = time.time() - int(handshake)
        assert int(handshake) > 0 and age < 180, f"{node}: last handshake {age:.0f}s ago"
        assert int(rx) > 0 and int(tx) > 0
        return True

    lab.eventually(check, timeout=60, interval=3, what=f"{node} WireGuard handshake")


def test_wireguard_private_keys_stay_on_device():
    for node in ("lon-edge", "man-edge"):
        mode = lab.out(node, "stat -c %a /etc/wireguard/private.key").strip()
        assert mode == "600", f"{node}: private key mode {mode}"
