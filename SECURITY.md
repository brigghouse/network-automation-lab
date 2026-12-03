# Security policy

This repository is a lab: an emulated network that runs in containers on a
single machine or a CI runner. It is not meant to be exposed to a real
network.

## Reporting a vulnerability

Please report security issues privately through GitHub's
"Report a vulnerability" (Security tab -> Advisories) rather than in a public
issue. I aim to reply within a week.

## What is in scope

- Secrets committed to the repository (there should be none: WireGuard keys
  are generated on the edge routers at deploy time and never leave them).
- The CI workflow: actions are pinned to full commit SHAs, downloaded tools
  (containerlab, promtool, actionlint) are checked against SHA-256 sums, the
  workflow token is read-only (`permissions: contents: read`) and checkout
  does not persist credentials.
- Container images: base images are pinned by digest and updated by
  Dependabot. Alpine packages inside them are not version-pinned (Alpine
  removes old package versions from its mirrors), so a rebuild can pick up
  newer packages.

## Known lab shortcuts (by design)

- Containers run privileged (containerlab's default for `linux` nodes), which
  they need to create VLAN, bridge and WireGuard interfaces and load
  nftables rules. Do not run the lab on a host you are not prepared to give
  root to.
- The SSH server on the servers exists only as a "management port" for the
  firewall tests; password logins are disabled and no keys are installed.
- There is no BGP MD5/TCP-AO authentication (a shared secret would have to
  live in the repository); GTSM (`ttl-security hops 1`) and per-peer input
  filters protect the sessions instead.
