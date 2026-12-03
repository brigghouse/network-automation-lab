"""Command line: python -m netlab <command>.

validate                 schema + semantic checks of the source of truth
render [--check]         write generated/ (or fail if it is out of date)
deploy [--check]         push to the running lab (or show what would change)
backup                   save running state to backups/
batfish-snapshot DIR     build a Batfish snapshot from generated/
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from . import backup, batfish, deploy, model, render


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        data = model.load(args.sot)
    except model.ModelError as exc:
        for e in exc.errors:
            print(f"ERROR {e}")
        return 1
    shown = Path(args.sot).resolve()
    shown = shown.relative_to(model.REPO_ROOT) if shown.is_relative_to(model.REPO_ROOT) else shown
    print(f"OK: {shown} ({len(data['nodes'])} nodes, {len(data['links'])} links) passed schema and semantic checks")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    data = model.load(args.sot)
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            render.write_all(data, Path(tmp))
            stale = _compare_dirs(Path(tmp), render.GENERATED)
        if stale:
            print("generated/ is out of date. Run `python -m netlab render` and commit the result:")
            for s in stale:
                print(f"  {s}")
            return 1
        print("generated/ is up to date")
        return 0
    written = render.write_all(data)
    print(f"rendered {len(written)} files into generated/")
    return 0


def _compare_dirs(fresh: Path, committed: Path) -> list[str]:
    def files(root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    a, b = files(fresh), files(committed)
    stale = [f"changed: {k}" for k in sorted(a.keys() & b.keys()) if a[k] != b[k]]
    stale += [f"missing: {k}" for k in sorted(a.keys() - b.keys())]
    stale += [f"extra:   {k}" for k in sorted(b.keys() - a.keys())]
    return stale


def cmd_deploy(args: argparse.Namespace) -> int:
    results = deploy.run(render.GENERATED, apply=not args.check, nodes=args.nodes or None)
    if deploy.has_errors(results):
        return 1
    if args.check and deploy.count_changes(results):
        return 2
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    results = backup.run(render.GENERATED, Path(args.dest), nodes=args.nodes or None)
    for node, files in sorted(results.items()):
        print(f"{node:<12} {', '.join(files)}")
    return 0


def cmd_batfish_snapshot(args: argparse.Namespace) -> int:
    data = model.load(args.sot)
    path = batfish.build_snapshot(data, render.GENERATED, Path(args.dest))
    print(f"Batfish snapshot written to {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="netlab", description="Source-of-truth network automation for the lab")
    ap.add_argument("--sot", default=str(model.DEFAULT_SOT), help="path to the source of truth YAML")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="validate the source of truth").set_defaults(func=cmd_validate)
    p = sub.add_parser("render", help="render generated/")
    p.add_argument("--check", action="store_true", help="fail if generated/ is stale")
    p.set_defaults(func=cmd_render)
    p = sub.add_parser("deploy", help="push generated state to the lab")
    p.add_argument("--check", action="store_true", help="dry run: show diffs, exit 2 if changes are pending")
    p.add_argument("--nodes", nargs="*", help="limit to these nodes")
    p.set_defaults(func=cmd_deploy)
    p = sub.add_parser("backup", help="back up running state")
    p.add_argument("--dest", default="backups")
    p.add_argument("--nodes", nargs="*")
    p.set_defaults(func=cmd_backup)
    p = sub.add_parser("batfish-snapshot", help="build a Batfish snapshot")
    p.add_argument("dest")
    p.set_defaults(func=cmd_batfish_snapshot)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
