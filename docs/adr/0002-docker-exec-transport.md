# ADR 0002: plain Python over `docker exec`, not Nornir/Netmiko over SSH

**Status:** accepted

## Context

The automation must render configs from one source of truth, show a diff
before changing anything, apply only what differs, and report zero changes
on a second run. Common choices are Nornir with Netmiko or scrapli over SSH,
or Ansible.

The devices are containers. FRR has no SSH server; Netmiko/scrapli would
have to log in to a Linux shell and then drive `vtysh` interactively, which
means adding sshd, users and keys to every image, and screen-scraping a CLI
that already has a JSON mode and an official reload tool.

## Decision

- Transport: `docker exec` (`netlab/transport.py`). No credentials, works
  even when the data plane is broken, and it is the management channel
  containerlab itself uses.
- FRR changes go through FRR's own `frr-reload.py`: `--test` gives the exact
  lines that would be added or removed (used for `netlab deploy --check`),
  `--reload` applies only those lines. After a reload the tool runs `--test`
  again and fails if anything is still different, which catches templates
  that are not in FRR's canonical form (they would otherwise "change" on
  every run).
- Linux state (sysctls, VLAN subinterfaces, bridge VLANs, addresses, routes,
  WireGuard peers, files, services) is read as JSON (`ip -j`, `bridge -j`,
  `wg show dump`), compared with the desired state in
  `generated/configs/<node>/state.json`, and only the differences are
  applied. The comparison functions are pure and unit-tested without a lab
  (`tests/unit/test_linux_plan.py`).
- Nodes are handled in parallel (thread pool) in four ordered phases: base
  Linux state, WireGuard keys, WireGuard peers, then configs/FRR/services.

## Consequences

- The deploy engine (transport, planner, deploy) is about 700 lines of
  Python instead of a framework, with no dependency beyond Jinja2, PyYAML
  and jsonschema.
- The same design would carry to real devices by swapping the transport:
  the planner needs "read state as structured data" and "run a command",
  which on IOS-XE/EOS/Junos would be NETCONF/RESTCONF/eAPI or scrapli.
- Not using Nornir means no inventory plugins, no connection plugins and no
  per-task result objects. For 13 nodes that is a fair trade; for hundreds
  of devices across many sites Nornir's inventory and concurrency model
  would be worth adopting.
- WireGuard private keys are generated on each edge at deploy time and never
  leave it; only public keys are exchanged. Nothing secret is in git.
