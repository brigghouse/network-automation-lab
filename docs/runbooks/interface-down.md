# Interface down

**Alert:** `InterfaceDown` (node_exporter `node_network_info{operstate!="up"}` on
`eth1+` or a VLAN subinterface for 15 s). `wg0` reports operstate `unknown`
by design and is covered by `BGPSessionDown` instead.

## Commands

```
man-edge$ ip -br link
man-edge$ ip -s link show eth3          # errors, drops, carrier changes
man-edge# show interface eth3
man-edge# show ip ospf neighbor         # which adjacency went away
man-dist2# show ip route 10.2.255.1     # has traffic moved to the backup path?
```

| Output | Meaning |
|--------|---------|
| `state DOWN`, flags without `UP` | administratively down (`ip link set eth3 down`) |
| `NO-CARRIER`, `state LOWERLAYERDOWN` | the far end or the "cable" (veth peer) is down |
| `UP,LOWER_UP` but the OSPF neighbour is gone | silent failure: carrier up, packets lost; see the dead interval |

For a VLAN subinterface (`eth2.10`), `LOWERLAYERDOWN` means the parent
(`eth2`, the trunk) is down: every VLAN on it is affected.

## Impact in this lab

The Manchester triangle has a backup path for each internal link; the live
test `test_link_down_reconverges` measures the reroute after loss of carrier
and `test_silent_failure_waits_for_dead_interval` measures it when carrier
stays up (OSPF must wait for the 4 s dead interval; BFD would cut this to
well under a second). Single points of failure: each site's WAN link, the
London trunk, and the VPN.

## Fix

Bring the interface back (`ip link set eth3 up`), then confirm OSPF Full,
the route back on the primary next hop, and `make check` reporting no drift.
