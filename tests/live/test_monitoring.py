"""Prometheus sees every exporter, every probe target and every BGP peer."""

from __future__ import annotations

from . import lab


def test_all_node_exporters_up():
    def check():
        res = lab.prom_query('up{job="node"}')
        down = [r["metric"]["node"] for r in res if r["value"][1] != "1"]
        assert len(res) == len(lab.DATA["nodes"]) and not down, f"down: {down}, total {len(res)}"
        return True

    lab.eventually(check, timeout=90, interval=5, what="all node_exporters up")


def test_blackbox_probes_succeed():
    def check():
        res = lab.prom_query('probe_success{job=~"blackbox-.*"}')
        failing = [r["metric"]["target_name"] for r in res if r["value"][1] != "1"]
        want = len(lab.DATA["monitoring"]["icmp_targets"]) + len(lab.DATA["monitoring"]["http_targets"])
        assert len(res) == want and not failing, f"failing: {failing}, total {len(res)}/{want}"
        return True

    lab.eventually(check, timeout=120, interval=5, what="all blackbox probes OK")


def test_bgp_metrics_exported():
    def check():
        res = lab.prom_query("frr_bgp_peer_up")
        assert len(res) == 6 and all(r["value"][1] == "1" for r in res), res
        return True

    lab.eventually(check, timeout=60, interval=5, what="frr_bgp_peer_up for all 6 sessions")


def test_rules_loaded_and_nothing_firing():
    rules = lab.out(lab.DATA["monitoring"]["node"], f"curl -sf http://{lab.DATA['nodes']['lon-mon1']['mgmt_ipv4']}:9090/api/v1/rules")
    for name in ("InterfaceDown", "BGPSessionDown", "OSPFNeighbourMissing", "HighPacketLoss"):
        assert name in rules

    def quiet():
        firing = lab.prom_query('ALERTS{alertstate="firing"}')
        assert not firing, [f["metric"] for f in firing]
        return True

    lab.eventually(quiet, timeout=120, interval=5, what="no alerts firing")
