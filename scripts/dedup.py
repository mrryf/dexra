#!/usr/bin/env python3
"""Technical deduplication over the normalised DOI and over title and authors.

Two records are technical duplicates when they carry the same normalised DOI,
or when their normalised title and their set of author names are the same
(work_key in dexra_records.py): one publication stored under two DOIs, for
example a preprint and the article. The match is exact. Related studies are
not duplicates; nothing here compares content or similar titles.

Usage:
    python3 scripts/dedup.py check [--root PATH]

"check" looks at the records in the repository and reports every DOI that
more than one candidate or more than one source carries, every stored DOI
that is not in normalised form, and every pair of sources with the same title
and authors. Candidate records are not checked for title and authors: the
rule is applied to fresh hits and is not enforced on records that existed
before it. It changes nothing.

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

from dexra_records import load_json, normalise_doi, record_files, work_key  # noqa: E402


def deduplicate(hits: list[dict], known_dois: set[str], known_openalex_ids: set[str],
                known_works: set[str] = frozenset()):
    """Split fresh hits into those to keep and those that are duplicates.

    Each hit is a dict with "openalex_id" and "doi" (normalised, or None),
    and with "title" and "authors" where it has them. A hit is a duplicate if
    its work is already a record, or if its DOI or its title and authors are
    already known from a record or from an earlier hit of the same run.
    Returns (kept, duplicates), both in the order of the input.
    """
    seen_dois = set(known_dois)
    seen_ids = set(known_openalex_ids)
    seen_works = set(known_works)
    kept, duplicates = [], []
    for hit in hits:
        doi = hit.get("doi")
        work = work_key(hit.get("title"), hit.get("authors"))
        if (hit["openalex_id"] in seen_ids or (doi is not None and doi in seen_dois)
                or (work is not None and work in seen_works)):
            duplicates.append(hit)
            continue
        seen_ids.add(hit["openalex_id"])
        if doi is not None:
            seen_dois.add(doi)
        if work is not None:
            seen_works.add(work)
        kept.append(hit)
    return kept, duplicates


def known(root: Path) -> tuple[set[str], set[str], set[str]]:
    """The DOIs, OpenAlex ids and work keys of all candidate records in the repository."""
    dois, ids, works = set(), set(), set()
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
            work = work_key(record.get("title"), record.get("authors"))
            if work is not None:
                works.add(work)
    return dois, ids, works


def check(root: Path) -> list[str]:
    violations = []
    for record_type in ("candidate", "source"):
        by_doi: dict[str, list[str]] = {}
        by_work: dict[str, list[str]] = {}
        for path in record_files(root, record_type):
            shown = path.relative_to(root).as_posix()
            try:
                record = load_json(path)
            except ValueError:
                continue  # reported by validate.py
            if not isinstance(record, dict):
                continue
            work = work_key(record.get("title"), record.get("authors"))
            if record_type == "source" and work is not None:
                by_work.setdefault(work, []).append(shown)
            doi = record.get("doi")
            if not isinstance(doi, str):
                continue
            if normalise_doi(doi) != doi:
                violations.append(f"{shown}: doi {doi!r} is not in normalised form")
            by_doi.setdefault(normalise_doi(doi) or doi, []).append(shown)
        for doi, files in sorted(by_doi.items()):
            if len(files) > 1:
                violations.append(f"duplicate DOI {doi} in {record_type} records: {', '.join(files)}")
        for files in sorted(by_work.values()):
            if len(files) > 1:
                violations.append(f"same title and authors in {record_type} records: {', '.join(files)}")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Technical deduplication over the normalised DOI and over title and authors.")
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
