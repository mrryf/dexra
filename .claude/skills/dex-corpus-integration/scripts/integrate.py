#!/usr/bin/env python3
"""Integrate approved candidates into the corpus.

Usage:
    python3 integrate.py start [--candidate ID] [--base REF]
    python3 integrate.py check-findings --run-id ID
    python3 integrate.py write --run-id ID [--base REF]

start           Lists the candidates that are Approved on the base branch
                (default: origin/main) and are not in the corpus yet, gives
                the run its id and writes for each candidate the file
                .work/<run id>/<candidate id>.txt with the title and the text
                the findings are taken from: the full text where OpenAlex
                holds one that passes the checks in fulltext.py, otherwise
                the abstract. Full texts are fetched for these candidates
                only. A download that OpenAlex refuses for the moment is
                tried again after the time the refusal names, so the command
                can take minutes. The summary names the basis of each
                candidate and, for an abstract, the reason.
                A publication is integrated once: a candidate with the same
                title and authors as a source, or as another approved
                candidate that was discovered earlier, is left out and named.
                Prints a JSON summary and saves it as .work/<run id>/start.json.
check-findings  Checks the findings the extractor returned, saved as
                .work/<run id>/<candidate id>.findings.json: the fields, the
                allowed classification values, and the quote. A quote from a
                full text must occur word for word in one paragraph under
                the section the finding names; a quote from an abstract must
                occur word for word in the abstract. Changes nothing.
write           The only way into corpus/. For each candidate of the run it
                first runs the Approved check against the base branch, then
                checks the findings and their Cross-Check results
                (.work/<run id>/<candidate id>.crosscheck-<NN>.json), and only
                then writes the source and its findings. A candidate with any
                problem is refused as a whole; nothing of it is written.

The folder .work/ is ignored by Git. The text in it, abstract or full text,
exists for the run only and is never stored in a record.

Output: results on standard output, messages on standard error.
Exit codes: 0 done; 1 at least one candidate or file was refused; 2 could not
run (no Git repository, base branch not found, run not started, no OpenAlex
key). A full text that is missing or unusable is not a refusal: the abstract
is taken and the reason is named.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fulltext  # noqa: E402
from approved_check import DEFAULT_BASE, CannotRun, approval_problem, decision_on_base, require_base  # noqa: E402
from dexra_records import (check_schema, load_json, load_schema, rebuild_abstract,  # noqa: E402
                           record_files, work_key)
from quote_check import MIN_WORDS, quote_problem  # noqa: E402

RUN_ID = re.compile(r"flow2-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z")
# What the extractor supplies for each finding. Ids, the basis, the
# Cross-Check result and the run are added here.
CONTENT = ["research_question", "claim", "method", "sample", "region", "context", "facet",
           "impact_type", "lever_type", "direction", "limitations", "agent_note", "quote", "section"]
COPIED = ["openalex_id", "title", "authors", "publication_year", "publication_date", "type",
          "language", "doi", "no_doi", "url", "found_on", "research_tier", "abstract_inverted_index"]


def save(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def work_folder(root: Path, run_id: str) -> Path:
    return root / ".work" / run_id


def start(root: Path, base: str, only: str | None, now: datetime.datetime,
          get, wait=time.sleep) -> tuple[dict, list[str]]:
    """Returns (summary, candidates left out with the reason).

    get fetches one address from OpenAlex; if it is None, the key is read and
    the real request is used. wait pauses after a refused request.
    """
    require_base(root, base)
    run_id = now.strftime("flow2-%Y-%m-%dT%H%MZ")
    folder = work_folder(root, run_id)
    eligible, left_out = [], []
    for path in record_files(root, "candidate"):
        record = load_json(path)
        candidate_id = record["id"]
        if only and candidate_id != only:
            continue
        if (root / "corpus" / "sources" / f"S-{record['openalex_id']}.json").exists():
            if only:
                left_out.append(f"{candidate_id}: is already in the corpus")
            continue
        problem = approval_problem(root, base, candidate_id)
        if problem:
            if only or record["decision"].get("status") == "Approved":
                left_out.append(problem)
            continue
        if record["abstract_inverted_index"] is None:
            left_out.append(f"{candidate_id}: has no abstract, so no finding can be taken from it")
            continue
        eligible.append(record)

    # A publication is integrated once. Of two approved candidates with the
    # same title and authors, the one discovered first is taken; on a tie,
    # the one with the smaller id.
    taken = {}
    for path in record_files(root, "source"):
        source = load_json(path)
        work = work_key(source.get("title"), source.get("authors"))
        if work is not None:
            taken[work] = source["id"]
    twins = {}
    for record in sorted(eligible, key=lambda item: (item["discovery"]["discovered_on"], item["id"])):
        work = work_key(record["title"], record["authors"])
        if work is None:
            continue
        if work in taken:
            twins[record["id"]] = taken[work]
        else:
            taken[work] = record["id"]

    taken_records = []
    for record in eligible:
        candidate_id = record["id"]
        if candidate_id in twins:
            left_out.append(f"{candidate_id}: is the same publication as {twins[candidate_id]} "
                            "(same title and authors); a publication is integrated once")
            continue
        taken_records.append(record)
    # The full text is fetched only here: for candidates that are approved on
    # the base branch and will be integrated.
    found = fulltext.texts(taken_records, get or fulltext.http_get(), wait) if taken_records else {}
    ready = []
    for record in taken_records:
        candidate_id = record["id"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{candidate_id}.txt").write_text(found[candidate_id]["text"], encoding="utf-8")
        ready.append(candidate_id)
    if only and not ready and not left_out:
        left_out.append(f"{only}: no such candidate record")
    summary = {
        "run_id": run_id,
        "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "base": base,
        "candidates": ready,
        "texts": [{"candidate_id": candidate_id, "basis": found[candidate_id]["basis"],
                   "reason": found[candidate_id]["reason"]} for candidate_id in ready],
    }
    if ready:
        save(folder / "start.json", summary)
        summary["summary_file"] = (folder / "start.json").relative_to(root).as_posix()
    return summary, left_out


def started(root: Path, run_id: str) -> dict:
    path = work_folder(root, run_id) / "start.json"
    if not RUN_ID.fullmatch(run_id) or not path.is_file():
        raise CannotRun(f"run {run_id!r} was not started; run 'start' first")
    return load_json(path)


def content_schema() -> dict:
    properties = load_schema("finding.schema.json")["properties"]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["findings"],
        "properties": {"findings": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": CONTENT,
                "properties": {key: properties[key] for key in CONTENT},
            },
        }},
    }


def basis_of(run: dict, candidate_id: str) -> str:
    """The text the run gave the extractor for this candidate. The abstract unless the run says otherwise."""
    for entry in run.get("texts") or []:
        if entry.get("candidate_id") == candidate_id:
            return entry.get("basis") or fulltext.ABSTRACT
    return fulltext.ABSTRACT


def load_findings(root: Path, run_id: str, candidate: dict, basis: str) -> tuple[list[dict], list[str]]:
    """The findings the extractor returned for one candidate, and what is wrong with them."""
    path = work_folder(root, run_id) / f"{candidate['id']}.findings.json"
    if not path.is_file():
        return [], [f"{path.name}: file is missing"]
    try:
        given = load_json(path)
    except ValueError as err:
        return [], [f"{path.name}: {err}"]
    problems = [f"{path.name}: {problem}" for problem in check_schema(given, content_schema())]
    if problems:
        return [], problems
    abstract = rebuild_abstract(candidate["abstract_inverted_index"])
    text = None
    if basis == fulltext.FULL_TEXT:
        # The full text is not stored anywhere else: the file of the run is the only copy.
        text_path = work_folder(root, run_id) / f"{candidate['id']}.txt"
        if not text_path.is_file():
            return [], [f"{text_path.name}: the text of the run is missing, so the quotes cannot be checked"]
        text = text_path.read_text(encoding="utf-8")
    for number, finding in enumerate(given["findings"], 1):
        if text is not None:
            problem = fulltext.quote_place_problem(finding["quote"], finding["section"], text, MIN_WORDS)
        elif finding["section"] is not None:
            problem = "section must be null for a finding from the abstract"
        else:
            problem = quote_problem(finding["quote"], abstract)
        if problem:
            problems.append(f"{path.name}: finding {number}: {problem}")
    return given["findings"], problems


def load_cross_checks(root: Path, run_id: str, candidate_id: str, count: int) -> tuple[list[dict], list[str]]:
    schema = load_schema("finding.schema.json")["properties"]["cross_check"]
    results, problems = [], []
    for number in range(1, count + 1):
        path = work_folder(root, run_id) / f"{candidate_id}.crosscheck-{number:02d}.json"
        if not path.is_file():
            problems.append(f"{path.name}: file is missing; every finding needs its Cross-Check")
            continue
        try:
            given = load_json(path)
        except ValueError as err:
            problems.append(f"{path.name}: {err}")
            continue
        result = {"result": given.get("result"), "note": given.get("note")} if isinstance(given, dict) else given
        found = check_schema(result, schema, "cross_check")
        if not found and result["result"] == "disputed" and not (result["note"] or "").strip():
            found = ["cross_check.note: a disputed finding needs the reason"]
        problems += [f"{path.name}: {problem}" for problem in found]
        results.append(result)
    return results, problems


def check_findings(root: Path, run_id: str) -> tuple[list[str], list[str]]:
    accepted, refused = [], []
    run = started(root, run_id)
    for candidate_id in run["candidates"]:
        candidate = load_json(root / "candidates" / f"{candidate_id}.json")
        findings, problems = load_findings(root, run_id, candidate, basis_of(run, candidate_id))
        refused += problems
        if not problems:
            accepted.append(f"{candidate_id}\t{len(findings)} finding(s)")
    return accepted, refused


def write(root: Path, run_id: str, base: str) -> tuple[list[str], list[str]]:
    require_base(root, base)
    run = started(root, run_id)
    day = run["started_at"][:10]
    written, refused = [], []
    for candidate_id in run["candidates"]:
        # The Approved check comes first. Without it nothing else is looked at.
        problem = approval_problem(root, base, candidate_id)
        if problem:
            refused.append(f"{candidate_id}: refused, {problem}")
            continue
        candidate = load_json(root / "candidates" / f"{candidate_id}.json")
        decision = decision_on_base(root, base, candidate_id)
        basis = basis_of(run, candidate_id)
        findings, problems = load_findings(root, run_id, candidate, basis)
        cross_checks, more = load_cross_checks(root, run_id, candidate_id, len(findings))
        problems += more

        work = candidate["openalex_id"]
        source = {
            "id": f"S-{work}",
            "record_type": "source",
            "schema_version": "1",
            "candidate_id": candidate_id,
            **{key: candidate[key] for key in COPIED},
            "discovered_on": candidate["discovery"]["discovered_on"],
            "status": "Approved",
            "approved_by": decision["decided_by"],
            "approved_on": decision["decided_on"],
            "integration": {"run_id": run_id, "integrated_on": day},
        }
        records = [("corpus/sources", source)]
        if not problems:
            problems += check_schema(source, load_schema("source.schema.json"))
            for number, (finding, cross_check) in enumerate(zip(findings, cross_checks), 1):
                record = {
                    "id": f"F-{work}-{number:02d}",
                    "record_type": "finding",
                    "schema_version": "1",
                    "source_id": source["id"],
                    **{key: finding[key] for key in CONTENT},
                    "basis": basis,
                    "cross_check": cross_check,
                    "extraction": {"run_id": run_id, "extracted_on": day},
                }
                problems += check_schema(record, load_schema("finding.schema.json"))
                records.append(("corpus/findings", record))
        if problems:
            refused += [f"{candidate_id}: refused, {problem}" for problem in problems]
            continue
        for folder, record in records:
            save(root / folder / f"{record['id']}.json", record)
            written.append(f"{folder}/{record['id']}.json")
    return written, refused


def main(argv: list[str] | None = None, root: Path = ROOT, now: datetime.datetime | None = None,
         get=None, wait=time.sleep) -> int:
    parser = argparse.ArgumentParser(description="Integrate approved candidates into the corpus.")
    parser.add_argument("command", choices=["start", "check-findings", "write"])
    parser.add_argument("--run-id")
    parser.add_argument("--candidate", help="start: take only this candidate")
    parser.add_argument("--base", default=DEFAULT_BASE)
    args = parser.parse_args(argv)
    try:
        if args.command == "start":
            summary, refused = start(root, args.base, args.candidate,
                                     now or datetime.datetime.now(datetime.timezone.utc),
                                     get, wait)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            for entry in summary["texts"]:
                if entry["basis"] == fulltext.ABSTRACT:
                    print(f"abstract: {entry['candidate_id']}: {entry['reason']}", file=sys.stderr)
            if not summary["candidates"]:
                print("integrate: no candidate is ready for integration.", file=sys.stderr)
        else:
            if not args.run_id:
                parser.error("--run-id is required")
            if args.command == "check-findings":
                done, refused = check_findings(root, args.run_id)
            else:
                done, refused = write(root, args.run_id, args.base)
            print("\n".join(done))
    except (CannotRun, fulltext.CannotStart) as err:
        print(f"integrate: {err}", file=sys.stderr)
        return 2
    except PermissionError as err:
        print(f"integrate: writing was not permitted ({err.filename}). If the shell sandbox is on, "
              "this one command has to run outside it.", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError) as err:
        print(f"integrate: {type(err).__name__}: {err}", file=sys.stderr)
        return 2
    for line in refused:
        print(f"refused: {line}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
