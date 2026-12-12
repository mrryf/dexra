#!/usr/bin/env python3
"""The decision checklist of a Flow 1 pull request.

The reviewer decides in the description of the pull request: a tick on a
candidate approves it, and a tick on "Review complete" says that the review is
done. This script prints that checklist, and it copies the ticks into the
candidate records. It is the only script that writes a decision, and it writes
nothing but what the checklist says. It contains no model and makes no
judgement. The GitHub workflow "Decisions" runs it; a session never does, and
never ticks a box.

Usage:
    python3 scripts/decisions.py checklist --run-id ID [--root PATH]
    python3 scripts/decisions.py apply --body-file FILE --pull-request NUMBER
                                       --decided-by LOGIN --decided-on YYYY-MM-DD
                                       [--root PATH]

checklist   Prints the checklist of the run as Markdown, for the description
            of the pull request: one line per candidate that passed screening,
            with its recommendation, the reason and a link to the source.
            The candidates are ordered by recommendation. A candidate rated
            "Recommend rejection" is listed without the reason, which stays in
            its record. A checklist too long for the description of a pull
            request is refused and not shortened.
apply       Reads the description of the pull request from FILE and writes the
            decisions into the candidate records.
            "Review complete" ticked: a ticked candidate becomes Approved, a
            candidate without a tick becomes Rejected. The record of a rejected
            candidate stays, so that a later run does not find the work again.
            "Review complete" not ticked: the decisions that this script wrote
            for this pull request are emptied again.
            A decision that somebody entered by hand is never changed.

Output: one line per changed or kept record on standard output, messages on
standard error.
Exit codes: 0 done; 1 the checklist was refused (apply: nothing was written;
checklist: it is too long for the description of a pull request); 2 could
not run.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from candidates import EMPTY_DECISION, RUN_ID, candidates_of_run, save  # noqa: E402
from dexra_records import is_date, load_json  # noqa: E402

START = "<!-- decisions:start -->"
END = "<!-- decisions:end -->"
COMPLETE = "Review complete"
# The order of the checklist. A value that is not listed comes last.
ORDER = ["Recommend inclusion", "Consider inclusion", "Recommend rejection"]
# Listed as a short line without the reason; the reason stays in the record.
SHORT = {"Recommend rejection"}
# GitHub holds 65,536 characters in the description of a pull request. The
# numbers of the run stand before the checklist, so the checklist stays below.
LIMIT = 60000


class TooLong(Exception):
    pass
CANDIDATE_LINE = re.compile(r"- \[([ xX])\] (C-[A-Za-z0-9]+) · ")
COMPLETE_LINE = re.compile(r"- \[([ xX])\] " + COMPLETE + r"\b")


def one_line(text: str) -> str:
    return " ".join(str(text).split())


def checklist(root: Path, run_id: str) -> str:
    lines = [START, "## Decisions", ""]
    groups: dict[str, list[str]] = {}
    for _, record in candidates_of_run(root, run_id):
        if not (record["screening"] or {}).get("passed"):
            continue
        recommendation = record["recommendation"] or {}
        value = recommendation.get("value", "No recommendation")
        title = one_line(record["title"]).replace("[", "\\[").replace("]", "\\]")
        year = f" ({record['publication_year']})" if record["publication_year"] else ""
        # The facets the study is about, and the facet of the search that found it.
        content = ", ".join(record["screening"].get("facets") or [])
        search = f"search {record['discovery']['facet']}"
        facets = f"{content} ({search})" if content else search
        row = f"- [ ] {record['id']} · **{value}** · [{title}](<{record['url']}>){year} · {facets}"
        if value not in SHORT:
            row += f"<br>{one_line(recommendation.get('reason', ''))}"
        groups.setdefault(value, []).append(row)
    if not groups:
        return "\n".join(lines + ["No candidate of this run passed screening. There is nothing to decide.", END])
    lines += [
        f"Tick every candidate you approve. Then tick \"{COMPLETE}\". Every candidate without a tick "
        "is then recorded as Rejected; its record stays, so that it is not found again.",
        "",
        "The candidates are ordered by recommendation. A candidate rated Recommend rejection is listed "
        "without the reason; the reason stands in its record under `candidates/`.",
        "",
    ]
    for value in [value for value in ORDER if value in groups] + sorted(set(groups) - set(ORDER)):
        lines += [f"### {value} ({len(groups[value])})", "", *groups[value], ""]
    lines += [
        "When you are done:",
        "",
        f"- [ ] {COMPLETE}: record my decisions",
        END,
    ]
    text = "\n".join(lines)
    if len(text) > LIMIT:
        raise TooLong(f"the checklist has {len(text)} characters; more than {LIMIT} do not fit into the "
                      "description of a pull request together with the numbers of the run")
    return text


def read_checklist(body: str) -> tuple[dict[str, bool], bool] | None:
    """Returns (ticks per candidate id, review complete), or None if the text has no checklist.

    Raises ValueError for a checklist that cannot be read without doubt.
    """
    lines = [line.rstrip() for line in body.splitlines()]
    if START not in lines:
        return None
    if lines.count(START) > 1 or lines.count(END) != 1 or lines.index(END) < lines.index(START):
        raise ValueError("the checklist must have exactly one start line and one end line")
    ticks: dict[str, bool] = {}
    complete = []
    for line in lines[lines.index(START) + 1:lines.index(END)]:
        found = CANDIDATE_LINE.match(line)
        if found:
            if found.group(2) in ticks:
                raise ValueError(f"{found.group(2)} stands in the checklist more than once")
            ticks[found.group(2)] = found.group(1) != " "
            continue
        found = COMPLETE_LINE.match(line)
        if found:
            complete.append(found.group(1) != " ")
    if not ticks:
        return {}, False
    if len(complete) != 1:
        raise ValueError(f'the checklist must have exactly one line "{COMPLETE}"')
    return ticks, complete[0]


def apply_checklist(root: Path, body: str, pull_request: int, decided_by: str, decided_on: str) -> list[str]:
    """Writes the decisions and returns one line per changed or kept record."""
    read = read_checklist(body)
    if read is None:
        return []
    ticks, complete = read
    records = {}
    for candidate_id in ticks:
        path = root / "candidates" / f"{candidate_id}.json"
        if not path.is_file():
            raise ValueError(f"{candidate_id} stands in the checklist but has no candidate record")
        records[candidate_id] = (path, load_json(path))

    notes = {"Approved": f"Approved in the checklist of pull request #{pull_request}.",
             "Rejected": f"Not approved in the checklist of pull request #{pull_request}."}
    done = []
    for candidate_id, ticked in ticks.items():
        path, record = records[candidate_id]
        decision = record["decision"]
        empty = decision == EMPTY_DECISION
        own = decision["status"] in notes and decision["note"] == notes[decision["status"]]
        if not (empty or own):
            done.append(f"{candidate_id}\tkept: {decision['status']}, entered by hand")
            continue
        if complete:
            status = "Approved" if ticked else "Rejected"
            if decision["status"] == status:
                continue
            record["decision"] = {"status": status, "decided_by": decided_by,
                                  "decided_on": decided_on, "note": notes[status]}
            done.append(f"{candidate_id}\t{status}")
        elif own:
            record["decision"] = dict(EMPTY_DECISION)
            done.append(f"{candidate_id}\temptied")
        else:
            continue
        save(path, record)
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The decision checklist of a Flow 1 pull request.")
    parser.add_argument("command", choices=["checklist", "apply"])
    parser.add_argument("--run-id")
    parser.add_argument("--body-file", type=Path)
    parser.add_argument("--pull-request", type=int)
    parser.add_argument("--decided-by", default="")
    parser.add_argument("--decided-on", default="")
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "checklist":
            if not args.run_id or not RUN_ID.fullmatch(args.run_id):
                print("decisions: --run-id must look like flow1-2026-12-11T0930Z", file=sys.stderr)
                return 2
            try:
                print(checklist(root, args.run_id))
            except TooLong as err:
                print(f"refused: {err}", file=sys.stderr)
                return 1
            return 0
        if (args.body_file is None or args.pull_request is None or args.pull_request < 1
                or not args.decided_by.strip() or not is_date(args.decided_on)):
            print("decisions: apply needs --body-file, --pull-request, --decided-by and "
                  "--decided-on as a real date (YYYY-MM-DD)", file=sys.stderr)
            return 2
        body = args.body_file.read_text(encoding="utf-8")
        try:
            done = apply_checklist(root, body, args.pull_request, args.decided_by.strip(), args.decided_on)
        except ValueError as err:
            print(f"refused: {err}", file=sys.stderr)
            return 1
        if done:
            print("\n".join(done))
        print(f"decisions: {len(done)} record(s) changed or kept.", file=sys.stderr)
    except OSError as err:
        print(f"decisions: {err}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
