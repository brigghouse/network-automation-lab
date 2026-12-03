"""Push the generated state to the running lab, idempotently.

`netlab deploy --check` prints every change it would make (with unified
diffs for files and FRR's own reload diff for routing config) and exits 2
if anything differs; `netlab deploy` applies the changes. A second
`netlab deploy` on an unchanged lab reports zero changes, and CI asserts that.
"""

from __future__ import annotations

import difflib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import linux
from .linux import Change
from .model import REPO_ROOT
from .transport import DockerExec, TransportError

FRR_RELOAD = "/usr/lib/frr/frr-reload.py"
FRR_CANDIDATE = "/etc/frr/frr.conf.netlab"
# Lines frr-reload always reports because they are not real config state.
FRR_IGNORED = ("frr version", "line vty", "exit", "end")


@dataclass
class NodeResult:
    node: str
    changes: list[Change] = field(default_factory=list)
    diffs: list[str] = field(default_factory=list)
    error: str | None = None


def load_states(generated: Path, nodes: list[str] | None = None) -> dict[str, dict[str, Any]]:
    states = {}
    for p in sorted((generated / "configs").glob("*/state.json")):
        st = json.loads(p.read_text())
        if nodes is None or st["node"] in nodes:
            states[st["node"]] = st
    return states


# --------------------------------------------------------------------------
# FRR via frr-reload.py
# --------------------------------------------------------------------------


def parse_frr_reload(output: str) -> list[str]:
    """Turn `frr-reload.py --test` output into one line per real change.

    frr-reload repeats the parent context ("interface eth1", "router bgp N")
    around every changed line and adds `exit` markers. This folds that into
    "+ interface eth1 :: ip address 10.0.0.1/31" style lines, drops the
    lines that are not configuration state, and removes duplicates.
    """
    entries: dict[str, None] = {}
    section = None
    stack: list[tuple[int, str]] = []
    pending_ctx: str | None = None
    for raw in output.splitlines():
        line = raw.rstrip()
        if line.startswith("Lines To Delete"):
            section, stack, pending_ctx = "-", [], None
            continue
        if line.startswith("Lines To Add"):
            section, stack, pending_ctx = "+", [], None
            continue
        stripped = line.strip()
        if not section or not stripped or set(stripped) == {"="}:
            continue
        if stripped in ("exit", "exit-address-family", "exit-vrf", "end"):
            if pending_ctx:
                entries.setdefault(f"{section} {pending_ctx}", None)
                pending_ctx = None
            continue
        indent = len(line) - len(line.lstrip(" "))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if indent == 0 and (stripped.startswith(FRR_IGNORED) or stripped.startswith("hostname ")):
            continue
        if indent == 0:
            if pending_ctx:
                entries.setdefault(f"{section} {pending_ctx}", None)
            pending_ctx = stripped
            stack = [(0, stripped)]
            continue
        pending_ctx = None
        path = " :: ".join(c for _, c in stack) + " :: " + stripped
        stack.append((indent, stripped))
        entries.setdefault(f"{section} {path}", None)
    if pending_ctx:
        entries.setdefault(f"{section} {pending_ctx}", None)
    # a bare context line is redundant when one of its children is listed
    keys = list(entries)
    return [k for k in keys if not any(o.startswith(k + " :: ") for o in keys)]


def wait_for_frr(dx: DockerExec, timeout: float = 90) -> None:
    """FRR daemons start a few seconds after the container; wait for vtysh."""
    deadline = time.monotonic() + timeout
    while dx.run("vtysh -c 'show version'", check=False).returncode != 0:
        if time.monotonic() > deadline:
            raise TransportError(f"{dx.container}: FRR did not answer on vtysh within {timeout:.0f}s")
        time.sleep(2)


def frr_diff(dx: DockerExec, config: str) -> list[str]:
    wait_for_frr(dx)
    dx.write_file(FRR_CANDIDATE, config)
    proc = dx.run(f"python3 {FRR_RELOAD} --test --stdout {FRR_CANDIDATE}", check=False, timeout=120)
    if proc.returncode != 0:
        raise TransportError(f"{dx.container}: frr-reload --test failed:\n{proc.stdout}\n{proc.stderr}")
    return parse_frr_reload(proc.stdout)


