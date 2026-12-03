"""Plan Linux-side changes by comparing desired state with `ip -j` output.

Everything here is a pure function: observed state goes in as parsed JSON,
a list of Change objects comes out. That keeps the idempotency logic unit
testable without a running lab (see tests/unit/test_linux_plan.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Change:
    area: str
    description: str
    commands: list[str] = field(default_factory=list)


def sysctl_path(key: str) -> str:
    """'net.ipv6.conf.eth2/10.accept_ra' -> '/proc/sys/net/ipv6/conf/eth2.10/accept_ra'."""
    return "/proc/sys/" + "/".join(part.replace("/", ".") for part in key.split("."))


# --------------------------------------------------------------------------
# collection script (runs inside the node; busybox sh, no python needed)
# --------------------------------------------------------------------------


def collect_script(sysctl_keys: list[str]) -> str:
    parts = [
        'j() { out=$("$@" 2>/dev/null); [ -n "$out" ] && echo "$out" || echo \'[]\'; }',
        "printf '{\"link\":'; j ip -j -d link show",
        "printf ',\"addr\":'; j ip -j addr show",
        "printf ',\"route4\":'; j ip -j route show default",
        "printf ',\"route6\":'; j ip -j -6 route show default",
        "printf ',\"bridge_vlan\":'; j bridge -j vlan show",
        "printf ',\"sysctl\":{'",
    ]
    for i, key in enumerate(sysctl_keys):
        sep = "," if i else ""
        path = sysctl_path(key)
        parts.append(f'printf \'{sep}"{key}":"%s"\' "$(cat {path} 2>/dev/null)"')
    parts.append("printf '}}\\n'")
    return "\n".join(parts)


# --------------------------------------------------------------------------
# planners
# --------------------------------------------------------------------------


def plan_sysctls(desired: dict[str, str], observed: dict[str, str]) -> list[Change]:
    changes = []
    for key, want in desired.items():
        have = observed.get(key, "")
        if have != want:
            changes.append(Change("sysctl", f"{key}: {have or '<missing>'} -> {want}", [f"echo {want} > {sysctl_path(key)}"]))
    return changes


def _links_by_name(link_json: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out = {}
    for link in link_json:
        name = link.get("ifname", "")
        out[name.split("@")[0]] = link
    return out


def _is_up(link: dict[str, Any]) -> bool:
    return "UP" in link.get("flags", [])


def plan_links(desired: list[dict[str, Any]], link_json: list[dict[str, Any]], bridge_vlan_json: list[dict[str, Any]]) -> list[Change]:
    links = _links_by_name(link_json)
    changes: list[Change] = []
    for want in desired:
        name = want["name"]
        have = links.get(name)
        kind = (have or {}).get("linkinfo", {}).get("info_kind")
        data = (have or {}).get("linkinfo", {}).get("info_data", {})

        if want["type"] == "vlan":
            create = f"ip link add link {want['parent']} name {name} type vlan id {want['id']}"
            if have is None:
                changes.append(
                    Change("link", f"create VLAN subinterface {name} (802.1Q id {want['id']})", [create, f"ip link set {name} up"])
                )
                continue
            if kind != "vlan" or data.get("id") != want["id"] or have.get("link") != want["parent"]:
                changes.append(
                    Change("link", f"recreate {name}: wrong VLAN config", [f"ip link del {name}", create, f"ip link set {name} up"])
                )
                continue

        elif want["type"] == "wireguard":
            if have is None:
                changes.append(
                    Change(
                        "link",
                        f"create WireGuard interface {name}",
                        [f"ip link add {name} type wireguard", f"ip link set {name} mtu {want['mtu']}", f"ip link set {name} up"],
                    )
                )
                continue
            if have.get("mtu") != want["mtu"]:
                changes.append(Change("link", f"{name} MTU {have.get('mtu')} -> {want['mtu']}", [f"ip link set {name} mtu {want['mtu']}"]))

        elif want["type"] == "bridge":
            fd = int(want["forward_delay"]) * 100  # iproute2 reports centiseconds
            stp = 1 if want["stp"] else 0
            attrs = f"vlan_filtering 1 vlan_default_pvid 0 stp_state {stp} forward_delay {fd}"
            if have is None:
                changes.append(
                    Change(
                        "link",
                        f"create VLAN-aware bridge {name} (STP {'on' if stp else 'off'})",
                        [f"ip link add {name} type bridge {attrs}", f"ip link set {name} up"],
                    )
                )
                continue
            if (data.get("vlan_filtering"), data.get("vlan_default_pvid"), data.get("stp_state"), data.get("forward_delay")) != (
                1,
                0,
                stp,
                fd,
            ):
                changes.append(Change("link", f"update bridge {name} settings", [f"ip link set {name} type bridge {attrs}"]))

        elif want["type"] == "bridge_port":
            if have is None:
                changes.append(Change("link", f"bridge port {name} does not exist (topology not deployed?)", []))
                continue
            if have.get("master") != want["master"]:
                changes.append(Change("link", f"attach {name} to {want['master']}", [f"ip link set {name} master {want['master']}"]))
            guard = have.get("linkinfo", {}).get("info_slave_data", {}).get("guard")
            if want["bpdu_guard"] and guard is not True:
                changes.append(Change("stp", f"enable BPDU guard on access port {name}", [f"bridge link set dev {name} guard on"]))
            changes.extend(_plan_port_vlans(want, bridge_vlan_json))

        if have is not None and not _is_up(have):
            changes.append(Change("link", f"bring {name} up", [f"ip link set {name} up"]))
    return changes


def _plan_port_vlans(want: dict[str, Any], bridge_vlan_json: list[dict[str, Any]]) -> list[Change]:
    name = want["name"]
    observed: dict[int, set[str]] = {}
    for entry in bridge_vlan_json:
        if entry.get("ifname") == name:
            for v in entry.get("vlans", []):
                observed[int(v["vlan"])] = set(v.get("flags", []))
    if want["mode"] == "access":
        desired = {want["vlans"][0]: {"PVID", "Egress Untagged"}}
    else:
        desired = {vid: set() for vid in want["vlans"]}  # tagged only: no native VLAN on the trunk
    changes = []
    for vid in sorted(set(observed) - set(desired)):
        changes.append(Change("vlan", f"remove VLAN {vid} from {name}", [f"bridge vlan del dev {name} vid {vid}"]))
    for vid, flags in sorted(desired.items()):
        if observed.get(vid) != flags:
            extra = " pvid untagged" if flags else ""
            cmds = []
            if vid in observed:
                cmds.append(f"bridge vlan del dev {name} vid {vid}")
            cmds.append(f"bridge vlan add dev {name} vid {vid}{extra}")
            label = "untagged access" if flags else "tagged"
            changes.append(Change("vlan", f"{name}: VLAN {vid} {label}", cmds))
    return changes


def plan_mgmt_default(route4: list[dict[str, Any]], route6: list[dict[str, Any]]) -> list[Change]:
    """Docker installs a default route via eth0 (management). Data-plane
    routing must never fall back to the management network."""
    changes = []
    if any(r.get("dev") == "eth0" for r in route4):
        changes.append(Change("route", "remove IPv4 default route via management eth0", ["ip route del default dev eth0"]))
    if any(r.get("dev") == "eth0" for r in route6):
        changes.append(Change("route", "remove IPv6 default route via management eth0", ["ip -6 route del default dev eth0"]))
    return changes


def plan_addresses(desired: list[dict[str, str]], addr_json: list[dict[str, Any]]) -> list[Change]:
    have: set[tuple[str, str]] = set()
    for link in addr_json:
        for a in link.get("addr_info", []):
            have.add((link["ifname"].split("@")[0], f"{a['local']}/{a['prefixlen']}"))
    changes = []
    for want in desired:
        if (want["dev"], want["address"]) not in have:
            nodad = " nodad" if ":" in want["address"] else ""
            changes.append(
                Change("address", f"add {want['address']} to {want['dev']}", [f"ip addr add {want['address']} dev {want['dev']}{nodad}"])
            )
    return changes


def plan_routes(desired: list[dict[str, Any]], route4: list[dict[str, Any]], route6: list[dict[str, Any]]) -> list[Change]:
    changes = []
    for want in desired:
        table = route4 if want["family"] == 4 else route6
        ok = any(r.get("gateway") == want["via"] and r.get("dev") == want["dev"] for r in table)
        if not ok:
            flag = "" if want["family"] == 4 else " -6"
            changes.append(
                Change(
                    "route",
                    f"IPv{want['family']} default via {want['via']} dev {want['dev']}",
                    [f"ip{flag} route replace default via {want['via']} dev {want['dev']}"],
                )
            )
    return changes


def running_matches(cmd: str) -> str:
    """The part of a service command line that identifies it in `ps`."""
    return cmd.split("'", maxsplit=1)[0].strip()


def pids_for(cmd: str, ps_lines: list[str]) -> list[str]:
    needle = running_matches(cmd)
    pids = []
    for line in ps_lines:
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].startswith(needle):
            pids.append(parts[0])
    return pids
