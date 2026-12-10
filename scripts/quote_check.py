#!/usr/bin/env python3
"""Check that the quote of every finding occurs word for word in the abstract
of its source.

Usage:
    python3 scripts/quote_check.py [--root PATH]

For each finding the abstract of its source is rebuilt from the stored word
index and the quote is searched in it. Upper and lower case, punctuation and
the order of the words must match exactly; only the spacing between words is
ignored. A quote shorter than MIN_WORDS words is refused, because it proves
nothing. The check changes nothing.

Output: one line per violation on standard output.
Exit codes: 0 every quote was found; 1 at least one violation; 2 the check
could not run.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import load_json, plain, rebuild_abstract, record_files  # noqa: E402

MIN_WORDS = 5


def quote_problem(quote: str, abstract_text: str) -> str | None:
    """Return why the quote does not hold, or None if it holds."""
    wanted = plain(quote)
    if len(wanted.split()) < MIN_WORDS:
        return f"quote is shorter than {MIN_WORDS} words"
    if wanted not in plain(abstract_text):
        return "quote does not occur word for word in the abstract of the source"
    return None


def check(root: Path) -> list[str]:
    abstracts: dict[str, str] = {}
    for path in record_files(root, "source"):
        try:
            source = load_json(path)
        except ValueError:
            continue  # reported by validate.py
        if isinstance(source, dict) and isinstance(source.get("id"), str):
            abstracts[source["id"]] = rebuild_abstract(source.get("abstract_inverted_index"))

    violations = []
    for path in record_files(root, "finding"):
        shown = path.relative_to(root).as_posix()
        try:
            finding = load_json(path)
        except ValueError:
            continue  # reported by validate.py
        if not isinstance(finding, dict):
            continue
        source_id = finding.get("source_id")
        quote = finding.get("quote")
        if source_id not in abstracts:
            violations.append(f"{shown}: its source {source_id} was not found, so the quote cannot be checked")
            continue
        if not isinstance(quote, str):
            violations.append(f"{shown}: has no quote")
            continue
        problem = quote_problem(quote, abstracts[source_id])
        if problem:
            violations.append(f"{shown}: {problem}")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the quotes of all findings against the abstracts.")
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"quote_check: not a folder: {root}", file=sys.stderr)
        return 2
    violations = check(root)
    for line in violations:
        print(line)
    if violations:
        print(f"quote_check: {len(violations)} violation(s).", file=sys.stderr)
        return 1
    print("quote_check: every quote occurs in its abstract.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
