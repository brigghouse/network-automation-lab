# Config backups

`make backup` (or `python -m netlab backup`) writes the running state of every
node here, one folder per node:

| File | Source | Notes |
|------|--------|-------|
| `running-config.txt` | `vtysh -c "show running-config"` | header lines and FRR build version removed |
| `ipv4-routes.json`, `ipv6-routes.json` | `show ip route json` | uptimes and internal IDs removed, keys sorted |
| `nftables.txt` | `nft -s list ruleset` | stateless listing, so packet counters do not show as changes |
| `addresses.txt` | `ip -br addr` | management `eth0` and link-local addresses removed |
| `bridge-vlans.txt` | `bridge vlan show` | lon-sw only |
| `wireguard.txt` | `wg show wg0 dump` | keys redacted; listen port, endpoint and allowed IPs kept |

Two backups of an unchanged lab are byte-identical, so `git diff` on this
folder shows only real changes. The folder is git-ignored because every lab
run is disposable; CI uploads each run's backups as a build artifact.