def frr_apply(dx: DockerExec, config: str) -> list[str]:
    pending = frr_diff(dx, config)
    if not pending:
        return []
    proc = dx.run(f"python3 {FRR_RELOAD} --reload --stdout {FRR_CANDIDATE}", check=False, timeout=180)
    if proc.returncode != 0:
        raise TransportError(f"{dx.container}: frr-reload failed:\n{proc.stdout}\n{proc.stderr}")
    dx.run(f"cp {FRR_CANDIDATE} /etc/frr/frr.conf")
    leftover = frr_diff(dx, config)
    if leftover:
        raise TransportError(
            f"{dx.container}: running config still differs after reload (template not in FRR canonical form?):\n" + "\n".join(leftover)
        )
    return pending


# --------------------------------------------------------------------------
# WireGuard
# --------------------------------------------------------------------------

WG_KEY = "/etc/wireguard/private.key"


def wg_public_key(dx: DockerExec) -> str | None:
    proc = dx.run(f"test -s {WG_KEY} && wg pubkey < {WG_KEY}", check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


def wg_observed(dx: DockerExec, interface: str) -> dict[str, Any]:
    """Parse `wg show <if> dump`. The first line holds the private key: it is
    dropped here and never logged."""
    proc = dx.run(f"wg show {interface} dump", check=False)
    if proc.returncode != 0:
        return {"present": False, "peers": {}}
    rows = [r.split("\t") for r in proc.stdout.strip().splitlines()]
    iface = rows[0] if rows else []
    peers = {}
    for r in rows[1:]:
        peers[r[0]] = {
            "endpoint": r[2],
            "allowed_ips": sorted(x for x in r[3].split(",") if x and x != "(none)"),
            "keepalive": 0 if r[7] == "off" else int(r[7]),
            "latest_handshake": int(r[4]),
        }
    return {
        "present": True,
        "public_key": iface[1] if len(iface) > 1 else "",
        "listen_port": int(iface[2]) if len(iface) > 2 and iface[2].isdigit() else 0,
        "peers": peers,
    }


def plan_wireguard_keys(st: dict[str, Any], dx: DockerExec, apply: bool) -> list[Change]:
    """Phase 1: every endpoint has a key pair and listens on its port."""
    wg = st["wireguard"]
    ifn = wg["interface"]
    changes: list[Change] = []
    my_pub = wg_public_key(dx)
    if my_pub is None:
        changes.append(Change("wireguard", "generate WireGuard private key (stays on the device)", [f"umask 077 && wg genkey > {WG_KEY}"]))
        if apply:
            dx.run(changes[-1].commands[0])
            my_pub = wg_public_key(dx)
    obs = wg_observed(dx, ifn)
    if not obs["present"]:
        changes.append(Change("wireguard", f"{ifn} does not exist yet", []))
        return changes
    if obs["public_key"] != my_pub or obs["listen_port"] != wg["listen_port"]:
        cmd = f"wg set {ifn} private-key {WG_KEY} listen-port {wg['listen_port']}"
        changes.append(Change("wireguard", f"{ifn}: load key, listen on udp/{wg['listen_port']}", [cmd]))
        if apply:
            dx.run(cmd)
    return changes


def plan_wireguard_peer(st: dict[str, Any], dx: DockerExec, apply: bool) -> list[Change]:
    """Phase 2: configure the peer using the public key read from the peer."""
    wg = st["wireguard"]
    ifn = wg["interface"]
    changes: list[Change] = []
    obs = wg_observed(dx, ifn)
    if not obs["present"]:
        return changes
    peer_pub = wg_public_key(DockerExec(wg["peer_container"]))
    if peer_pub is None:
        changes.append(Change("wireguard", f"peer {wg['peer_node']} has no key yet (generated on apply)", []))
        return changes
    want = {"endpoint": wg["endpoint"], "allowed_ips": wg["allowed_ips"], "keepalive": wg["keepalive"]}
    have = obs["peers"].get(peer_pub)
    if have is None or {k: have[k] for k in want} != want:
        cmd = (
            f"wg set {ifn} peer {peer_pub} endpoint {wg['endpoint']} "
            f"allowed-ips {','.join(wg['allowed_ips'])} persistent-keepalive {wg['keepalive']}"
        )
        changes.append(
            Change("wireguard", f"{ifn}: peer {wg['peer_node']} endpoint {wg['endpoint']} allowed-ips {','.join(wg['allowed_ips'])}", [cmd])
        )
        if apply:
            dx.run(cmd)
    for stale in sorted(set(obs["peers"]) - {peer_pub}):
        cmd = f"wg set {ifn} peer {stale} remove"
        changes.append(Change("wireguard", f"{ifn}: remove stale peer", [cmd]))
        if apply:
            dx.run(cmd)
    return changes


# --------------------------------------------------------------------------
# per-node phases
# --------------------------------------------------------------------------


def _run_changes(dx: DockerExec, changes: list[Change], apply: bool) -> None:
    if not apply:
        return
    for ch in changes:
        for cmd in ch.commands:
            dx.run(cmd)


def existing_sysctls(desired: dict[str, str], observed: dict[str, str]) -> dict[str, str]:
    """The desired sysctls whose /proc file exists now (the collect script reads a missing file as '')."""
    return {key: want for key, want in desired.items() if observed.get(key, "") != ""}


def phase_base(st: dict[str, Any], apply: bool) -> NodeResult:
    """sysctls, links, VLANs, bridge, addresses, routes."""
    res = NodeResult(st["node"])
    dx = DockerExec(st["container"])
    obs = json.loads(dx.out(linux.collect_script(list(st["sysctls"]))))
    # sysctls before addresses: IPv6 must be enabled before an IPv6 address is added.
    # Per-interface keys of interfaces that do not exist yet (VLAN sub-interfaces, WireGuard)
    # have no /proc path until the link is created, so they wait for the second pass.
    for planner in (
        lambda o: linux.plan_sysctls(existing_sysctls(st["sysctls"], o["sysctl"]), o["sysctl"]),
        lambda o: linux.plan_links(st["links"], o["link"], o["bridge_vlan"]),
        lambda o: linux.plan_sysctls(st["sysctls"], o["sysctl"]),
        lambda o: linux.plan_mgmt_default(o["route4"], o["route6"]) if st["remove_mgmt_default"] else [],
        lambda o: linux.plan_addresses(st["addresses"], o["addr"]),
        lambda o: linux.plan_routes(st["routes"], o["route4"], o["route6"]),
    ):
        changes = planner(obs)
        _run_changes(dx, changes, apply)
        res.changes.extend(changes)
        if changes and apply:
            obs = json.loads(dx.out(linux.collect_script(list(st["sysctls"]))))
    return res


def phase_wg_keys(st: dict[str, Any], apply: bool) -> NodeResult:
    res = NodeResult(st["node"])
    if "wireguard" in st:
        res.changes.extend(plan_wireguard_keys(st, DockerExec(st["container"]), apply))
    return res


def phase_wg_peers(st: dict[str, Any], apply: bool) -> NodeResult:
    res = NodeResult(st["node"])
    if "wireguard" in st:
        res.changes.extend(plan_wireguard_peer(st, DockerExec(st["container"]), apply))
    return res


def phase_config(st: dict[str, Any], apply: bool) -> NodeResult:
    """Config files, FRR, then services."""
    res = NodeResult(st["node"])
    dx = DockerExec(st["container"])
    restart: set[str] = set()
    for f in st["files"]:
        content = (REPO_ROOT / f["src"]).read_text(encoding="utf-8")
        current = dx.read_file(f["dest"])
        reload = f["reload"]
        loaded_ok = True
        if reload.startswith("nft "):
            loaded_ok = dx.run("nft list tables | grep -q 'table inet filter'", check=False).returncode == 0
        if current == content and loaded_ok:
            continue
        if current != content:
            diff = difflib.unified_diff(
                (current or "").splitlines(keepends=True),
                content.splitlines(keepends=True),
                fromfile=f"{st['node']}:{f['dest']} (running)",
                tofile=f"{st['node']}:{f['dest']} (generated)",
            )
            res.diffs.append("".join(diff))
        what = "update" if current is not None else "create"
        if current == content:
            what = "reload (file current, ruleset not loaded)"
        ch = Change("file", f"{what} {f['dest']}", [])
        if reload and not reload.startswith("service:"):
            ch.commands.append(reload)
        res.changes.append(ch)
        if apply:
            if current != content:
                dx.write_file(f["dest"], content, f["mode"])
            for cmd in ch.commands:
                dx.run(cmd)
        if reload.startswith("service:"):
            restart.add(reload.split(":", 1)[1])

    if "frr" in st:
        config = (REPO_ROOT / st["frr"]["config"]).read_text(encoding="utf-8")
        pending = frr_apply(dx, config) if apply else frr_diff(dx, config)
        if pending:
            res.changes.append(Change("frr", f"{len(pending)} FRR config line(s) via frr-reload", []))
            res.diffs.append(f"--- {st['node']}: FRR running-config vs generated (frr-reload.py --test)\n" + "\n".join(pending) + "\n")

    ps_lines = dx.out("ps -o pid,args").splitlines()[1:]
    for svc in st["services"]:
        pids = linux.pids_for(svc["cmd"], ps_lines)
        if pids and svc["name"] not in restart:
            continue
        verb = "restart" if pids else "start"
        res.changes.append(Change("service", f"{verb} {svc['name']}", []))
        if apply:
            if pids:
                dx.run(f"kill {' '.join(pids)}", check=False)
                dx.run("sleep 1", check=False)
            pre = {
                "dnsmasq": "mkdir -p /var/lib/misc",
                "chronyd": "mkdir -p /run/chrony /var/lib/chrony",
                "prometheus": "mkdir -p /var/lib/prometheus/data",
                "dropbear": "mkdir -p /etc/dropbear",
            }.get(svc["name"])
            if pre:
                dx.run(pre)
            dx.start_detached(svc["cmd"], f"/var/log/netlab/{svc['name']}.log")
    return res


PHASES = [
    ("base", phase_base),
    ("wireguard-keys", phase_wg_keys),
    ("wireguard-peers", phase_wg_peers),
    ("config", phase_config),
]


def run(
    generated: Path, apply: bool, nodes: list[str] | None = None, workers: int = 8, verbose: bool = True
) -> dict[str, list[NodeResult]]:
    states = load_states(generated, nodes)
    if not states:
        raise SystemExit("no node state found; run `python -m netlab render` first")
    results: dict[str, list[NodeResult]] = {}
    for phase_name, fn in PHASES:

        def safe(st: dict[str, Any], fn=fn) -> NodeResult:
            try:
                return fn(st, apply)
            except (TransportError, json.JSONDecodeError) as exc:
                return NodeResult(st["node"], error=str(exc))

        with ThreadPoolExecutor(max_workers=workers) as pool:
            out = list(pool.map(safe, states.values()))
        results[phase_name] = out
        errors = [r for r in out if r.error]
        if errors:
            for r in errors:
                print(f"ERROR [{phase_name}] {r.node}: {r.error}", file=sys.stderr)
            break
    if verbose:
        print_report(results, apply)
    return results


def print_report(results: dict[str, list[NodeResult]], apply: bool) -> None:
    per_node: dict[str, list[Change]] = {}
    for out in results.values():
        for r in out:
            per_node.setdefault(r.node, []).extend(r.changes)
            for d in r.diffs:
                if d.strip():
                    print(d.rstrip())
    verb = "applied" if apply else "pending"
    print()
    print(f"{'node':<12} {verb:>8}  details")
    print(f"{'-' * 12} {'-' * 8}  {'-' * 50}")
    for node in sorted(per_node):
        changes = per_node[node]
        detail = "; ".join(f"[{c.area}] {c.description}" for c in changes[:4])
        if len(changes) > 4:
            detail += f"; ... (+{len(changes) - 4})"
        print(f"{node:<12} {len(changes):>8}  {detail or 'in sync'}")
    total = sum(len(v) for v in per_node.values())
    print(f"\nTOTAL {verb}: {total}")


def count_changes(results: dict[str, list[NodeResult]]) -> int:
    return sum(len(r.changes) for out in results.values() for r in out)


def has_errors(results: dict[str, list[NodeResult]]) -> bool:
    return any(r.error for out in results.values() for r in out)
