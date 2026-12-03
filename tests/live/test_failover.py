"""Failure tests with measured recovery times (run last; see conftest).

1. Carrier loss on man-edge <-> man-dist2: both ends see the link go down.
2. Silent failure on the same link: carrier stays up, packets are dropped,
   so OSPF must wait for the dead interval (4 s) before rerouting.
3. VPN failure: wg0 down on lon-edge; man-edge only notices when the BGP
   hold timer (9 s) expires. Prometheus must raise BGPSessionDown.

Times are measured, written to build/measurements.json and shown in the CI
job summary. Thresholds are deliberately loose upper bounds, not targets.
"""

from __future__ import annotations

import re
import time

from . import lab

PRIMARY_NH = "10.2.254.2"  # man-dist2 -> man-edge direct link
BACKUP_NH = "10.2.254.4"  # man-dist2 -> man-dist1 -> man-edge


def default_nexthop() -> str:
    text = lab.out("man-dist2", "ip route show 10.2.255.1")
    m = re.search(r"via (\S+)", text)
    return m.group(1) if m else ""


def wait_for(fn, timeout: float, step: float = 0.05) -> float:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if fn():
            return time.monotonic() - start
        time.sleep(step)
    raise AssertionError(f"not reached within {timeout}s")


def start_ping(src: str, dst: str) -> None:
    lab.sh(src, f"rm -f /tmp/fo.ping; (ping -i 0.05 -W 1 {dst} > /tmp/fo.ping 2>&1 &)")


def stop_ping(src: str) -> tuple[int, int]:
    lab.sh(src, "pkill -INT ping; sleep 0.5")
    text = lab.out(src, "cat /tmp/fo.ping")
    m = re.search(r"(\d+) packets transmitted, (\d+) received", text)
    assert m, text
    return int(m.group(1)), int(m.group(2))


def test_link_down_reconverges(measurements):
    lab.eventually(lambda: default_nexthop() == PRIMARY_NH, timeout=30, what="primary path")
    start_ping("man-pc1", "10.2.255.1")  # MAN-local path, crosses the failed link
    time.sleep(2)
    lab.out("man-edge", "ip link set eth3 down")
    try:
        t = wait_for(lambda: default_nexthop() == BACKUP_NH, timeout=10)
        time.sleep(2)
        sent, recv = stop_ping("man-pc1")
    finally:
        lab.out("man-edge", "ip link set eth3 up")
    lost = sent - recv
    measurements["ospf_link_down"] = {
        "description": "carrier loss man-edge:eth3 <-> man-dist2:eth1",
        "reroute_seconds": round(t, 2),
        "ping_interval_ms": 50,
        "pings_lost": lost,
        "outage_ms_estimate": lost * 50,
    }
    assert t < 5, f"reroute took {t:.2f}s"
    lab.eventually(lambda: default_nexthop() == PRIMARY_NH, timeout=30, what="primary path restored")


def test_silent_failure_waits_for_dead_interval(measurements):
    drop = "nft add table netdev fotest; nft add chain netdev fotest in '{ type filter hook ingress device %s priority 0; policy drop; }'"
    lab.eventually(lambda: default_nexthop() == PRIMARY_NH, timeout=30, what="primary path")
    lab.out("man-edge", drop % "eth3")
    lab.out("man-dist2", drop % "eth1")
    try:
        t = wait_for(lambda: default_nexthop() == BACKUP_NH, timeout=15)
    finally:
        lab.sh("man-edge", "nft delete table netdev fotest")
        lab.sh("man-dist2", "nft delete table netdev fotest")
    measurements["ospf_silent_failure"] = {
        "description": "packets dropped on man-edge:eth3 <-> man-dist2:eth1, carrier up (OSPF dead interval 4 s)",
        "reroute_seconds": round(t, 2),
    }
    assert 2 < t < 10, f"reroute took {t:.2f}s (expected about the 4 s dead interval)"
    lab.eventually(lambda: default_nexthop() == PRIMARY_NH, timeout=30, what="primary path restored")


def bgp_state(node: str, peer: str) -> str:
    return lab.vtysh_json(node, "show bgp ipv4 unicast summary")["peers"][peer]["state"]


def test_vpn_failure_detected_and_alerted(measurements):
    assert bgp_state("man-edge", "172.16.0.0") == "Established"
    lab.out("lon-edge", "ip link set wg0 down")
    try:
        t_down = wait_for(lambda: bgp_state("man-edge", "172.16.0.0") != "Established", timeout=30, step=0.2)
        t_alert = wait_for(lambda: bool(lab.prom_query('ALERTS{alertname="BGPSessionDown",node="man-edge"}')), timeout=60, step=1)
        firing = lab.prom_query('ALERTS{alertname="BGPSessionDown",node="man-edge"}')
    finally:
        lab.out("lon-edge", "ip link set wg0 up")
    t_up = wait_for(lambda: bgp_state("man-edge", "172.16.0.0") == "Established", timeout=60, step=0.5)
    measurements["vpn_failure"] = {
        "description": "wg0 down on lon-edge; man-edge detects via BGP hold timer (9 s)",
        "bgp_down_detected_seconds": round(t_down, 2),
        "alert_pending_seconds_after_bgp_down": round(t_alert, 2),
        "bgp_reestablished_after_restore_seconds": round(t_up, 2),
    }
    assert t_down < 15
    assert firing and firing[0]["metric"]["alertstate"] in ("pending", "firing")
    lab.eventually(lambda: lab.ping("lon-pc1", "10.2.10.50"), timeout=30, what="VPN traffic restored")
