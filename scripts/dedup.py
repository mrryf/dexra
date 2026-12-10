#!/usr/bin/env python3
"""Technical deduplication over the normalised DOI.

Two records are technical duplicates when they carry the same normalised DOI.
A hit without DOI is kept and never merged with another hit. Related studies
are not duplicates; nothing here compares titles or content.

Usage:
    python3 scripts/dedup.py check [--root PATH]

"check" looks at the records in the repository and reports every DOI that
more than one candidate or more than one source carries, and every stored DOI
that is not in normalised form. It changes nothing.

Output: one line per violation on standard output.
Exit codes: 0 no duplicates; 1 at least one violation; 2 the check could not
run.

The function deduplicate() is what a discovery run uses on its fresh hits.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import load_json, normalise_doi, record_files  # noqa: E402


def deduplicate(hits: list[dict], known_dois: set[str], known_openalex_ids: set[str]):
    """Split fresh hits into those to keep and those that are duplicates.

    Each hit is a dict with "openalex_id" and "doi" (normalised, or None).
    A hit is a duplicate if its work is already a record, or if its DOI is
    already known from a record or from an earlier hit of the same run.
    Returns (kept, duplicates), both in the order of the input.
    """
    seen_dois = set(known_dois)
    seen_ids = set(known_openalex_ids)
    kept, duplicates = [], []
    for hit in hits:
        doi = hit.get("doi")
        if hit["openalex_id"] in seen_ids or (doi is not None and doi in seen_dois):
            duplicates.append(hit)
            continue
        seen_ids.add(hit["openalex_id"])
        if doi is not None:
            seen_dois.add(doi)
        kept.append(hit)
    return kept, duplicates


def known(root: Path) -> tuple[set[str], set[str]]:
    """The DOIs and OpenAlex ids of all candidate records in the repository."""
    dois, ids = set(), set()
    for path in record_files(root, "candidate"):
        try:
            record = load_json(path)
        except ValueError:
            continue
        if isinstance(record, dict):
            if isinstance(record.get("doi"), str):
                dois.add(record["doi"])
            if isinstance(record.get("openalex_id"), str):
                ids.add(record["openalex_id"])
    return dois, ids


def check(root: Path) -> list[str]:
    violations = []
    for record_type in ("candidate", "source"):
        by_doi: dict[str, list[str]] = {}
        for path in record_files(root, record_type):
            shown = path.relative_to(root).as_posix()
            try:
                record = load_json(path)
            except ValueError:
                continue  # reported by validate.py
            doi = record.get("doi") if isinstance(record, dict) else None
            if not isinstance(doi, str):
                continue
            if normalise_doi(doi) != doi:
                violations.append(f"{shown}: doi {doi!r} is not in normalised form")
            by_doi.setdefault(normalise_doi(doi) or doi, []).append(shown)
        for doi, files in sorted(by_doi.items()):
            if len(files) > 1:
                violations.append(f"duplicate DOI {doi} in {record_type} records: {', '.join(files)}")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Technical deduplication over the normalised DOI.")
    parser.add_argument("command", choices=["check"])
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"dedup: not a folder: {root}", file=sys.stderr)
        return 2
    violations = check(root)
    for line in violations:
        print(line)
    if violations:
        print(f"dedup: {len(violations)} violation(s).", file=sys.stderr)
        return 1
    print("dedup: no technical duplicates.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
