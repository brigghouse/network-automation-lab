"""Parsing of frr-reload output and other deploy helpers."""

from __future__ import annotations

from pathlib import Path

from netlab.deploy import parse_frr_reload

FIXTURE = Path(__file__).parent / "fixtures" / "frr-reload-test.txt"


def test_parse_real_frr_reload_output():
    lines = parse_frr_reload(FIXTURE.read_text())
    assert lines[0] == "+ log syslog informational"
    assert "+ interface eth1 :: ip address 10.2.254.1/31" in lines
    assert "+ router ospf :: ospf router-id 10.2.255.2" in lines
    assert not any(line.endswith((":: exit", "exit")) for line in lines)
    assert len(lines) == len(set(lines))


def test_in_sync_output_has_no_changes():
    assert parse_frr_reload("\nLines To Delete\n===============\n\nLines To Add\n============\nfrr version 10.2.1\nline vty\nexit\n") == []


def test_nested_bgp_lines_and_deletes():
    text = "Lines To Delete\n===============\nrouter bgp 65101\n address-family ipv4 unicast\n  network 10.9.0.0/16\n exit-address-family\nexit\n"
    assert parse_frr_reload(text) == ["- router bgp 65101 :: address-family ipv4 unicast :: network 10.9.0.0/16"]
