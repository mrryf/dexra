#!/usr/bin/env python3
"""Check that nothing enters the corpus without an approval on the base branch.

Usage:
    python3 scripts/approved_check.py [--root PATH] [--base REF]
    python3 scripts/approved_check.py --candidate ID [--root PATH] [--base REF]

The human decision is read from the base branch (default: origin/main), not
from the files being checked. A decision reaches the base branch only through
a merged pull request, so a run cannot approve its own work.

Without --candidate, every source in corpus/sources/ is checked:
  - its candidate carries, on the base branch, the status Approved with a
    person and a date;
  - the decision in the candidate file is the same as on the base branch
    (a change that integrates a candidate and edits its decision is refused);
  - approved_by and approved_on of the source equal that decision.

With --candidate, only that candidate is checked, before anything is written.

The check changes nothing.

Output: one line per violation on standard output.
Exit codes: 0 everything is approved; 1 at least one violation; 2 the check
could not run (no Git repository, base branch not found).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import is_date, load_json, record_files  # noqa: E402

DEFAULT_BASE = "origin/main"
CANDIDATE_ID = re.compile(r"C-W[0-9]+")


class CannotRun(Exception):
    """The check itself cannot be carried out."""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(root), *args],
                              capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise CannotRun("git is not installed") from None


def require_base(root: Path, base: str) -> None:
    if _git(root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        raise CannotRun(f"{root} is not a Git repository")
    if _git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        raise CannotRun(f"base branch {base!r} not found; fetch it first")


def decision_on_base(root: Path, base: str, candidate_id: str) -> dict | None:
    """The decision of a candidate as it stands on the base branch, or None."""
    shown = _git(root, "show", f"{base}:./candidates/{candidate_id}.json")
    if shown.returncode != 0:
        return None
    try:
        record = json.loads(shown.stdout)
    except json.JSONDecodeError:
        return None
    decision = record.get("decision") if isinstance(record, dict) else None
    return decision if isinstance(decision, dict) else None


def approval_problem(root: Path, base: str, candidate_id: str) -> str | None:
    """Return why the candidate is not approved on the base branch, or None."""
    if not CANDIDATE_ID.fullmatch(candidate_id or ""):
        return f"{candidate_id!r} is not a candidate id"
    decision = decision_on_base(root, base, candidate_id)
    if decision is None:
        return f"{candidate_id} has no decision on {base}"
    if decision.get("status") != "Approved":
        status = decision.get("status") or "empty"
        return f"{candidate_id} is not Approved on {base} (status there: {status})"
    if not str(decision.get("decided_by", "")).strip():
        return f"the approval of {candidate_id} on {base} names no person"
    if not is_date(str(decision.get("decided_on", ""))):
        return f"the approval of {candidate_id} on {base} has no real date"

    path = root / "candidates" / f"{candidate_id}.json"
    try:
        current = load_json(path).get("decision")
    except (OSError, ValueError, AttributeError):
        return f"candidates/{candidate_id}.json is missing or unreadable"
    if current != decision:
        return (f"the decision of {candidate_id} differs from {base}; "
                "a decision is changed in its own pull request, not together with an integration")
    return None


def check_sources(root: Path, base: str) -> list[str]:
    violations = []
    for path in record_files(root, "source"):
        shown = path.relative_to(root).as_posix()
        try:
            source = load_json(path)
        except ValueError:
            continue  # reported by validate.py
        if not isinstance(source, dict):
            continue
        candidate_id = source.get("candidate_id")
        problem = approval_problem(root, base, candidate_id)
        if problem:
            violations.append(f"{shown}: {problem}")
            continue
        decision = decision_on_base(root, base, candidate_id)
        if source.get("approved_by") != decision["decided_by"] or source.get("approved_on") != decision["decided_on"]:
            violations.append(f"{shown}: approved_by and approved_on must equal the decision of {candidate_id} on {base}")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check approvals against the base branch.")
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    parser.add_argument("--base", default=DEFAULT_BASE,
                        help=f"branch that holds the merged decisions (default: {DEFAULT_BASE})")
    parser.add_argument("--candidate", help="check only this candidate id")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        require_base(root, args.base)
        if args.candidate:
            problem = approval_problem(root, args.base, args.candidate)
            violations = [problem] if problem else []
        else:
            violations = check_sources(root, args.base)
    except CannotRun as err:
        print(f"approved_check: {err}", file=sys.stderr)
        return 2
    for line in violations:
        print(line)
    if violations:
        print(f"approved_check: refused, {len(violations)} violation(s).", file=sys.stderr)
        return 1
    print(f"approved_check: approved on {args.base}.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
