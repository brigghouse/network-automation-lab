"""Template rendering."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
import yaml

from netlab import batfish, model, render


@pytest.fixture(scope="module")
def data():
    return model.load()


@pytest.fixture(scope="module")
def outputs(data):
    return render.render_all(data)


def test_render_is_deterministic(data, outputs):
    assert render.render_all(data) == outputs


def test_committed_output_is_up_to_date(outputs):
    stale = [p for p, content in outputs.items() if (render.GENERATED / p).read_text() != content]
    extra = [
        str(p.relative_to(render.GENERATED))
        for p in render.GENERATED.rglob("*")
        if p.is_file() and str(p.relative_to(render.GENERATED)) not in outputs
    ]
    assert not stale and not extra, f"run `python -m netlab render`: stale={stale} extra={extra}"


def test_every_frr_node_has_config(data, outputs):
    for name, node in data["nodes"].items():
        assert (f"configs/{name}/frr.conf" in outputs) == (node["kind"] == "frr")


def test_no_secrets_in_output(outputs):
    for path, text in outputs.items():
        assert not re.search(r"(?i)private.?key\s*=|password|BEGIN .*PRIVATE", text), path


def test_frr_lon_edge(outputs):
    cfg = outputs["configs/lon-edge/frr.conf"]
    for line in [
        "router bgp 65101",
        " neighbor 192.0.2.0 remote-as 64500",
        " neighbor 192.0.2.0 ttl-security hops 1",
        "  neighbor 192.0.2.0 route-map RM-LON-ISP-OUT out",
        " neighbor 172.16.0.1 timers 3 9",
        "ip route 10.1.0.0/16 blackhole",
        " default-information originate",
        " redistribute bgp route-map RM-LON-BGP-TO-OSPF",
        " ip ospf network point-to-point",
        " ipv6 ospf6 area 0",
    ]:
        assert line in cfg.splitlines(), line
    # FRR stores passive interfaces under the interface in 10.x; this keeps
    # frr-reload idempotent (see docs/batfish-coverage.md for the Batfish side).
    assert "passive-interface" not in cfg


def test_only_referenced_policy_is_rendered(outputs):
    dist = outputs["configs/man-dist1/frr.conf"]
    assert "prefix-list" not in dist and "route-map" not in dist
    assert "PL-MAN-PUBLIC" not in outputs["configs/lon-edge/frr.conf"]


def test_firewall_rules_follow_sot_order(data, outputs):
    nft = outputs["configs/lon-fw/nftables.nft"]
    comments = re.findall(r'comment "([a-z0-9-]+)"', nft.split("chain forward")[1])
    names = [r["name"] for r in data["nodes"]["lon-fw"]["firewall"]["rules"]]
    assert [c for c in dict.fromkeys(comments) if c in names] == names


def test_edge_input_allows_exactly_the_configured_peers(outputs):
    nft = outputs["configs/lon-edge/nftables.nft"]
    assert "ip saddr 192.0.2.0 tcp dport 179" in nft
    assert "ip saddr 172.16.0.1 tcp dport 179" in nft
    assert 'iifname "eth1" ip saddr 192.0.2.3 udp dport 51820' in nft
    assert "policy drop" in nft.split("chain input")[1].split("}")[0]


def test_topology_matches_sot(data, outputs):
    topo = yaml.safe_load(outputs["lab.clab.yml"])
    assert set(topo["topology"]["nodes"]) == set(data["nodes"])
    assert [link["endpoints"] for link in topo["topology"]["links"]] == data["links"]


def test_state_files_are_json(outputs):
    for path, text in outputs.items():
        if path.endswith("state.json"):
            st = json.loads(text)
            assert st["container"].startswith("clab-")
            for f in st["files"]:
                assert (model.REPO_ROOT / f["src"]).exists() or f["src"].startswith("generated/")


def test_dhcp_and_dns(outputs):
    dhcp = outputs["configs/lon-fw/dnsmasq.conf"]
    assert "port=0" in dhcp and "dhcp-host=lon-pc1,10.1.10.50" in dhcp
    dns = outputs["configs/lon-srv1/dnsmasq.conf"]
    assert "host-record=www.lab.internal,10.1.20.10,2001:db8:10:20::10" in dns


def test_batfish_passive_rewrite():
    src = "interface eth3\n ip ospf area 0\n ip ospf passive\n!\nrouter ospf\n ospf router-id 1.1.1.1\n!\n"
    out = batfish.move_passive_interfaces(src)
    assert "ip ospf passive" not in out
    assert out.splitlines()[5] == " passive-interface eth3"


def test_batfish_snapshot_layout(data, tmp_path):
    snap = batfish.build_snapshot(data, render.GENERATED, tmp_path / "snap")
    cfgs = sorted(p.stem for p in (snap / "configs").iterdir())
    assert cfgs == sorted(n for n, v in data["nodes"].items() if v["kind"] == "frr")
    text = (snap / "configs" / "lon-fw.cfg").read_text()
    assert text.startswith("lon-fw\n# This file describes the network interfaces")
    assert "# ports.conf --\nfrr version 10.2.1\n" in text
    hosts = json.loads((snap / "hosts" / "lon-pc1.json").read_text())
    assert hosts["hostInterfaces"]["eth1"] == {"name": "eth1", "prefix": "10.1.10.50/24", "gateway": "10.1.10.1"}


def test_strict_undefined_catches_template_typos(data):
    bad = copy.deepcopy(data)
    del bad["nodes"]["isp1"]["bgp"]["router_id"]
    with pytest.raises(Exception, match="router_id"):
        render.render_node(bad, "isp1")


def test_generated_tree_has_no_absolute_paths():
    for p in Path(render.GENERATED).rglob("*"):
        if p.is_file():
            assert "/home/" not in p.read_text(), p
