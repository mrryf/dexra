#!/usr/bin/env python3
"""Validate the scope file and all record files of the repository.

Usage:
    python3 scripts/validate.py [--root PATH]

Checks the scope file, the candidate records, the sources, the findings and
the run manifests against their schemas and against the rules that span several fields or
several records. It changes nothing.

Output: one line per violation on standard output, "<file>: <message>".
Exit codes: 0 everything is valid; 1 at least one violation; 2 the check
itself could not run (wrong arguments, unusable schema).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dexra_records import (  # noqa: E402
    RECORD_AREAS,
    SCOPE_FILE,
    SCOPE_SCHEMA,
    SchemaError,
    check_schema,
    facets_problem,
    is_date,
    is_timestamp,
    load_json,
    load_schema,
    record_files,
)

INSUFFICIENT = "Insufficient information"


def run_rules(record: dict) -> list[str]:
    problems = []
    if not record["id"].startswith(record["flow"] + "-"):
        problems.append("id: must start with the flow, for example 'flow1-'")
    for field in ("started_at", "ended_at"):
        if not is_timestamp(record[field]):
            problems.append(f"{field}: is not a real UTC time (YYYY-MM-DDTHH:MM:SSZ)")
    if is_timestamp(record["started_at"]) and is_timestamp(record["ended_at"]):
        if record["ended_at"] < record["started_at"]:
            problems.append("ended_at: lies before started_at")
    for field in ("published_from", "published_to"):
        value = record["limits"][field]
        if value is not None and not is_date(value):
            problems.append(f"limits.{field}: is not a real date (YYYY-MM-DD)")
    if record["query"] is not None and "api_key" in record["query"].lower():
        problems.append("query: must be recorded without the API key")
    searches = record.get("searches")
    for search in searches or []:
        if "api_key" in search["query"].lower():
            problems.append("searches: a query must be recorded without the API key")
    if searches:
        if record["query"] is not None or record["limits"]["facet"] is not None:
            problems.append("a run with searches records no single query and no single facet")
        if len({search["facet"] for search in searches}) != len(searches):
            problems.append("searches: each facet stands once")
    elif record["flow"] == "flow1" and (record["query"] is None or record["limits"]["facet"] is None):
        problems.append("a flow1 run records its query and its facet, or one search per facet")
    return problems


def run_reference(run_id: str, field: str, run_ids: set[str]) -> list[str]:
    if run_id in run_ids:
        return []
    return [f"{field}: no run manifest runs/{run_id}.json exists"]


def candidate_rules(record: dict) -> list[str]:
    problems = []
    if record["id"] != "C-" + record["openalex_id"]:
        problems.append("id: must be 'C-' followed by openalex_id")
    if record["no_doi"] != (record["doi"] is None):
        problems.append("no_doi: must be true exactly when doi is null")
    for field in ("publication_date",):
        if record[field] is not None and not is_date(record[field]):
            problems.append(f"{field}: is not a real date (YYYY-MM-DD)")
    if not is_date(record["discovery"]["discovered_on"]):
        problems.append("discovery.discovered_on: is not a real date (YYYY-MM-DD)")

    has_abstract = record["abstract_inverted_index"] is not None
    screening = record["screening"]
    recommendation = record["recommendation"]

    if screening is not None:
        if not has_abstract:
            problems.append("screening: a hit without abstract is not screened; must be null")
        verdicts = screening["criteria"].values()
        should_pass = "not_met" not in verdicts and not screening["exclusion_signals"]
        if screening["passed"] != should_pass:
            problems.append(
                "screening.passed: must be true exactly when no criterion is "
                "'not_met' and no exclusion signal is named"
            )
        if "facets" in screening and facets_problem(screening):
            problems.append(facets_problem(screening))
        if not screening["passed"] and recommendation is not None:
            problems.append("recommendation: a hit that fails screening gets none; must be null")
    if not has_abstract and recommendation is not None and recommendation["value"] != INSUFFICIENT:
        problems.append(f"recommendation.value: a hit without abstract can only get {INSUFFICIENT!r}")
    if recommendation is not None and screening is None and has_abstract:
        problems.append("recommendation: needs a screening result first")

    problems += decision_rules(record["decision"])
    return problems


def decision_rules(decision: dict) -> list[str]:
    problems = []
    status = decision["status"]
    by = decision["decided_by"].strip()
    on = decision["decided_on"].strip()
    note = decision["note"].strip()
    if status == "":
        if by or on or note:
            problems.append(
                "decision.status: is empty although other decision fields are "
                "filled; enter Approved, Rejected or Hold"
            )
        return problems
    if not by:
        problems.append("decision.decided_by: is required once a status is entered")
    if not is_date(on):
        problems.append("decision.decided_on: is required as a real date (YYYY-MM-DD) once a status is entered")
    if status == "Rejected" and not note:
        problems.append("decision.note: a rejection needs its reason")
    if status == "Hold" and not note:
        problems.append("decision.note: a hold needs the missing information")
    return problems


def source_rules(record: dict, candidate_ids: set[str], sources_with_findings: set[str]) -> list[str]:
    problems = []
    if record["id"] != "S-" + record["openalex_id"]:
        problems.append("id: must be 'S-' followed by openalex_id")
    if record["candidate_id"] != "C-" + record["openalex_id"]:
        problems.append("candidate_id: must be 'C-' followed by openalex_id")
    if record["candidate_id"] not in candidate_ids:
        problems.append(f"candidate_id: no candidate record {record['candidate_id']} exists")
    if record["no_doi"] != (record["doi"] is None):
        problems.append("no_doi: must be true exactly when doi is null")
    if record["publication_date"] is not None and not is_date(record["publication_date"]):
        problems.append("publication_date: is not a real date (YYYY-MM-DD)")
    for field in ("discovered_on", "approved_on"):
        if not is_date(record[field]):
            problems.append(f"{field}: is not a real date (YYYY-MM-DD)")
    if not is_date(record["integration"]["integrated_on"]):
        problems.append("integration.integrated_on: is not a real date (YYYY-MM-DD)")
    if record["id"] not in sources_with_findings:
        problems.append("a source needs at least one finding; none refers to this source")
    return problems


def finding_rules(record: dict, source_ids: set[str]) -> list[str]:
    problems = []
    if record["source_id"] not in source_ids:
        problems.append(f"source_id: no source record {record['source_id']} exists")
    expected = "F-" + record["source_id"][2:] + "-"
    if not record["id"].startswith(expected):
        problems.append(f"id: must start with {expected!r} to match source_id")
    if not is_date(record["extraction"]["extracted_on"]):
        problems.append("extraction.extracted_on: is not a real date (YYYY-MM-DD)")
    return problems


def scope_rules(scope: dict) -> list[str]:
    problems = []
    for key, id_field, expected in (
        ("facets", "id", ["F1", "F2", "F3", "F4", "F5"]),
        ("impact_types", "value", ["Belastung", "Positiv", "Organisational", "Nutzung"]),
        ("exclusion_signals", "id", ["wrong_population", "digital_as_treatment", "private_life", "physical_effects"]),
    ):
        found = sorted(item[id_field] for item in scope[key])
        if found != sorted(expected):
            problems.append(f"{key}: must contain each of {expected} exactly once")
    found = sorted(item["id"] for item in scope["inclusion_criteria"]["criteria"])
    if found != ["digital_lever", "facet", "impact", "work_context"]:
        problems.append("inclusion_criteria.criteria: must contain each of the four criteria exactly once")
    if not is_date(scope["scope_date"]):
        problems.append("scope_date: is not a real date (YYYY-MM-DD)")
    return problems


def validate(root: Path) -> list[str]:
    """Return all violations as '<file>: <message>' lines."""
    violations: list[str] = []

    def report(path: Path, messages: list[str]) -> None:
        shown = path.relative_to(root).as_posix()
        violations.extend(f"{shown}: {message}" for message in messages)

    # Scope file.
    scope_path = root / SCOPE_FILE
    if not scope_path.is_file():
        violations.append(f"{SCOPE_FILE}: file is missing")
    else:
        try:
            scope = load_json(scope_path)
        except ValueError as err:
            report(scope_path, [str(err)])
        else:
            problems = check_schema(scope, load_schema(SCOPE_SCHEMA))
            report(scope_path, problems or scope_rules(scope))

    # Records: first the schema of every file, then the rules across records.
    valid: dict[str, dict[Path, dict]] = {}
    for record_type, (_, schema_name) in RECORD_AREAS.items():
        schema = load_schema(schema_name)
        valid[record_type] = {}
        for path in record_files(root, record_type):
            try:
                record = load_json(path)
            except ValueError as err:
                report(path, [str(err)])
                continue
            problems = check_schema(record, schema)
            if not problems and path.name != record["id"] + ".json":
                problems.append(f"file name must be {record['id']}.json to match the id")
            if problems:
                report(path, problems)
            else:
                valid[record_type][path] = record

    run_ids = {record["id"] for record in valid["run"].values()}
    candidate_ids = {record["id"] for record in valid["candidate"].values()}
    source_ids = {record["id"] for record in valid["source"].values()}
    sources_with_findings = {record["source_id"] for record in valid["finding"].values()}

    for path, record in valid["run"].items():
        report(path, run_rules(record))
    for path, record in valid["candidate"].items():
        report(path, candidate_rules(record)
               + run_reference(record["discovery"]["run_id"], "discovery.run_id", run_ids))
    for path, record in valid["source"].items():
        report(path, source_rules(record, candidate_ids, sources_with_findings)
               + run_reference(record["integration"]["run_id"], "integration.run_id", run_ids))
    for path, record in valid["finding"].items():
        report(path, finding_rules(record, source_ids)
               + run_reference(record["extraction"]["run_id"], "extraction.run_id", run_ids))

    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the scope file and all record files.")
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path,
                        help="repository root (default: the repository this script lies in)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"validate: not a folder: {root}", file=sys.stderr)
        return 2
    try:
        violations = validate(root)
    except SchemaError as err:
        print(f"validate: a schema file is not usable: {err}", file=sys.stderr)
        return 2
    for line in violations:
        print(line)
    if violations:
        print(f"validate: {len(violations)} violation(s).", file=sys.stderr)
        return 1
    print("validate: everything is valid.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
