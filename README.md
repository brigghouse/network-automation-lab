# network-automation-lab

[![ci](https://github.com/brigghouse/network-automation-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/brigghouse/network-automation-lab/actions/workflows/ci.yml)

A small two-site enterprise network defined as code. One YAML file describes
the sites, VLANs, addressing, routing, firewall policy and services. From it,
Python and Jinja2 generate every device config; containerlab starts the
network; an idempotent deploy step pushes the configs; and four layers of
tests check the result: schema and semantic validation, Batfish analysis of
the routing configs, offline firewall policy tests against the kernel's own
nftables parse, and live tests in the running lab, including link failures
with measured reroute times. Prometheus watches it with alert rules that are
unit-tested with promtool.

Everything runs on a free GitHub Actions runner on every push.

I built it to practise, and to show, the day-to-day work of a junior network
or NOC engineer: designing an IP plan, configuring OSPF and BGP, VLANs,
NAT, a stateful firewall and a site-to-site VPN, then proving it works and
troubleshooting it when it does not.

## Topology

```mermaid
flowchart TB
    subgraph ISP["ISP (AS 64500, simulated)"]
        isp1["isp1<br/>FRR"]
        inet1["inet1<br/>203.0.113.10<br/>test 'internet' server"]
    end

    subgraph LON["London HQ - AS 65101 - 10.1.0.0/16, 2001:db8:10::/48"]
        lonedge["lon-edge<br/>FRR, NAT, edge filter<br/>WireGuard"]
        lonfw["lon-fw<br/>FRR + nftables zone firewall<br/>router-on-a-stick, DHCP"]
        lonsw["lon-sw<br/>Linux bridge, 802.1Q, STP"]
        lonpc["lon-pc1<br/>VLAN 10 USERS<br/>DHCP + SLAAC"]
        lonsrv["lon-srv1<br/>VLAN 20 SERVERS<br/>web, DNS, NTP, SSH"]
        lonmon["lon-mon1<br/>VLAN 20<br/>Prometheus, blackbox"]
        londmz["lon-dmz1<br/>DMZ 10.1.30.10<br/>public web"]
    end

    subgraph MAN["Manchester branch - AS 65102 - 10.2.0.0/16"]
        manedge["man-edge<br/>FRR, NAT, edge filter<br/>WireGuard"]
        mand1["man-dist1<br/>FRR"]
        mand2["man-dist2<br/>FRR, DHCP"]
        manpc["man-pc1<br/>DHCP"]
    end

    isp1 ---|"eBGP 192.0.2.0/31"| lonedge
    isp1 ---|"eBGP 192.0.2.2/31"| manedge
    isp1 --- inet1
    lonedge ---|"OSPF + OSPFv3 area 0"| lonfw
    lonfw ===|"trunk: VLAN 10, 20 tagged"| lonsw
    lonfw ---|"DMZ"| londmz
    lonsw --- lonpc
    lonsw --- lonsrv
    lonsw --- lonmon
    manedge ---|"OSPF"| mand1
    manedge ---|"OSPF"| mand2
    mand1 ---|"OSPF"| mand2
    mand2 --- manpc
    lonedge -. "WireGuard 172.16.0.0/31<br/>eBGP 65101-65102 over the tunnel" .- manedge
```

The full IP plan (subnets, VLANs, gateways, DHCP scopes, loopbacks, NAT) is
in [docs/addressing.md](docs/addressing.md).

**Routing design in one paragraph.** Each site runs OSPF area 0 inside, with
/31 point-to-point links and 1 s/4 s hello/dead timers. Each edge has eBGP to
the ISP and receives a default route; it originates that default into OSPF.
Each edge announces only its public /28 to the ISP (prefix-list + route-map,
plus a blackhole anchor route) and filters bogons and its own block inbound.
The two edges run a second eBGP session over a WireGuard tunnel and exchange
only their site /16s, which they redistribute into OSPF as E2 routes. Site
to site traffic is never NATed; internet traffic is SNATed to the site's
public address, and the London DMZ web server is published with DNAT.

## Quick start

Needs Linux with Docker, Python 3.11+, [containerlab](https://containerlab.dev)
and root (containerlab and the network namespaces need it).

```bash
make install        # Python dependencies
make images         # build the FRR and Alpine host images
make up             # render configs, start 13 containers (routers start with no routing config)
make check          # dry run: show every change configure would make (exit 2 = changes pending)
make configure      # push configs; run it again and it reports 0 changes
make test           # live tests, including the failure tests
make backup         # running state to backups/<node>/ in a git-friendly form
make down           # destroy the lab
```

Without a lab: `make lint test-unit test-policy`, and with Docker,
`make batfish-up batfish-test`, `make check-configs` and `make promtool`.

Change the network by editing [`sot/network.yaml`](sot/network.yaml), then
`make render` (the generated configs in [`generated/`](generated/) are
committed, so every change shows up in review as a config diff) and
`make check configure`.

## How it is built

| Part | What it does | Where |
|------|--------------|-------|
| Source of truth | sites, VLANs, addressing, OSPF/BGP, route policy, firewall zones and rules, NAT, WireGuard, DHCP, DNS, monitoring targets | `sot/network.yaml` |
| Validation | JSON Schema plus semantic checks a schema cannot express: both ends of a link in one subnet, OSPF area/timers equal on both ends, no duplicate IPs or router IDs, BGP neighbours reciprocal with matching AS and GTSM, DHCP range not containing the gateway, trunk VLANs present on the router, WireGuard endpoint = peer's WAN address | `schema/`, `netlab/model.py` |
| Rendering | Jinja2 (strict undefined) to FRR, nftables, dnsmasq, chrony, Prometheus, containerlab topology, and a per-node desired-state file | `templates/`, `netlab/render.py`, `generated/` |
| Deploy | `docker exec`; FRR through `frr-reload.py` (diff then apply, then verify nothing is left), Linux state read as JSON and compared before any change, WireGuard keys generated on the device | `netlab/deploy.py`, `netlab/linux.py` |
| Backups | normalised running state per node (no counters, uptimes, MACs or keys) | `netlab/backup.py` |
| Monitoring | node_exporter on every node over the OOB network, FRR BGP/OSPF state exported via the textfile collector, blackbox ICMP/HTTP probes in-band from VLAN 20, 7 alert rules | `files/frr_metrics.py`, `monitoring/` |

Design decisions: [FRR on containerlab](docs/adr/0001-frr-and-containerlab.md),
[docker exec instead of Nornir/SSH](docs/adr/0002-docker-exec-transport.md),
[testing nftables without Batfish](docs/adr/0003-firewall-policy-testing.md).

## How it is tested

| Layer | Runs where | What it proves |
|-------|-----------|----------------|
| Lint | CI `lint` | yamllint, ruff, JSON Schema + semantic validation, committed configs match the SoT |
| Unit | CI `lint` | templates, schema and semantic rejections (26 broken-SoT cases), the change planner against recorded `ip -j` output, the frr-reload parser, the FRR metrics exporter |
| Parser check | CI `e2e` | every generated file accepted by the software that runs it: `vtysh --dryrun`, `nft -c`, `dnsmasq --test`, `chronyd -p`, `promtool check config`, `blackbox_exporter --config.check` |
| Firewall policy, offline | CI `lint` | 27 expected flows in `tests/flows.yaml` evaluated against the nftables ruleset as parsed by the kernel; stateful and default-drop behaviour; a mutation test proving the suite catches a bad rule |
| Batfish | CI `batfish` | OSPF/BGP compatibility, route-map unit tests, no undefined/unused references, default-route and leak checks, single-link-failure what-ifs, 6 mutation tests ([coverage and gaps](docs/batfish-coverage.md)) |
| Prometheus rules | CI `promtool` | each alert fires when it should and a short flap does not page |
| Live | CI `e2e` | OSPF/OSPFv3 Full, BGP Established with exactly the expected prefixes, ping and traceroute paths, IPv6/SLAAC, SNAT/DNAT, tunnel MTU and MSS clamping, the 27 flows sent for real, DHCP options and leases, DNS, NTP, WireGuard handshake, VLAN/STP state and VLAN isolation, Prometheus targets and probes, three failure tests |
| Idempotency | CI `e2e` | the dry run reports changes on a fresh lab, a second `configure` reports 0 changes, and the dry run is clean again after the failure tests |

The CI job summary lists every suite with pass/fail counts, and the e2e job
uploads the backups, JUnit files and measurements as artifacts.

## Measured results

The failure tests in `tests/live/test_failover.py` measure, on every CI run:

- **Link down (loss of carrier)** on man-edge <-> man-dist2: time until
  man-dist2's route moves to the backup path through man-dist1, and packets
  lost by a 50 ms ping across the link during the event.
- **Silent failure** (carrier up, all packets dropped with an nftables
  ingress rule): time until OSPF reroutes. This is bounded by the 4 s dead
  interval, which is the point of the test.
- **VPN failure** (wg0 down on lon-edge): time until man-edge's BGP session
  leaves Established (9 s hold timer), time until Prometheus has a
  `BGPSessionDown` alert pending, and time to re-establish after repair.

The numbers are written to `build/measurements.json`, shown in the job
summary of the `containerlab end-to-end` job, and kept as an artifact. They
are not copied here until they come from a CI run; see the latest run on the
[Actions page](https://github.com/brigghouse/network-automation-lab/actions/workflows/ci.yml).

## Skills shown, and where

These are topics from the CCNA and Network+ syllabuses, plus some CCNP
Enterprise and automation topics. I do not hold these certifications; the
table only points to where each topic is implemented and tested here.

| Network skill / exam-style topic | Demonstrated in | Tested by |
|---|---|---|
| IPv4 subnetting, /31 point-to-point links, private and documentation ranges | [addressing plan](docs/addressing.md), `sot/network.yaml` | `netlab validate` (subnet, duplicate and gateway checks) |
| IPv6 addressing, SLAAC, router advertisements, /127 links | lon-fw VLAN 10/20, lon-edge link | `test_slaac_address_from_router_advertisement`, `test_ping_ipv6`, `test_web_over_ipv6` |
| VLANs, 802.1Q trunk, access ports, no native VLAN | lon-sw (Linux bridge with VLAN filtering) | `tests/live/test_l2.py` |
| Inter-VLAN routing (router on a stick) | lon-fw `eth2.10`, `eth2.20` | firewall and reachability tests |
| Spanning tree, BPDU guard | lon-sw | `test_stp_and_bpdu_guard` |
| OSPFv2 single area: p2p network type, costs, timers, passive interfaces, default origination, redistribution | all routers | Batfish `ospfSessionCompatibility`; live `test_ospf_neighbours_full`, `test_default_route_source` |
| OSPFv3 | lon-edge, lon-fw | `test_ospf6_neighbours_full`, `test_ospfv3_carries_ipv6` |
| eBGP, route-maps, prefix-lists, bogon filtering, max-prefix, GTSM, default-originate | edges and isp1 | Batfish route-policy tests and leak checks; live `test_bgp_established_with_expected_prefixes` |
| First-hop/HA thinking, failure domains, convergence | MAN triangle | Batfish single-link-failure what-ifs; live failover tests with measured times |
| NAT/PAT (source NAT, static port forwarding) | lon-edge, man-edge | `test_snat_hides_london_behind_public_address`, `test_dnat_publishes_dmz_web_server` |
| Stateful firewall, zones, DMZ, least privilege | lon-fw nftables | `tests/policy` (offline) and `tests/live/test_firewall.py` (live), same 27 flows |
| Control-plane protection | edge input chains built from the BGP/OSPF/WireGuard config | `test_edge_input_allows_exactly_the_configured_peers` |
| Site-to-site VPN, MTU and MSS | WireGuard between the edges | `test_wireguard_handshake`, `test_tunnel_mtu_and_pmtud`, `test_tcp_mss_clamped_on_tunnel` |
| DHCP (scopes, reservations, options) | dnsmasq on lon-fw and man-dist2 | `test_dhcp_lease_and_options` |
| DNS (A, AAAA, PTR) | dnsmasq on lon-srv1 | `test_dns_records`, `test_dns_reverse_lookup`, `test_dns_from_branch_over_vpn` |
| NTP | chrony on lon-srv1 | `test_ntp_served` |
| Monitoring and alerting (SNMP-style polling, ICMP/HTTP probes) | Prometheus, node_exporter, blackbox_exporter | `promtool test rules`; `tests/live/test_monitoring.py`; alert raised in the VPN failure test |
| Troubleshooting method | [runbooks](docs/runbooks/), [packet walk](docs/packet-walk.md) | outputs in the runbooks were captured from this lab |
| Network automation: source of truth, templating, idempotent deploy, dry run, backups | `netlab/` | CI idempotency step, `tests/unit` |
| Pre-deployment verification | Batfish | `tests/batfish` |
| CI/CD for network changes | `.github/workflows/ci.yml` | every push |

## Limits

- **FRR, not IOS.** The routing concepts match, the syntax mostly does, but
  this is FRRouting 10.2 on Linux, not Cisco IOS/IOS-XE. There is no EIGRP,
  HSRP/VRRP, EtherChannel, port security or ACL syntax in the IOS sense.
- **Emulated, not physical.** Links are veth pairs and the switch is a Linux
  bridge. There is no cabling, autonegotiation, duplex, optics or hardware
  forwarding; "link down" means setting an interface down.
- **Batfish does not see everything.** It models the routing configs but not
  nftables, WireGuard, OSPF timers, the OSPF default route or IPv6. Each gap
  is listed in [docs/batfish-coverage.md](docs/batfish-coverage.md) with the
  test that covers it instead.
- **The nftables evaluator is mine.** It reads the kernel's parse of the
  ruleset, but the matching logic is ~200 lines of Python. The live tests
  send the same flows for real as a cross-check.
- **Single points of failure** are by design and documented: one WAN link
  per site, one VPN tunnel, one firewall, one switch. Batfish asserts the VPN
  is a single point of failure rather than pretending otherwise.
- **IPv6** is dual-stack inside London only (users, servers, the
  firewall-edge link, OSPFv3); there is no IPv6 to the ISP or to Manchester.
- **No Grafana dashboards or Alertmanager.** Alerts are rules evaluated by
  Prometheus and checked by tests; nothing sends notifications.
- **Lab security shortcuts** (privileged containers, no BGP authentication)
  are listed in [SECURITY.md](SECURITY.md).

## Repository layout

```
sot/network.yaml         the source of truth
schema/                  JSON Schema for it
netlab/                  validate, render, deploy, backup, Batfish snapshot, nft evaluator
templates/               Jinja2 templates
generated/               rendered configs and topology (committed, checked for drift in CI)
images/                  Dockerfiles for the FRR and host images
files/frr_metrics.py     FRR -> Prometheus textfile exporter
monitoring/              alert rules and promtool tests
tests/unit, tests/policy, tests/batfish, tests/live, tests/flows.yaml
docs/                    addressing, Batfish coverage, packet walk, runbooks, ADRs
scripts/                 config parser checks, CI job summary
```

## Licence

MIT, see [LICENSE](LICENSE).
