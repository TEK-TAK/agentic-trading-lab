"""Validate M0 traceability without needing Docker, packages or external access."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "docs/requirements.md"
REQUIREMENT = re.compile(r"[A-Z]+-\d{3}")
FINDINGS = {f"{prefix}{number}" for prefix, count in
            (("F", 9), ("R", 10), ("A", 12), ("G", 20), ("N", 15))
            for number in range(1, count + 1)}


def check(register: str, tasks: str | None = None) -> list[str]:
    errors = []
    requirements = set()
    milestones = set()
    findings = {}
    for n, line in enumerate(register.splitlines(), 1):
        if not line.startswith("| "):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        key = cells[0]
        if REQUIREMENT.fullmatch(key):
            if key in requirements or len(cells) != 5 or not all(cells):
                errors.append(f"Register line {n}: duplicate or incomplete requirement {key}")
                continue
            _, milestone, state, anchor, _ = cells
            requirements.add(key)
            milestones.add(milestone)
            if state not in {"proposed", "partial", "offline", "blocked", "future"}:
                errors.append(f"{key}: unrecognized evidence state {state}")
            target = re.fullmatch(r"\[[^]]+\]\(([^)]+)\)", anchor)
            path = (REGISTER.parent / target[1]).resolve() if target else None
            if path is None or not path.is_relative_to(ROOT) or not path.is_file():
                errors.append(f"{key}: missing local implementation or specification anchor")
        elif re.fullmatch(r"[FRAGN]\d+", key):
            if key in findings or len(cells) != 3 or not all(cells):
                errors.append(f"Register line {n}: duplicate or incomplete finding {key}")
                continue
            findings[key] = cells[1]
    if milestones != {f"M{i}" for i in range(9)}:
        errors.append("Expected M0 through M8 exactly")
    for missing in sorted(FINDINGS - findings.keys()):
        errors.append(f"Missing finding {missing}")
    for key, requirement in findings.items():
        if requirement not in requirements:
            errors.append(f"{key}: unknown requirement {requirement}")
    if tasks is not None:
        checks = 0
        for n, line in enumerate(tasks.splitlines(), 1):
            if re.match(r"^\s*-\s+\[[^]]*\]", line):
                checks += 1
                ids = re.findall(r"\[([A-Z]+-\d{3})\]", line)
                if not ids or not set(ids) <= requirements:
                    errors.append(f"Task line {n}: missing or unknown [requirement ID]")
        if not checks:
            errors.append("No task checkboxes found")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--change", help="Check a new OpenSpec task list against the register")
    args = parser.parse_args()
    tasks = None
    if args.change:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.change):
            parser.error("Expected a kebab-case change name")
        path = ROOT / "openspec/changes" / args.change / "tasks.md"
        if not path.is_file():
            parser.error(f"Missing task list: {path}")
        tasks = path.read_text(encoding="utf-8")
    errors = check(REGISTER.read_text(encoding="utf-8"), tasks)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("M0-M8 traceability checks passed. Runtime acceptance is separate.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
