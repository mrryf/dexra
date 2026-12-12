#!/usr/bin/env python3
"""Write and update candidate records.

This script creates candidate records and writes screening and recommendation
into them. It never writes a decision: a new record gets four empty decision
fields, and an update leaves the decision exactly as it is. The decision
belongs to the human reviewer; decisions.py copies it from the checklist of
the pull request.

Usage:
    python3 scripts/candidates.py work-files --run-id ID [--root PATH]
    python3 scripts/candidates.py apply --run-id ID [--root PATH]
    python3 scripts/candidates.py queue --run-id ID [--root PATH]
    python3 scripts/candidates.py numbers --run-id ID [--root PATH]
    python3 scripts/candidates.py clean --run-id ID [--root PATH]

work-files  For every candidate of the run that has an abstract, writes
            .work/<run id>/<candidate id>.txt with title and abstract text.
            The folder .work/ is ignored by Git: the text exists for the run
            only and is never stored in a record.
apply       Reads the results the subagents returned, saved as
            .work/<run id>/<candidate id>.screening.json and
            .work/<run id>/<candidate id>.recommendation.json, checks them
            and writes them into the candidate records. Whether a hit passes
            screening is worked out here, not taken from the file.
queue       Prints the candidates of the run that passed screening as a
            Markdown table, for the recommendation step. The pull request
            gets the checklist that decisions.py prints.
numbers     Prints the numbers of the run as a Markdown list, for the pull
            request and the report: facet and time window, the counts of the
            run manifest, and the recommendations of the candidates that
            passed screening, by value. Needs the run manifest.
clean       Deletes .work/<run id>/.

Output: results on standard output, messages on standard error.
Exit codes: 0 done; 1 at least one result file was refused (the others are
applied); 2 could not run.

New records are created by create_candidates(), which the discovery script
calls.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import (check_schema, facets_problem, load_json, load_schema,  # noqa: E402
                           rebuild_abstract, record_files)

RUN_ID = re.compile(r"flow[12]-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z")
EMPTY_DECISION = {"status": "", "decided_by": "", "decided_on": "", "note": ""}
NO_ABSTRACT = {"value": "Insufficient information", "reason": "The work has no abstract."}
COUNTS = [("Hits", "hits"), ("Duplicates", "duplicates"), ("Candidates", "candidates"),
          ("Without DOI", "without_doi"), ("Without abstract", "without_abstract"),
          ("Screened", "screened"), ("Passed screening", "passed_screening")]
RECOMMENDATIONS = ["Recommend inclusion", "Consider inclusion", "Recommend rejection"]


def save(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def create_candidates(root: Path, hits: list[dict], discovery: dict) -> list[str]:
    """Write one candidate record per hit and return the new ids.

    Each hit holds the metadata fields of the candidate schema. The decision
    is always written empty. A hit without abstract gets the recommendation
    "Insufficient information" and is not screened.
    """
    schema = load_schema("candidate.schema.json")
    written = []
    for hit in hits:
        record = {
            "id": "C-" + hit["openalex_id"],
            "record_type": "candidate",
            "schema_version": "1",
            **hit,
            "no_doi": hit["doi"] is None,
            "research_tier": 1,
            "discovery": dict(discovery),
            "screening": None,
            "recommendation": dict(NO_ABSTRACT) if hit["abstract_inverted_index"] is None else None,
            "decision": dict(EMPTY_DECISION),
        }
        problems = check_schema(record, schema)
        if problems:
            raise ValueError(f"hit {hit.get('openalex_id')} does not fit the candidate schema: {problems}")
        save(root / "candidates" / f"{record['id']}.json", record)
        written.append(record["id"])
    return written


def candidates_of_run(root: Path, run_id: str) -> list[tuple[Path, dict]]:
    found = []
    for path in record_files(root, "candidate"):
        record = load_json(path)
        if record.get("discovery", {}).get("run_id") == run_id:
            found.append((path, record))
    return found


def work_files(root: Path, run_id: str) -> list[str]:
    folder = root / ".work" / run_id
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for _, record in candidates_of_run(root, run_id):
        if record["abstract_inverted_index"] is None:
            continue
        text = f"Title: {record['title']}\n\nAbstract:\n{rebuild_abstract(record['abstract_inverted_index'])}\n"
        target = folder / f"{record['id']}.txt"
        target.write_text(text, encoding="utf-8")
        lines.append(f"{record['id']}\t{target.relative_to(root).as_posix()}")
    return lines


def apply_results(root: Path, run_id: str) -> tuple[list[str], list[str]]:
    """Returns (applied, refused) as lines for the output."""
    folder = root / ".work" / run_id
    schema = load_schema("candidate.schema.json")["properties"]
    applied, refused = [], []
    for path, record in candidates_of_run(root, run_id):
        changed = False
        # Screening first: a recommendation needs the screening result.
        for kind in ("screening", "recommendation"):
            source = folder / f"{record['id']}.{kind}.json"
            if not source.is_file():
                continue
            try:
                given = load_json(source)
            except ValueError as err:
                refused.append(f"{source.name}: {err}")
                continue
            if not isinstance(given, dict):
                problems = ["must be a JSON object"]
            elif kind == "screening" and record["abstract_inverted_index"] is None:
                problems = ["a hit without abstract is not screened"]
            elif kind == "recommendation" and not (record["screening"] or {}).get("passed"):
                problems = ["only a hit that passed screening gets a recommendation"]
            elif kind == "screening":
                result = {"criteria": given.get("criteria"), "facets": given.get("facets"),
                          "exclusion_signals": given.get("exclusion_signals"), "passed": False}
                problems = check_schema(result, schema[kind], kind)
                if not problems and facets_problem(result):
                    problems = [facets_problem(result)]
                if not problems:
                    result["facets"] = sorted(set(result["facets"]))
                    result["passed"] = ("not_met" not in result["criteria"].values()
                                        and not result["exclusion_signals"])
            else:
                result = {"value": given.get("value"), "reason": given.get("reason")}
                problems = check_schema(result, schema[kind], kind)
            if problems:
                refused.append(f"{source.name}: {'; '.join(problems)}")
                continue
            record[kind] = result  # the decision is never touched
            changed = True
            applied.append(f"{record['id']}\t{kind}")
        if changed:
            save(path, record)
    return applied, refused


def queue(root: Path, run_id: str) -> str:
    rows = ["| Candidate | Title | Year | Recommendation |", "|---|---|---|---|"]
    for path, record in candidates_of_run(root, run_id):
        if not (record["screening"] or {}).get("passed"):
            continue
        title = record["title"].replace("|", "\\|").replace("\n", " ")
        value = (record["recommendation"] or {}).get("value", "none yet")
        rows.append(f"| [{record['id']}]({path.relative_to(root).as_posix()}) | {title} | "
                    f"{record['publication_year'] or ''} | {value} |")
    return "\n".join(rows)


def numbers(root: Path, run_id: str) -> str:
    """The numbers of the run, counted here so that nobody counts them by hand."""
    manifest = load_json(root / "runs" / f"{run_id}.json")
    limits, counts = manifest["limits"], manifest["counts"]
    searches = manifest.get("searches")
    if searches:  # a run over several facets
        lines = [f"- Facets: {', '.join(search['facet'] for search in searches)}",
                 f"- Published: {limits['published_from']} to {limits['published_to']}"]
        lines += [f"- {search['facet']}: {search['hits']} hits, {search['duplicates']} duplicates, "
                  f"{search['new']} new" for search in searches]
    else:
        lines = [f"- Facet: {limits['facet']}",
                 f"- Published: {limits['published_from']} to {limits['published_to']}"]
    lines += [f"- {label}: {counts[key]}" for label, key in COUNTS]
    values = [(record["recommendation"] or {}).get("value") for _, record in candidates_of_run(root, run_id)
              if (record["screening"] or {}).get("passed")]
    lines += [f"- {value}: {values.count(value)}" for value in RECOMMENDATIONS]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write and update candidate records.")
    parser.add_argument("command", choices=["work-files", "apply", "queue", "numbers", "clean"])
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not RUN_ID.fullmatch(args.run_id):
        print("candidates: --run-id must look like flow1-2026-12-11T0930Z", file=sys.stderr)
        return 2
    try:
        if args.command == "work-files":
            print("\n".join(work_files(root, args.run_id)))
        elif args.command == "apply":
            applied, refused = apply_results(root, args.run_id)
            print("\n".join(applied))
            for line in refused:
                print(f"refused: {line}", file=sys.stderr)
            print(f"candidates: {len(applied)} result(s) applied, {len(refused)} refused.", file=sys.stderr)
            return 1 if refused else 0
        elif args.command == "queue":
            print(queue(root, args.run_id))
        elif args.command == "numbers":
            print(numbers(root, args.run_id))
        else:
            shutil.rmtree(root / ".work" / args.run_id, ignore_errors=True)
            print(f"candidates: .work/{args.run_id}/ deleted.", file=sys.stderr)
    except (OSError, ValueError) as err:
        print(f"candidates: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
