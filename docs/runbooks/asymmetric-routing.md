# Asymmetric routing through the firewall

**Symptom:** some connections through lon-fw fail although the policy allows
them. Typical pattern: ping works, TCP connects (or appears to) and then
hangs, or works one way only. The `invalid state` counter on lon-fw rises.

## Why it breaks a stateful firewall

lon-fw tracks every connection (conntrack). A TCP session is only
`established` once the firewall has seen the SYN and the SYN-ACK. If the
reply takes another path, lon-fw sees the client's ACK and data for a
connection it never saw complete; conntrack classifies those packets as
`invalid` and `ct state invalid counter drop` drops them. The offline test
`tests/policy::test_invalid_state_is_dropped` pins this behaviour.

How it happens in practice:

- A server has a second interface or a static route that bypasses the
  firewall (for example a host route to a user subnet via another router).
- Two firewalls or two exits with ECMP or different metrics, so the flows go
  out through one and come back through the other.
- A NAT device on one path only.

In this lab the design avoids it: each site has one exit (lon-fw inside,
lon-edge at the edge), hosts have a single default route, and the deploy
step removes Docker's default route on the management interface so traffic
cannot return via `eth0`.

## Commands

```
# 1. Is the firewall dropping invalid packets? Watch the counter move.
lon-fw$ nft list chain inet filter forward | grep invalid
    ct state invalid counter packets 0 bytes 0 drop comment "invalid state (often asymmetric routing)"

# 2. Which path does each direction take?
lon-pc1$ traceroute -n 10.1.20.10
lon-srv1$ traceroute -n 10.1.10.50
lon-srv1$ ip route get 10.1.10.50          # must be: via 10.1.20.1 dev eth1

# 3. Trace one flow through nftables (rule-by-rule verdicts)
lon-fw$ nft insert rule inet filter forward ip saddr 10.1.10.50 ip daddr 10.1.20.10 meta nftrace set 1
lon-fw$ nft monitor trace
# ... reproduce, read the verdicts, then delete the trace rule:
lon-fw$ nft -a list chain inet filter forward | grep nftrace
lon-fw$ nft delete rule inet filter forward handle <handle>

# 4. On the wire: do you see both directions on the same interfaces?
lon-fw$ tcpdump -ni eth2.10 host 10.1.10.50 and tcp port 80
lon-fw$ tcpdump -ni eth2.20 host 10.1.10.50 and tcp port 80
```

Expected (symmetric): SYN in on `eth2.10`, out on `eth2.20`; SYN-ACK in on
`eth2.20`, out on `eth2.10`. Asymmetric: the SYN-ACK never appears on lon-fw,
and the next client packet is dropped as invalid.

Also check reverse-path filtering: `net.ipv4.conf.<if>.rp_filter=1` drops
packets arriving on an interface that is not the best return path. The
edges use strict RPF on the WAN interface only; on internal routers it is
off (`net.ipv4.conf.all.rp_filter=0`, set by the deploy step).

## Fix

Fix the routing, not the firewall: make the return path go through the
same firewall (remove the bypass route, align metrics, or use one exit per
zone). Loosening conntrack (`nf_conntrack_tcp_loose`, accepting `invalid`)
hides the problem and weakens the firewall.
