"""Tests for scripts/validate.py.

Run from the repository root:
    python3 -m unittest discover -s scripts/tests -v
"""
import contextlib
import copy
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import validate  # noqa: E402
from dexra_records import SchemaError, check_schema  # noqa: E402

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


class RepoCase(unittest.TestCase):
    """Gives each test an empty repository with the real scope file."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="dexra-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "scope").mkdir()
        shutil.copy(REPO / "scope" / "scope.json", self.root / "scope" / "scope.json")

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


class ValidRepository(RepoCase):
    def test_scope_file_alone_is_valid(self):
        self.assertEqual(self.violations(), [])

    def test_complete_chain_is_valid(self):
        approved = self.candidate(decision={
            "status": "Approved", "decided_by": "Reviewer", "decided_on": "2026-12-12", "note": ""})
        self.write("candidates", approved)
        self.write("corpus/sources", SOURCE)
        self.write("corpus/findings", FINDING)
        self.assertEqual(self.violations(), [])

    def test_hit_without_abstract_and_doi_is_valid(self):
        record = self.candidate(
            doi=None, no_doi=True, abstract_inverted_index=None, screening=None,
            recommendation={"value": "Insufficient information", "reason": "The work has no abstract."})
        self.write("candidates", record)
        self.assertEqual(self.violations(), [])

    def test_hit_that_fails_screening_is_valid_without_recommendation(self):
        screening = copy.deepcopy(CANDIDATE["screening"])
        screening["criteria"]["work_context"] = "not_met"
        screening["passed"] = False
        self.write("candidates", self.candidate(screening=screening, recommendation=None))
        self.assertEqual(self.violations(), [])

    def test_real_repository_is_valid(self):
        self.assertEqual(validate.validate(REPO), [])


class BrokenFiles(RepoCase):
    def test_broken_json_is_reported_with_line(self):
        folder = self.root / "candidates"
        folder.mkdir()
        (folder / "C-W100.json").write_text('{"id": "C-W100",\n "title": }', encoding="utf-8")
        self.assert_violation("not valid JSON (line 2")

    def test_missing_scope_file(self):
        (self.root / "scope" / "scope.json").unlink()
        self.assert_violation("scope/scope.json: file is missing")

    def test_missing_field(self):
        record = self.candidate()
        del record["title"]
        self.write("candidates", record)
        self.assert_violation("title: required field is missing")

    def test_unknown_field(self):
        self.write("candidates", self.candidate(extra="x"))
        self.assert_violation("extra: unknown field")

    def test_value_outside_allowed_list(self):
        self.write("candidates", self.candidate(recommendation={"value": "Include", "reason": "x"}))
        self.assert_violation("recommendation.value: 'Include' is not allowed")

    def test_file_name_must_match_id(self):
        self.write("candidates", self.candidate(), name="other.json")
        self.assert_violation("file name must be C-W100.json")

    def test_plain_text_abstract_is_refused(self):
        self.write("candidates", self.candidate(abstract_inverted_index="Meetings cause overload."))
        self.assert_violation("abstract_inverted_index: must be object or null")


class CandidateRules(RepoCase):
    def test_no_doi_flag_must_match(self):
        self.write("candidates", self.candidate(doi=None))
        self.assert_violation("no_doi: must be true exactly when doi is null")

    def test_doi_must_be_normalised(self):
        self.write("candidates", self.candidate(doi="https://doi.org/10.1234/Example.100"))
        self.assert_violation("doi:")

    def test_passed_must_follow_from_verdicts(self):
        screening = copy.deepcopy(CANDIDATE["screening"])
        screening["criteria"]["impact"] = "not_met"
        self.write("candidates", self.candidate(screening=screening))
        self.assert_violation("screening.passed: must be true exactly when")

    def test_exclusion_signal_fails_screening(self):
        screening = copy.deepcopy(CANDIDATE["screening"])
        screening["exclusion_signals"] = ["digital_as_treatment"]
        self.write("candidates", self.candidate(screening=screening))
        self.assert_violation("screening.passed: must be true exactly when")

    def test_failed_screening_gets_no_recommendation(self):
        screening = copy.deepcopy(CANDIDATE["screening"])
        screening["criteria"]["impact"] = "not_met"
        screening["passed"] = False
        self.write("candidates", self.candidate(screening=screening))
        self.assert_violation("recommendation: a hit that fails screening gets none")

    def test_hit_without_abstract_is_not_screened(self):
        self.write("candidates", self.candidate(abstract_inverted_index=None))
        self.assert_violation("screening: a hit without abstract is not screened")


class DecisionRules(RepoCase):
    def decide(self, **decision):
        base = {"status": "", "decided_by": "", "decided_on": "", "note": ""}
        base.update(decision)
        self.write("candidates", self.candidate(decision=base))

    def test_unknown_status(self):
        self.decide(status="Approve", decided_by="Reviewer", decided_on="2026-12-12")
        self.assert_violation("decision.status: 'Approve' is not allowed; allowed values: '', 'Approved', 'Rejected', 'Hold'")

    def test_status_needs_person(self):
        self.decide(status="Approved", decided_on="2026-12-12")
        self.assert_violation("decision.decided_by: is required")

    def test_status_needs_real_date(self):
        self.decide(status="Approved", decided_by="Reviewer", decided_on="12.12.2026")
        self.assert_violation("decision.decided_on: is required as a real date")

    def test_rejection_needs_reason(self):
        self.decide(status="Rejected", decided_by="Reviewer", decided_on="2026-12-12")
        self.assert_violation("decision.note: a rejection needs its reason")

    def test_hold_needs_missing_information(self):
        self.decide(status="Hold", decided_by="Reviewer", decided_on="2026-12-12")
        self.assert_violation("decision.note: a hold needs the missing information")

    def test_half_filled_decision(self):
        self.decide(decided_by="Reviewer")
        self.assert_violation("decision.status: is empty although other decision fields are filled")


class CorpusRules(RepoCase):
    def test_source_needs_its_candidate(self):
        self.write("corpus/sources", SOURCE)
        self.write("corpus/findings", FINDING)
        self.assert_violation("candidate_id: no candidate record C-W100 exists")

    def test_source_needs_a_finding(self):
        self.write("candidates", self.candidate())
        self.write("corpus/sources", SOURCE)
        self.assert_violation("a source needs at least one finding")

    def test_finding_needs_its_source(self):
        self.write("corpus/findings", FINDING)
        self.assert_violation("source_id: no source record S-W100 exists")

    def test_finding_id_must_match_source(self):
        self.write("candidates", self.candidate())
        self.write("corpus/sources", SOURCE)
        finding = copy.deepcopy(FINDING)
        finding["id"] = "F-W999-01"
        self.write("corpus/findings", finding)
        self.assert_violation("id: must start with 'F-W100-'")

    def test_classification_values_are_fixed(self):
        self.write("candidates", self.candidate())
        self.write("corpus/sources", SOURCE)
        finding = copy.deepcopy(FINDING)
        finding["impact_type"] = "Strain"
        self.write("corpus/findings", finding)
        self.assert_violation("impact_type: 'Strain' is not allowed")


class SchemaChecker(unittest.TestCase):
    def test_unsupported_keyword_is_an_error(self):
        with self.assertRaises(SchemaError):
            check_schema("x", {"type": "string", "maxLength": 3})

    def test_boolean_is_not_an_integer(self):
        self.assertTrue(check_schema(True, {"type": "integer"}))


class CommandLine(RepoCase):
    def run_main(self, root: Path) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = validate.main(["--root", str(root)])
        return code, out.getvalue()

    def test_exit_codes(self):
        self.assertEqual(self.run_main(self.root), (0, ""))
        self.write("candidates", self.candidate(extra="x"))
        code, out = self.run_main(self.root)
        self.assertEqual(code, 1)
        self.assertEqual(out, "candidates/C-W100.json: extra: unknown field\n")
        self.assertEqual(self.run_main(self.root / "missing")[0], 2)


if __name__ == "__main__":
    unittest.main()
