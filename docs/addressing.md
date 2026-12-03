# Addressing and VLAN plan

Everything below is generated from, and must match, `sot/network.yaml`.
`python -m netlab validate` checks for duplicate addresses, subnet mismatches
on links, gateways outside their subnet, DHCP ranges that contain the
gateway, and VLANs used on a port but not defined.

Only documentation and private ranges are used: 192.0.2.0/24, 198.51.100.0/24
and 203.0.113.0/24 (RFC 5737), 2001:db8::/32 (RFC 3849), 10.0.0.0/8 and
172.16.0.0/12 (RFC 1918), AS 64500 (RFC 5398) and AS 65101/65102 (RFC 6996).

## Autonomous systems and blocks

| Site | AS | Internal aggregate | Public block (advertised to ISP) | IPv6 |
|------|----|--------------------|----------------------------------|------|
| ISP (simulated) | 64500 | - | 203.0.113.0/24 (test "internet") | - |
| London (LON) | 65101 | 10.1.0.0/16 | 198.51.100.0/28 | 2001:db8:10::/48 |
| Manchester (MAN) | 65102 | 10.2.0.0/16 | 198.51.100.16/28 | - |

Each edge router holds a `blackhole` static route for its aggregate and its
public block. That route is what `network` in BGP announces, so the
announcement stays stable when any single internal subnet goes away.

## VLANs (London)

| VLAN | Name | IPv4 | Gateway (lon-fw) | IPv6 | Addressing |
|-----:|------|------|------------------|------|------------|
| 10 | USERS | 10.1.10.0/24 | 10.1.10.1 on `eth2.10` | 2001:db8:10:10::/64, gw ::1 | DHCP 10.1.10.100-199 (12 h); reservation lon-pc1 = .50; SLAAC from lon-fw RAs |
| 20 | SERVERS | 10.1.20.0/24 | 10.1.20.1 on `eth2.20` | 2001:db8:10:20::/64, gw ::1 | static |
| - | DMZ (own port, untagged) | 10.1.30.0/24 | 10.1.30.1 on `eth3` | - | static |

The trunk `lon-sw:eth1 <-> lon-fw:eth2` carries VLANs 10 and 20 tagged and
nothing untagged (no native VLAN, no VLAN 1 on any port). Access ports have
BPDU guard on.

## Manchester LAN

| Segment | IPv4 | Gateway | Addressing |
|---------|------|---------|------------|
| MAN users | 10.2.10.0/24 | 10.2.10.1 on man-dist2 `eth3` | DHCP 10.2.10.100-199; reservation man-pc1 = .50 |

## Point-to-point links (/31, RFC 3021; /127 for IPv6)

| Link | Subnet | A side | B side | Routing |
|------|--------|--------|--------|---------|
| isp1 eth1 - lon-edge eth1 | 192.0.2.0/31 | .0 isp1 | .1 lon-edge | eBGP 64500-65101, GTSM |
| isp1 eth2 - man-edge eth1 | 192.0.2.2/31 | .2 isp1 | .3 man-edge | eBGP 64500-65102, GTSM |
| isp1 eth3 - inet1 eth1 | 203.0.113.0/24 | .1 isp1 | .10 inet1 | connected |
| lon-edge eth2 - lon-fw eth1 | 10.1.254.0/31, 2001:db8:10:fe::/127 | .0 / ::0 | .1 / ::1 | OSPF + OSPFv3 area 0, p2p |
| man-edge eth2 - man-dist1 eth1 | 10.2.254.0/31 | .0 | .1 | OSPF area 0, p2p, cost 10 |
| man-edge eth3 - man-dist2 eth1 | 10.2.254.2/31 | .2 | .3 | OSPF area 0, p2p, cost 10 |
| man-dist1 eth2 - man-dist2 eth2 | 10.2.254.4/31 | .4 | .5 | OSPF area 0, p2p, cost 10 |
| lon-edge wg0 - man-edge wg0 (WireGuard) | 172.16.0.0/31 | .0 | .1 | eBGP 65101-65102, timers 3/9 |

WireGuard underlay: 192.0.2.1:51820 <-> 192.0.2.3:51820, MTU 1420,
allowed-IPs = tunnel /31 + the other site's /16. TCP MSS is clamped to the
route MTU on traffic leaving through `wg0`.

OSPF timers on every transit link: hello 1 s, dead 4 s.

## Loopbacks and router IDs

| Router | Loopback / router ID | Extra loopback |
|--------|----------------------|----------------|
| isp1 | (router ID 203.0.113.1) | - |
| lon-edge | 10.1.255.1, 2001:db8:10:ffff::1 | 198.51.100.1 (NAT address) |
| lon-fw | 10.1.255.2, 2001:db8:10:ffff::2 | - |
| man-edge | 10.2.255.1 | 198.51.100.17 (NAT address) |
| man-dist1 | 10.2.255.2 | - |
| man-dist2 | 10.2.255.3 | - |

## Hosts and services

| Host | Address | Services |
|------|---------|----------|
| lon-pc1 | DHCP 10.1.10.50, SLAAC | client |
| lon-srv1 | 10.1.20.10, 2001:db8:10:20::10 | web :80, SSH :22, DNS :53 (`lab.internal`), NTP :123 |
| lon-mon1 | 10.1.20.20, 2001:db8:10:20::20 | Prometheus, blackbox_exporter, SSH |
| lon-dmz1 | 10.1.30.10 | web :80 (published as 198.51.100.1:80 via DNAT) |
| man-pc1 | DHCP 10.2.10.50 | client |
| inet1 | 203.0.113.10 | web :80, "whoami" :8080 (replies with the source IP it sees) |

## NAT

| Edge | Type | Rule |
|------|------|------|
| lon-edge | SNAT | 10.1.0.0/16 out of `eth1` -> 198.51.100.1 |
| lon-edge | DNAT | 198.51.100.1 tcp/80 in on `eth1` -> 10.1.30.10:80 |
| man-edge | SNAT | 10.2.0.0/16 out of `eth1` -> 198.51.100.17 |

Traffic between the sites goes through `wg0` and is never NATed.

## Out-of-band management

Every container's `eth0` sits on the containerlab management network
172.20.20.0/24 (fixed addresses .10-.34). It is used for `docker exec`
automation and Prometheus scrapes only: the deploy step removes the default
route Docker installs on `eth0`, so data-plane traffic can never leak into
the management network.
