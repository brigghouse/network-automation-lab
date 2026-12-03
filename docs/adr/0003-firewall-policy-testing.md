# ADR 0003: test the nftables policy against the kernel's own parse, because Batfish cannot

**Status:** accepted

## Context

The zone firewall (lon-fw) is the most important policy in the network: users
must reach the web server but not management ports, and the DMZ must not
open connections inward. Batfish would be the natural place to prove this
offline, but:

- Batfish has no nftables parser.
- Its iptables support is for "host" nodes; it does not apply the FORWARD
  chain to routed traffic (checked against the pinned Batfish version: the
  filters are parsed but not attached to interfaces), and as an overlay on a
  router it only accepts the `mangle` table.
- Rendering the policy a second time in a vendor syntax Batfish does
  understand would test a translation, not the ruleset that runs.

## Decision

1. The policy is written once, as zone rules in `sot/network.yaml`, and
   rendered to nftables.
2. The expected behaviour is written once, as flows in `tests/flows.yaml`
   (source, destination, protocol, port, allow/deny).
3. Offline (`tests/policy`): the rendered file is loaded by the real `nft`
   binary into a throwaway network namespace, read back with
   `nft -j list ruleset`, and every flow is evaluated against the forward
   chain by `netlab/nftsim.py`. The evaluator supports only the expressions
   the lab uses and raises an error on anything else, so an unsupported rule
   cannot silently pass. A mutation test inserts a bad rule and checks that
   the DMZ flows fail.
4. Live (`tests/live/test_firewall.py`): the same flows are sent through the
   running lab with nc, dig, chronyd and ping. A TCP deny first proves the
   port is open on the destination, so it can only pass because the
   firewall dropped the packet.
5. Batfish keeps what it is good at: routing, route policy and forwarding.

## Consequences

- The evaluator is our code, and could be wrong where the kernel is right.
  The live tests are the backstop: a disagreement between the offline and
  live result for the same flow shows up as a test failure on one side.
- Stateful behaviour is modelled only as far as the tests need it
  (`established` and `invalid` packets).
- NAT and the edge input filters are not evaluated offline; they are
  covered by the live tests (SNAT source address, DNAT publication, BGP and
  WireGuard only from configured peers).
