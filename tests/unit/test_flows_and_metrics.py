"""tests/flows.yaml integrity and the FRR metrics exporter."""

from __future__ import annotations

import importlib.util
import json
import subprocess

from netlab import flows, model

SPEC = importlib.util.spec_from_file_location("frr_metrics", model.REPO_ROOT / "files" / "frr_metrics.py")
frr_metrics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(frr_metrics)


def test_flows_reference_real_nodes():
    data = model.load()
    for f in flows.load_flows():
        assert f["src"] in data["nodes"] and f["dst"] in data["nodes"], f
        assert f["expect"] in ("allow", "deny")
        assert (f["proto"] == "icmp") == ("port" not in f), f
        flows.node_address(data, f["src"], f.get("family", 4))


def test_frr_metrics_output(monkeypatch):
    replies = {
        "show bgp ipv4 unicast summary json": {
            "peers": {
                "192.0.2.0": {"state": "Established", "remoteAs": 64500, "desc": "isp1", "pfxRcd": 2},
                "172.16.0.1": {"state": "Active", "remoteAs": 65102},
            }
        },
        "show ip ospf neighbor json": {"neighbors": {"10.1.255.2": [{"nbrState": "Full/-"}]}},
        "show ipv6 ospf6 neighbor json": {"neighbors": [{"state": "Full"}]},
    }

    def fake_run(argv, **_):
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(replies[argv[2]]), stderr="")

    monkeypatch.setattr(frr_metrics.subprocess, "run", fake_run)
    text = "\n".join(frr_metrics.collect(expected_ospf=1, expected_ospf6=1))
    assert 'frr_bgp_peer_up{peer="192.0.2.0",peer_as="64500",description="isp1"} 1' in text
    assert 'frr_bgp_peer_up{peer="172.16.0.1",peer_as="65102",description=""} 0' in text
    assert "frr_ospf_neighbors_full 1" in text and "frr_ospf6_neighbors_full 1" in text
