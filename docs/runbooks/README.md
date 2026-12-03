# Runbooks

Each runbook gives symptoms, the commands to run (in the lab: `docker exec -it
clab-nal-<node> sh`, then `vtysh` for FRR), what good and bad output looks
like, and the fix. Outputs shown were captured from this lab; timers and
counters will differ.

| Runbook | Alert |
|---------|-------|
| [BGP session down](bgp-session-down.md) | `BGPSessionDown` |
| [OSPF neighbour stuck in EXSTART/EXCHANGE](ospf-neighbour-stuck.md) | `OSPFNeighbourMissing` |
| [Asymmetric routing through the firewall](asymmetric-routing.md) | `TargetUnreachable`, user reports |
| [DNS failure](dns-failure.md) | user reports, `blackbox-http` failures |
| [Interface down](interface-down.md) | `InterfaceDown` |
