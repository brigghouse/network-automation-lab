"""Offline firewall policy tests for lon-fw.

The nftables file is loaded into a throwaway network namespace with the real
`nft` binary, read back as JSON, and every flow in tests/flows.yaml is
evaluated against the forward chain. Needs root (or passwordless sudo) and
nft; no lab and no containers.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from netlab import flows as fl
from netlab import model, render
from netlab.nftsim import Packet, evaluate

FW = "lon-fw"
NFT_FILE = render.GENERATED / "configs" / FW / "nftables.nft"


def kernel_json(nft_text: str, tmp_path: Path) -> list[dict]:
    if shutil.which("nft") is None or shutil.which("unshare") is None:
        pytest.skip("nft and unshare are needed")
    f = tmp_path / "ruleset.nft"
    f.write_text(nft_text)
    inner = f"nft -f {f} && nft -j list ruleset"
    cmd = ["unshare", "--net", "sh", "-c", inner]
    if os.geteuid() != 0:
        if shutil.which("sudo") is None or subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
            pytest.skip("needs root or passwordless sudo to create a network namespace")
        cmd = ["sudo", "-n", *cmd]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["nftables"]


@pytest.fixture(scope="module")
def data():
    return model.load()


@pytest.fixture(scope="module")
def ruleset(data, tmp_path_factory):
    return kernel_json(NFT_FILE.read_text(), tmp_path_factory.mktemp("nft"))


def packet_for(data, flow) -> Packet | None:
    fam = flow.get("family", 4)
    src = fl.node_address(data, flow["src"], fam)
    dst = fl.node_address(data, flow["dst"], fam)
    iif = fl.firewall_interface(data, FW, src)
    oif = fl.firewall_interface(data, FW, dst)
    if iif == oif:
        return None  # does not cross the firewall
    proto = flow["proto"]
    if proto == "icmp" and fam == 6:
        proto = "icmpv6"
    return Packet(iifname=iif, oifname=oif, src=src, dst=dst, proto=proto, dport=flow.get("port"))


FLOWS = fl.load_flows()


@pytest.mark.parametrize("flow", FLOWS, ids=[f["name"] for f in FLOWS])
def test_flow_verdict(data, ruleset, flow):
    pkt = packet_for(data, flow)
    if pkt is None:
        pytest.skip("flow does not cross lon-fw")
    verdict = evaluate(ruleset, pkt)
    want = "accept" if flow["expect"] == "allow" else "drop"
    assert verdict.action == want, (
        f"{flow['name']}: {pkt.src} -> {pkt.dst} {pkt.proto}/{pkt.dport} "
        f"({pkt.iifname} -> {pkt.oifname}) hit '{verdict.rule}' = {verdict.action}, expected {want}"
    )


def test_return_traffic_is_allowed(data, ruleset):
    """Stateful: replies to an allowed connection pass even with no explicit rule."""
    pkt = Packet("eth2.20", "eth2.10", "10.1.20.10", "10.1.10.50", "tcp", dport=50000, ct_state="established")
    assert evaluate(ruleset, pkt).action == "accept"


def test_invalid_state_is_dropped(data, ruleset):
    """A mid-stream packet the firewall never saw the start of (the classic
    asymmetric-routing symptom) is dropped by the invalid-state rule."""
    pkt = Packet("eth2.10", "eth2.20", "10.1.10.50", "10.1.20.10", "tcp", dport=80, ct_state="invalid", tcp_flags={"ack"})
    v = evaluate(ruleset, pkt)
    assert v.action == "drop" and "invalid" in v.rule


def test_default_is_drop(data, ruleset):
    pkt = Packet("eth2.20", "eth2.10", "10.1.20.10", "10.1.10.50", "udp", dport=9999)
    v = evaluate(ruleset, pkt)
    assert (v.action, v.rule) == ("drop", "policy")


def test_every_rule_is_exercised(data, ruleset):
    """Each SoT rule should be hit by at least one flow; otherwise either the
    rule is dead or tests/flows.yaml is missing a case."""
    hit = set()
    for flow in FLOWS:
        pkt = packet_for(data, flow)
        if pkt:
            hit.add(evaluate(ruleset, pkt).rule)
    rules = {r["name"] for r in data["nodes"][FW]["firewall"]["rules"]}
    untested = sorted(rules - hit)
    # Rules that exist for completeness but are not worth a live flow.
    allowed_untested = {"users-dns-tcp", "servers-out-web", "servers-out-dns-ntp", "dmz-internet-dns", "out-dmz-ping"}
    assert set(untested) <= allowed_untested, f"rules with no flow in tests/flows.yaml: {untested}"


def test_mutation_is_detected(data, tmp_path):
    """Prove the flow tests can fail: insert an 'allow DMZ to servers' rule at
    the top of the policy and check that the DMZ flows now fail."""
    bad = copy.deepcopy(data)
    bad["nodes"][FW]["firewall"]["rules"].insert(0, {"name": "oops", "from": "dmz", "to": "servers", "action": "accept"})
    text = render.render_node(bad, FW)["nftables.nft"]
    rs = kernel_json(text, tmp_path)
    broken = []
    for flow in FLOWS:
        pkt = packet_for(bad, flow)
        if pkt is None:
            continue
        want = "accept" if flow["expect"] == "allow" else "drop"
        if evaluate(rs, pkt).action != want:
            broken.append(flow["name"])
    assert {"dmz-to-server-web", "dmz-to-server-ssh", "dmz-to-server-dns"} <= set(broken)
