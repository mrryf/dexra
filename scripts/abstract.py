#!/usr/bin/env python3
"""Rebuild the abstract text of one record from its word index.

Usage:
    python3 scripts/abstract.py RECORD_FILE

RECORD_FILE is a candidate or source record. The text goes to standard
output. It is for use at run time only: the records store the abstract as
the word index, never as text.

Exit codes: 0 text printed; 1 the record has no abstract; 2 the file could
not be read.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import load_json, rebuild_abstract  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python3 scripts/abstract.py RECORD_FILE", file=sys.stderr)
        return 2
    path = Path(args[0])
    try:
        record = load_json(path)
    except (OSError, ValueError) as err:
        print(f"abstract: cannot read {path}: {err}", file=sys.stderr)
        return 2
    index = record.get("abstract_inverted_index") if isinstance(record, dict) else None
    if not isinstance(index, dict) or not index:
        print(f"abstract: {path} has no abstract.", file=sys.stderr)
        return 1
    print(rebuild_abstract(index))
    return 0


if __name__ == "__main__":
    sys.exit(main())
