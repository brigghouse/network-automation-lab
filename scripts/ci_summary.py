#!/usr/bin/env python3
"""Write a Markdown summary of JUnit results (and failover timings) for the
GitHub Actions job summary.

usage: ci_summary.py "Title" build/junit-*.xml [--measurements build/measurements.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def suite_rows(path: Path) -> tuple[list[str], list[str]]:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    rows, failures = [], []
    for s in suites:
        tests, fails = int(s.get("tests", 0)), int(s.get("failures", 0)) + int(s.get("errors", 0))
        skipped = int(s.get("skipped", 0))
        rows.append(f"| `{path.name}` | {tests - fails - skipped} | {fails} | {skipped} | {float(s.get('time', 0)):.1f} s |")
        for case in s.iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                failures.append(f"- `{case.get('classname')}::{case.get('name')}`")
    return rows, failures


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("title")
    ap.add_argument("junit", nargs="*")
    ap.add_argument("--measurements")
    args = ap.parse_args()
    out = [f"### {args.title}", "", "| Suite | Passed | Failed | Skipped | Time |", "|---|---:|---:|---:|---:|"]
    failures: list[str] = []
    for j in args.junit:
        p = Path(j)
        if p.exists():
            rows, f = suite_rows(p)
            out += rows
            failures += f
        else:
            out.append(f"| `{p.name}` | - | - | - | not produced |")
    if failures:
        out += ["", "**Failed tests**", "", *failures]
    if args.measurements and Path(args.measurements).exists():
        data = json.loads(Path(args.measurements).read_text())
        out += ["", "**Measured in this run**", "", "| Event | Metric | Value |", "|---|---|---:|"]
        for event, values in sorted(data.items()):
            for key, value in sorted(values.items()):
                if key != "description":
                    out.append(f"| {event} | {key} | {value} |")
        out += [""] + [f"- **{k}**: {v['description']}" for k, v in sorted(data.items())]
    text = "\n".join(out) + "\n"
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
