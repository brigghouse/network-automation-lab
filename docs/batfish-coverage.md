# What Batfish checks, and what it cannot

Batfish reads the FRR configs through its Cumulus/FRR grammar
(`CUMULUS_CONCATENATED` format). `netlab/batfish.py` builds the snapshot from
the exact `frr.conf` files that are deployed, plus a small interfaces
header, and host files for the end hosts. Version used in CI:
`batfish/allinone` digest `sha256:54cb0ed9...` (Batfish 2026.08.27.3685) with
pybatfish 2026.8.19.3660.

## One rewrite

FRR 10 stores OSPF passive interfaces as `ip ospf passive` under the
interface and rewrites the older router-level form into it. Batfish only
parses `passive-interface IFNAME` under `router ospf`. The snapshot builder
moves those lines (same meaning, unit-tested in
`tests/unit/test_render.py::test_batfish_passive_rewrite`). Nothing else in
the FRR text is changed.

## Covered by Batfish (`tests/batfish/`)

| Check | Question used |
|-------|---------------|
| Every config parses; any unrecognised line not on the known list below fails the test | `fileParseStatus`, `initIssues` |
| No undefined references (route-map or prefix-list typos) | `undefinedReferences` |
| No unused structures (dead policy) | `unusedStructures` |
| OSPF adjacencies compatible (area, network type, addressing) and exactly the adjacencies the SoT implies | `ospfSessionCompatibility` |
| BGP sessions compatible and would establish, exactly the sessions in the SoT | `bgpSessionCompatibility`, `bgpSessionStatus` |
| Every route-map permits exactly the expected prefixes | `testRoutePolicies` |
| Default route only on the edges, learned from the ISP | `routes` |
| ISP receives only the two public /28s, no RFC 1918 | `routes` on isp1 |
| Each edge learns exactly the other site's /16 over the VPN | `routes` |
| The remote site is redistributed into OSPF as E2 | `routes` |
| LON -> MAN traffic leaves lon-edge on `wg0` | `traceroute` |
| No route from the internet to any internal subnet | `traceroute` |
| MAN users stay reachable after any single MAN link failure | `fork_snapshot(deactivate_interfaces=...)` + `traceroute` |
| The VPN is a single point of failure (documented, asserted) | same |

### Mutation tests

To show the checks are not vacuous, the suite also builds broken snapshots
and asserts the matching check fails: OSPF area mismatch, wrong BGP
remote-as, a typo in a route-map name, an export route-map that permits
everything to the ISP, and VPN filters removed on one or both sides. Two of
these show defence in depth: with only lon-edge's export filter removed, the
route-map test fails but the ISP's own inbound filter still stops the leak.

## Not covered by Batfish, and where it is tested instead

| Gap | Why | Covered by |
|-----|-----|-----------|
| nftables (zone firewall, edge input filter, NAT) | Batfish has no nftables parser. Its iptables support is for host nodes and does not filter forwarded traffic; on a router it only accepts the `mangle` table. | `tests/policy` evaluates `tests/flows.yaml` against the ruleset as loaded by the kernel; `tests/live/test_firewall.py` sends the same flows through the lab |
| `ip ospf hello-interval` / `dead-interval` | not in the FRR grammar | `netlab validate` (both ends must match); live OSPF tests; silent-failure test measures the dead interval |
| `default-information originate` | not in the FRR grammar, so internal routers have no default in the model | live `test_default_route_source`; `test_users_reach_internet_in_model` is a strict xfail that will flag when Batfish adds support |
| `neighbor ... ttl-security hops 1`, `maximum-prefix` | not in the grammar | live BGP tests (sessions only come up if GTSM matches on both ends) |
| OSPFv3, IPv6 RA/SLAAC | Batfish models little IPv6 | live OSPFv3 and IPv6 tests |
| WireGuard crypto, keys, handshakes | the tunnel is just an interface with a /31 to Batfish | live handshake test |
| DHCP, DNS, NTP, Linux bridge VLANs, STP | not network-device config | live tests |
| Timing (convergence) | Batfish computes the converged state only | live failover tests |

The list of tolerated unrecognised lines is `KNOWN_UNSUPPORTED` in
`tests/batfish/checks.py`. Adding a new FRR feature that Batfish cannot
parse makes `test_configs_parse_with_only_known_gaps` fail until the gap is
written down here and in that list.
