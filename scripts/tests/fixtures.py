"""Shared test data: one valid record of each kind and a temporary repository."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import validate  # noqa: E402

CANDIDATE = {
    "id": "C-W100",
    "record_type": "candidate",
    "schema_version": "1",
    "openalex_id": "W100",
    "title": "Information overload in hybrid meetings",
    "authors": ["A. Example", "B. Example"],
    "publication_year": 2026,
    "publication_date": "2026-11-20",
    "type": "article",
    "language": "en",
    "doi": "10.1234/example.100",
    "no_doi": False,
    "url": "https://doi.org/10.1234/example.100",
    "found_on": "Example Journal",
    "research_tier": 1,
    "abstract_inverted_index": {"Meetings": [0], "cause": [1], "overload.": [2]},
    "discovery": {
        "run_id": "flow1-2026-12-11T0900Z",
        "discovered_on": "2026-12-11",
        "source": "openalex",
        "facet": "F4",
        "query": "https://api.openalex.org/works?filter=example",
    },
    "screening": {
        "criteria": {
            "work_context": "met",
            "facet": "met",
            "impact": "met",
            "digital_lever": "unclear",
        },
        "exclusion_signals": [],
        "passed": True,
    },
    "recommendation": {"value": "Consider inclusion", "reason": "Three criteria are met; the lever is unclear."},
    "decision": {"status": "", "decided_by": "", "decided_on": "", "note": ""},
}

SOURCE = {
    "id": "S-W100",
    "record_type": "source",
    "schema_version": "1",
    "candidate_id": "C-W100",
    "openalex_id": "W100",
    "title": CANDIDATE["title"],
    "authors": CANDIDATE["authors"],
    "publication_year": 2026,
    "publication_date": "2026-11-20",
    "type": "article",
    "language": "en",
    "doi": "10.1234/example.100",
    "no_doi": False,
    "url": "https://doi.org/10.1234/example.100",
    "found_on": "Example Journal",
    "research_tier": 1,
    "abstract_inverted_index": CANDIDATE["abstract_inverted_index"],
    "discovered_on": "2026-12-11",
    "status": "Approved",
    "approved_by": "Reviewer",
    "approved_on": "2026-12-12",
    "integration": {"run_id": "flow2-2026-12-13T0900Z", "integrated_on": "2026-12-13"},
}

FINDING = {
    "id": "F-W100-01",
    "record_type": "finding",
    "schema_version": "1",
    "source_id": "S-W100",
    "research_question": None,
    "claim": "Meetings are associated with overload.",
    "method": None,
    "sample": None,
    "region": None,
    "context": None,
    "facet": "F4",
    "impact_type": "Belastung",
    "lever_type": "Informationsfluss",
    "direction": None,
    "limitations": None,
    "agent_note": None,
    "quote": "Meetings cause overload.",
    "cross_check": {"result": "agrees", "note": None},
    "extraction": {"run_id": "flow2-2026-12-13T0900Z", "extracted_on": "2026-12-13"},
}


RUN = {
    "id": "flow1-2026-12-11T0900Z",
    "record_type": "run",
    "schema_version": "1",
    "flow": "flow1",
    "started_at": "2026-12-11T09:00:00Z",
    "ended_at": "2026-12-11T09:20:00Z",
    "scope_version": "0.1",
    "limits": {"facet": "F4", "published_from": "2026-11-13", "published_to": "2026-12-11"},
    "query": "https://api.openalex.org/works?filter=example",
    "counts": {
        "hits": 1, "duplicates": 0, "candidates": 1, "without_doi": 0,
        "without_abstract": 0, "screened": 1, "passed_screening": 1,
        "sources": 0, "findings": 0,
    },
    "record_ids": ["C-W100"],
    "start_commit": "0123456789abcdef0123456789abcdef01234567",
    "models": [{"subagent": "example", "model": "example-model", "effort": "medium"}],
    "errors": [],
}

RUN2 = dict(RUN, id="flow2-2026-12-13T0900Z", flow="flow2", query=None,
            limits={"facet": None, "published_from": None, "published_to": None})


class RepoCase(unittest.TestCase):
    """Gives each test a repository with the real scope file and two run manifests."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="dexra-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "scope").mkdir()
        shutil.copy(REPO / "scope" / "scope.json", self.root / "scope" / "scope.json")
        self.write("runs", RUN)
        self.write("runs", RUN2)

    def write(self, folder: str, record: dict, name: str | None = None) -> Path:
        target = self.root / folder
        target.mkdir(parents=True, exist_ok=True)
        path = target / (name or record["id"] + ".json")
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def candidate(self, **changes) -> dict:
        record = copy.deepcopy(CANDIDATE)
        record.update(changes)
        return record

    def violations(self) -> list[str]:
        return validate.validate(self.root)

    def assert_violation(self, fragment: str):
        found = self.violations()
        self.assertTrue(any(fragment in line for line in found),
                        f"expected a violation containing {fragment!r}, got {found}")


class GitCase(RepoCase):
    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args],
            capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.commit("start")

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
