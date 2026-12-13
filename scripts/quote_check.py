#!/usr/bin/env python3
"""Check that the quote of every finding from an abstract occurs word for
word in the abstract of its source.

Usage:
    python3 scripts/quote_check.py [--root PATH]

For each finding from an abstract, the abstract of its source is rebuilt from
the stored word index and the quote is searched in it. Upper and lower case,
punctuation and the order of the words must match exactly; only the spacing
between words is ignored. A quote shorter than MIN_WORDS words is refused,
because it proves nothing. The check changes nothing.

A finding from a full text (basis "full_text") cannot be checked here: the
full text is never stored. Its quote was checked against the text in the run
that wrote it. Here it only has to be long enough and to name its section.
A finding without the field basis comes from the abstract.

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
FULL_TEXT = "full_text"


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
        section = finding.get("section")
        if finding.get("basis") == FULL_TEXT:
            if len(plain(quote).split()) < MIN_WORDS:
                violations.append(f"{shown}: quote is shorter than {MIN_WORDS} words")
            if not isinstance(section, str) or not section.strip():
                violations.append(f"{shown}: a finding from the full text names the section of its quote")
            continue
        if section is not None:
            violations.append(f"{shown}: a finding from the abstract has no section")
        problem = quote_problem(quote, abstracts[source_id])
        if problem:
            violations.append(f"{shown}: {problem}")
    return violations


def from_full_text(root: Path) -> int:
    """How many findings carry a quote this check cannot compare."""
    count = 0
    for path in record_files(root, "finding"):
        try:
            finding = load_json(path)
        except ValueError:
            continue
        count += isinstance(finding, dict) and finding.get("basis") == FULL_TEXT
    return count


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
    print("quote_check: every quote from an abstract occurs in its abstract. "
          f"{from_full_text(root)} quote(s) from a full text were checked in their run only.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
