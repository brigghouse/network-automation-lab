# OSPF neighbour stuck in EXSTART / EXCHANGE

**Alert:** `OSPFNeighbourMissing` (`frr_ospf_neighbors_full < frr_ospf_neighbors_expected`).
**Usual cause:** interface MTU differs between the two ends.

## Symptom

The neighbour is seen (hellos work, so area, timers, subnet and network type
already match) but it never reaches `Full`. Captured in this lab after
setting `mtu 1400` on man-dist1 `eth2`:

```
man-dist2# show ip ospf neighbor
Neighbor ID     Pri State           Up Time         Dead Time Address         Interface
10.2.255.1        1 Full/-          5m47s              3.993s 10.2.254.2      eth1:10.2.254.3
10.2.255.2        1 ExStart/-       12.069s            3.929s 10.2.254.4      eth2:10.2.254.5
```

## Why

In EXSTART the routers exchange empty Database Description (DBD) packets to
agree who is master. Each DBD carries the interface MTU. A router that
receives a DBD with an MTU larger than its own interface MTU ignores it
(RFC 2328 10.6), so the exchange never completes and the adjacency loops in
EXSTART/EXCHANGE. Hellos are small and do not carry MTU, which is why the
neighbour is still listed.

## Commands

```
man-dist1# show ip ospf interface eth2
eth2 is up
  ifindex 52, MTU 1400 bytes, BW 10000 Mbit <UP,LOWER_UP,BROADCAST,RUNNING,MULTICAST>
  Internet Address 10.2.254.4/31, Broadcast 255.255.255.255, Area 0.0.0.0
  MTU mismatch detection: enabled
man-dist1$ ip link show eth2 | head -1
52: eth2@if51: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1400 ...
man-dist2$ ip link show eth2 | head -1
51: eth2@if52: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 ...
```

Compare the MTU on both ends. Other EXSTART/EXCHANGE causes, less common:
duplicate router IDs (`show ip ospf` on both; `netlab validate` rejects
duplicates), or a filter dropping unicast OSPF (DBDs are unicast on some
network types while hellos are multicast). On the edges the input chain
allows OSPF only on interfaces that run it:
`nft list chain inet filter input | grep -i ospf`.

## Fix

Make the MTU equal on both ends (the right fix). `ip ospf mtu-ignore` makes
the adjacency form but hides a real problem: large packets would still be
dropped on that link.

In this lab the MTU is not part of the SoT for veth links, so a mismatch can
only come from manual changes. Restore with `ip link set eth2 mtu 1500`;
the adjacency reaches Full within a few seconds:

```
man-dist1# show ip ospf neighbor
10.2.255.3        1 Full/-          7.292s             3.710s 10.2.254.5      eth2:10.2.254.4
```

## Other stuck states, for reference

| State | Typical cause |
|-------|---------------|
| no neighbour at all | different subnet, area, hello/dead timers, network type, authentication, or OSPF not enabled / passive |
| `Init` | one-way: we hear them, they do not hear us (filter, one-way link) |
| `2-Way` (broadcast networks) | normal between two DROthers |
| `ExStart`/`Exchange` | MTU mismatch, duplicate router ID |
| `Loading` | LSA requests not answered (corrupt or dropped LSUs) |

Hello/dead mismatch cannot be seen by Batfish (it does not parse the
timers), which is why `netlab validate` checks both ends of every link.
