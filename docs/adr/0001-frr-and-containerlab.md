# ADR 0001: FRRouting on containerlab instead of vendor images

**Status:** accepted

## Context

The lab has to run end to end in a free GitHub Actions runner on every push,
so that the results in the README come from CI and anyone can reproduce
them. Vendor network OS images (Cisco IOL/CSR, Arista cEOS, Juniper cRPD)
need licences or registration to download and cannot be redistributed or
pulled anonymously in CI. VM-based images (IOSv, vMX) need nested
virtualisation and more memory than a standard runner has.

## Decision

- Routers run FRRouting 10.2.1 (`quay.io/frrouting/frr`, pinned by digest) in
  containers, with nftables, WireGuard tools and dnsmasq added
  (`images/frr`).
- Hosts, the Linux-bridge switch and the monitoring node run Alpine 3.20
  (`images/host`).
- containerlab wires them together with veth pairs and gives every node a
  fixed out-of-band management address.

## Consequences

- The whole lab (13 nodes) starts in well under a minute and fits on one
  runner.
- FRR's CLI is close to Cisco IOS (`router ospf`, `ip ospf area`, `neighbor
  X remote-as`, `route-map`, `ip prefix-list`), so the routing concepts
  transfer, but the syntax is not IOS and some features differ (no
  `ip helper-address`, OSPF passive interfaces are configured per interface
  in FRR 10).
- Switching is a Linux bridge with VLAN filtering, not a switch ASIC:
  802.1Q trunks, access ports, STP and BPDU guard behave as expected, but
  there is no VTP, DTP, port security or EtherChannel.
- Links are veth pairs: there is no physical layer, no autonegotiation and
  no optics. "Link down" is simulated by setting one end down, which takes
  carrier away from both ends like a pulled cable.
- Batfish supports FRR only through its Cumulus/FRR grammar; the gaps are
  listed in docs/batfish-coverage.md.
