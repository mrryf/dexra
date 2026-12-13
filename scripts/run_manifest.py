#!/usr/bin/env python3
"""Write the manifest of one run into runs/<run id>.json.

Usage, last step of a flow:
    python3 scripts/run_manifest.py --summary FILE
        [--error TEXT ...] [--base REF] [--root PATH]
    python3 scripts/run_manifest.py --run-id ID --started-at TIME
        [--ended-at TIME] [--facet F4] [--published-from DATE]
        [--published-to DATE] [--query TEXT] [--hits N] [--duplicates N]
        [--error TEXT ...] [--base REF] [--root PATH]

--summary takes the run id and the start time from the file the first script
of the flow saved (.work/<run id>/search.json in Flow 1, start.json in
Flow 2), and for Flow 1 also the limits, the query and the numbers of hits
and duplicates, so that nobody has to retype them. For Flow 2 it also takes
the text each candidate's findings were taken from, full text or abstract,
with the reason for an abstract.

ID has the form flow1-YYYY-MM-DDTHHMMZ or flow2-...; times are UTC,
YYYY-MM-DDTHH:MM:SSZ. --ended-at defaults to now.

Given on the command line: what only the run knows (limits, query, number of
hits and duplicates, errors). Worked out here: the scope version, the records
that carry this run id and their counts, the commit of the base branch the
run started from, and the models the subagent files name.

The query is recorded without the API key. A query that contains "api_key"
is refused and nothing is written.

Running it twice with the same arguments writes the same file again.

Output: the path of the manifest on standard output.
Exit codes: 0 written; 1 refused (wrong values, key in the query); 2 could
not run (no Git repository, base branch not found, unreadable files).
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import (  # noqa: E402
    SCOPE_FILE,
    check_schema,
    is_date,
    is_timestamp,
    load_json,
    load_schema,
    record_files,
)

RUN_ID = re.compile(r"(flow[12])-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z")
DEFAULT_BASE = "origin/main"


def subagent_models(root: Path) -> list[dict]:
    """Name, model and effort from the frontmatter of each subagent file."""
    models = []
    folder = root / ".claude" / "agents"
    if not folder.is_dir():
        return models
    for path in sorted(folder.glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0].strip() != "---":
            continue
        fields = {}
        for line in lines[1:]:
            if line.strip() == "---":
                break
            match = re.match(r"([A-Za-z][A-Za-z0-9_-]*):\s*(.*)$", line)
            if match:
                fields[match.group(1)] = match.group(2).strip().strip("\"'")
        models.append({
            "subagent": fields.get("name") or path.stem,
            "model": fields.get("model") or None,
            "effort": fields.get("effort") or None,
        })
    return models


def start_commit(root: Path, base: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(root), "merge-base", "HEAD", base],
                                capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise RuntimeError("git is not installed") from None
    if result.returncode != 0:
        raise RuntimeError(f"cannot find the commit the run started from (base {base!r}); fetch the base branch first")
    return result.stdout.strip()


def records_of_run(root: Path, run_id: str) -> dict:
    """The records that carry this run id, with their counts."""
    counts = {
        "candidates": 0, "without_doi": 0, "without_abstract": 0, "screened": 0,
        "passed_screening": 0, "sources": 0, "findings": 0,
    }
    ids = []
    for path in record_files(root, "candidate"):
        record = load_json(path)
        if record.get("discovery", {}).get("run_id") != run_id:
            continue
        ids.append(record["id"])
        counts["candidates"] += 1
        counts["without_doi"] += record.get("doi") is None
        counts["without_abstract"] += record.get("abstract_inverted_index") is None
        screening = record.get("screening")
        if screening is not None:
            counts["screened"] += 1
            counts["passed_screening"] += bool(screening.get("passed"))
    for record_type, block, counter in (("source", "integration", "sources"),
                                        ("finding", "extraction", "findings")):
        for path in record_files(root, record_type):
            record = load_json(path)
            if record.get(block, {}).get("run_id") == run_id:
                ids.append(record["id"])
                counts[counter] += 1
    return {"counts": counts, "ids": ids}


def build(args, root: Path) -> tuple[dict | None, list[str]]:
    """Return (manifest, reasons for refusal)."""
    refused = []
    match = RUN_ID.fullmatch(args.run_id)
    if not match:
        refused.append("--run-id must look like flow1-2026-12-11T0930Z")
    ended_at = args.ended_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for name, value in (("--started-at", args.started_at), ("--ended-at", ended_at)):
        if not is_timestamp(value):
            refused.append(f"{name} must be a UTC time, YYYY-MM-DDTHH:MM:SSZ")
    for name, value in (("--published-from", args.published_from), ("--published-to", args.published_to)):
        if value is not None and not is_date(value):
            refused.append(f"{name} must be a date, YYYY-MM-DD")
    searches = getattr(args, "searches", None)
    texts = getattr(args, "texts", None)
    queries = [args.query] + [search.get("query") for search in searches or []]
    if any(query is not None and "api_key" in query.lower() for query in queries):
        refused.append("the query contains an API key; record it without the key")
    if refused:
        return None, refused

    found = records_of_run(root, args.run_id)
    manifest = {
        "id": args.run_id,
        "record_type": "run",
        "schema_version": "1",
        "flow": match.group(1),
        "started_at": args.started_at,
        "ended_at": ended_at,
        "scope_version": load_json(root / SCOPE_FILE)["scope_version"],
        "limits": {
            "facet": args.facet,
            "published_from": args.published_from,
            "published_to": args.published_to,
        },
        "query": args.query,
        **({"searches": searches} if searches else {}),
        **({"texts": texts} if texts else {}),
        "counts": {"hits": args.hits, "duplicates": args.duplicates, **found["counts"]},
        "record_ids": found["ids"],
        "start_commit": start_commit(root, args.base),
        "models": subagent_models(root),
        "errors": args.error,
    }
    return manifest, check_schema(manifest, load_schema("run.schema.json"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the manifest of one run.")
    parser.add_argument("--summary", "--search-summary", dest="summary", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--started-at")
    parser.add_argument("--ended-at")
    parser.add_argument("--facet", choices=["F1", "F2", "F3", "F4", "F5"])
    parser.add_argument("--published-from")
    parser.add_argument("--published-to")
    parser.add_argument("--query")
    parser.add_argument("--hits", type=int, default=0)
    parser.add_argument("--duplicates", type=int, default=0)
    parser.add_argument("--error", action="append", default=[])
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.summary:
            summary = load_json(args.summary)
            args.run_id, args.started_at = summary["run_id"], summary["started_at"]
            args.facet, args.query = summary.get("facet"), summary.get("query")
            args.searches = summary.get("searches")
            args.texts = summary.get("texts")
            args.published_from, args.published_to = summary.get("published_from"), summary.get("published_to")
            args.hits, args.duplicates = summary.get("hits", 0), summary.get("duplicates", 0)
        if not args.run_id or not args.started_at:
            parser.error("give --summary, or --run-id and --started-at")
        manifest, refused = build(args, root)
    except (OSError, ValueError, KeyError, RuntimeError) as err:
        print(f"run_manifest: {err}", file=sys.stderr)
        return 2
    if refused:
        print("run_manifest: nothing written.", file=sys.stderr)
        for reason in refused:
            print(f"  {reason}", file=sys.stderr)
        return 1
    target = root / "runs" / f"{args.run_id}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(target.relative_to(root).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
