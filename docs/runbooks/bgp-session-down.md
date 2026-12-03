# BGP session down

**Alert:** `BGPSessionDown` (`frr_bgp_peer_up == 0` for 15 s).
**Impact:** ISP session down: the site loses its internet default route (the
OSPF default is withdrawn too, because `default-information originate` has
no `always`). VPN session down: the sites cannot reach each other; each
edge still has the other site's /16 only as long as the session is up.

## 1. Which session, and in what state?

```
lon-edge# show bgp summary
Neighbor        V         AS   MsgRcvd   MsgSent   TblVer  InQ OutQ  Up/Down State/PfxRcd   PfxSnt Desc
172.16.0.1      4      65102         0         0        0    0    0    never       Active        0 man-edge over
192.0.2.0       4      64500        28        25        4    0    0 00:15:31            2        1 isp1 transit
```

The `State/PfxRcd` column is the state when the session is not up:

| State | Meaning | Look at |
|-------|---------|---------|
| `Idle` | not even trying (admin shut, max-prefix tripped, no route to peer) | `show bgp neighbors X` "Last reset" |
| `Active` / `Connect` | TCP to port 179 is not completing | reachability, filters, GTSM |
| `OpenSent` / `OpenConfirm` | TCP up, OPEN rejected | AS number, router-id, timers |
| a number | Established, that many prefixes accepted | if 0, check route-maps |

```
lon-edge# show bgp neighbors 172.16.0.1
  ... BGP state = Active
  Last reset ..., reason ...
```

## 2. Can the routers reach each other?

```
lon-edge$ ping -c 3 172.16.0.1          # VPN peer: needs the tunnel
lon-edge$ ping -c 3 192.0.2.0           # ISP peer: directly connected
lon-edge$ wg show wg0                    # VPN: "latest handshake" must be recent
```

For the VPN session the tunnel has to be up first. No handshake means
WireGuard is the problem: underlay reachability to 192.0.2.3:51820, the
peer's public key, or the edge input filter (see below).

## 3. Is the firewall on the edge dropping it?

The edge input chain only accepts tcp/179 from configured neighbours and
udp/51820 from the configured WireGuard peer. Counters show what is being
dropped:

```
lon-edge$ nft list chain inet filter input
   ip saddr 192.0.2.0 tcp dport 179 counter packets 41 bytes 2400 accept comment "BGP from isp1"
   ...
   counter packets 7 bytes 420 comment "input default drop"
```

A rising "input default drop" counter while the session is `Active` means a
neighbour address in the SoT does not match what the peer actually uses.

## 4. Configuration mismatches

- **AS number:** `remote-as` must equal the peer's local AS. Batfish
  (`bgpSessionCompatibility`) and `netlab validate` both catch this before
  deploy.
- **GTSM (`ttl-security hops 1`):** must be on both sides. If only one side
  has it, the other side's packets arrive with TTL 1 instead of 255 and are
  dropped silently; the session sits in `Active`.
- **Timers:** the VPN session uses 3/9 s. A mismatch is not fatal (the lower
  hold time is negotiated) but makes failure detection inconsistent.
- **max-prefix:** if the peer sends more than `maximum-prefix`, FRR tears the
  session down and leaves it `Idle`. `show bgp neighbors X` shows
  "Maximum prefix received".

## 5. Up, but no routes?

```
lon-edge# show bgp ipv4 unicast neighbors 172.16.0.1 received-routes   # needs soft-reconfiguration inbound
lon-edge# show bgp ipv4 unicast neighbors 172.16.0.1 routes            # accepted after policy
lon-edge# show route-map RM-LON-VPN-IN
```

An empty `routes` list with a non-empty peer advertisement means the inbound
route-map denies everything. The Batfish test
`test_route_maps_permit_exactly_the_expected_prefixes` checks every
route-map offline.

## Fix

Correct the value in `sot/network.yaml`, then `make render check configure`.
`netlab deploy --check` shows the exact FRR lines that will change before
anything is applied. To reset a stuck session without a config change:
`clear bgp 172.16.0.1` (hard) or `clear bgp 172.16.0.1 soft` (re-run policy).
