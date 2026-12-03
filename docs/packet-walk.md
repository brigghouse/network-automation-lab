# Packet walk: lon-pc1 opens http://203.0.113.10:8080 (users to internet)

One TCP SYN from a London user to the test server on the "internet", hop by
hop, with the commands that show each step in the lab. Addresses are from
[addressing.md](addressing.md).

```mermaid
sequenceDiagram
    participant PC as lon-pc1 10.1.10.50
    participant SW as lon-sw (br0)
    participant FW as lon-fw
    participant ED as lon-edge
    participant ISP as isp1
    participant IN as inet1 203.0.113.10
    PC->>SW: untagged frame, dst MAC = lon-fw eth2.10
    SW->>FW: 802.1Q tag 10 on trunk eth1
    FW->>FW: route (OSPF E2 default), nft forward: users -> outside accept, conntrack NEW
    FW->>ED: 10.1.10.50 -> 203.0.113.10 on eth1
    ED->>ED: route (BGP default), nft forward accept, SNAT to 198.51.100.1
    ED->>ISP: 198.51.100.1 -> 203.0.113.10
    ISP->>IN: connected 203.0.113.0/24
    IN-->>PC: SYN-ACK retraces the path; conntrack reverses NAT on lon-edge
```

## 1. lon-pc1: is the destination local?

lon-pc1 got 10.1.10.50/24, router 10.1.10.1 and DNS 10.1.20.10 from DHCP
(dnsmasq on lon-fw, reservation by hostname). 203.0.113.10 is outside
10.1.10.0/24, so the packet goes to the default gateway.

```
lon-pc1$ ip route get 203.0.113.10
203.0.113.10 via 10.1.10.1 dev eth1 src 10.1.10.50
lon-pc1$ ip neigh show 10.1.10.1        # ARP for the gateway, resolved once
```

L2 frame: src MAC lon-pc1 eth1, dst MAC lon-fw eth2.10, EtherType 0x0800.
L3: 10.1.10.50 -> 203.0.113.10, TTL 64. L4: TCP SYN, ephemeral source port
-> 8080.

## 2. lon-sw: access port to trunk

`eth2` is an access port in VLAN 10 (PVID, egress untagged). The frame
arrives untagged and is classified into VLAN 10. The bridge looks up the
destination MAC in VLAN 10's forwarding table and finds it behind the trunk
`eth1`, where VLAN 10 is allowed tagged. The frame leaves with an 802.1Q
tag, VID 10.

```
lon-sw$ bridge vlan show
lon-sw$ bridge fdb show br br0 | grep 'vlan 10'
```

A frame from lon-pc1 can never reach VLAN 20 at layer 2: the port only
belongs to VLAN 10 (`tests/live/test_l2.py::test_vlan_isolation`).

## 3. lon-fw: route, then filter

The tag tells the kernel the frame belongs to `eth2.10` (the router-on-a-stick
subinterface). TTL drops to 63.

Routing: there is no specific route for 203.0.113.10, so the OSPF default
wins. lon-edge originates it with `default-information originate` because it
has a BGP default from the ISP.

```
lon-fw$ vtysh -c 'show ip route 203.0.113.10'
Routing entry for 0.0.0.0/0
  Known via "ospf", distance 110, metric 10, best
  Last update 00:16:38 ago
  * 10.1.254.0, via eth1, weight 1
```

Filtering (nftables `inet filter forward`, policy drop): the packet is NEW,
so `ct state established,related` does not match. Rules are checked in the
order of `sot/network.yaml`; `users-ping` does not match (not ICMP) and
`users-out` (`iifname "eth2.10" oifname "eth1" accept`) does. Conntrack
creates an entry, which is what lets the reply back in later.

```
lon-fw$ nft list chain inet filter forward | grep users-out   # counter goes up
lon-fw$ nft monitor trace   # after: nft insert rule inet filter forward ip saddr 10.1.10.50 meta nftrace set 1
```

## 4. lon-edge: route, filter, SNAT

Arrives on `eth2`. The BGP default (via isp1, 192.0.2.0) points out of
`eth1`. The forward chain allows `eth2 -> eth1`. Then, in the NAT
postrouting hook, `oifname "eth1" ip saddr 10.1.0.0/16 snat to 198.51.100.1`
rewrites the source address. The internal address never reaches the ISP,
and the ISP only has a route to 198.51.100.0/28 (learned from lon-edge by
BGP), so the reply can come back.

```
lon-edge$ vtysh -c 'show bgp ipv4 unicast 0.0.0.0/0'
lon-edge$ nft list table ip nat        # snat counter goes up
```

Strict reverse-path filtering is on for `eth1` (BCP 38), so a packet
arriving from the internet with a source that would not be routed back out
of `eth1` is dropped.

## 5. isp1 and inet1

isp1 has 203.0.113.0/24 connected on `eth3`, ARPs for 203.0.113.10 and
delivers the frame. inet1's port 8080 service answers with the source
address it saw:

```
lon-pc1$ nc 203.0.113.10 8080 </dev/null
198.51.100.1
```

## 6. The reply

inet1 sends the SYN-ACK to 198.51.100.1. isp1 routes it to lon-edge by the
BGP route for 198.51.100.0/28. lon-edge's conntrack entry matches it,
reverses the NAT (destination back to 10.1.10.50) and the forward chain
accepts it as `established`. lon-fw also sees `established` and forwards it
on `eth2.10`; lon-sw tags/untags it into VLAN 10 and lon-pc1 receives it.

The reply must come back through lon-fw. If it took another path, lon-fw
would see the client's next packet (an ACK) without having seen the SYN-ACK,
conntrack would mark it `invalid`, and the `ct state invalid drop` rule would
drop it. That is the asymmetric-routing failure described in
[runbooks/asymmetric-routing.md](runbooks/asymmetric-routing.md).

## Variation: the same user to Manchester (10.2.10.50)

lon-fw has a specific OSPF E2 route for 10.2.0.0/16 (lon-edge redistributes
the BGP route learned over the tunnel), so the default is not used. lon-edge
sends it out of `wg0`: no NAT (the SNAT rule only matches `oifname "eth1"`),
the SYN's MSS is clamped to fit the 1420-byte tunnel MTU, and WireGuard
encrypts it into a UDP packet 192.0.2.1:51820 -> 192.0.2.3:51820 that
crosses the ISP like any other traffic. `traceroute` from lon-pc1 shows
10.1.10.1, 10.1.254.0, 172.16.0.1, ... (`test_cross_site_path_uses_tunnel`).
