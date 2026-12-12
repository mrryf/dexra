"""Tests for scripts/validate.py.

Run from the repository root:
    python3 -m unittest discover -s scripts/tests -v
"""
import contextlib
import copy
import io
import unittest

from fixtures import CANDIDATE, FINDING, REPO, RUN, SOURCE, RepoCase, validate
from dexra_records import SchemaError, check_schema

APPROVED = {"status": "Approved", "decided_by": "Reviewer", "decided_on": "2026-12-12", "note": ""}


def screening(passed=True, signals=(), **verdicts) -> dict:
    result = copy.deepcopy(CANDIDATE["screening"])
    result["criteria"].update(verdicts)
    result["exclusion_signals"] = list(signals)
    result["passed"] = passed
    return result


class Accepted(RepoCase):
    def test_real_repository(self):
        self.assertEqual(validate.validate(REPO), [])

    def test_candidate_source_and_finding(self):
        self.write("candidates", self.candidate(decision=APPROVED))
        self.write("corpus/sources", SOURCE)
        self.write("corpus/findings", FINDING)
        self.assertEqual(self.violations(), [])

    def test_hit_without_abstract_and_hit_that_fails_screening(self):
        self.write("candidates", self.candidate(
            doi=None, no_doi=True, abstract_inverted_index=None, screening=None,
            recommendation={"value": "Insufficient information", "reason": "The work has no abstract."}))
        self.write("candidates", self.candidate(
            id="C-W200", openalex_id="W200", doi="10.1234/example.200",
            screening=screening(passed=False, work_context="not_met"), recommendation=None))
        self.assertEqual(self.violations(), [])


class Refused(RepoCase):
    def refused(self, cases):
        """cases: (what is wrong, folder, record, text the violation must contain)."""
        for name, folder, record, fragment in cases:
            with self.subTest(name):
                path = self.write(folder, record)
                found = self.violations()
                path.unlink()
                self.assertTrue(any(fragment in line for line in found),
                                f"expected a violation containing {fragment!r}, got {found}")

    def test_candidates(self):
        without_title = self.candidate()
        del without_title["title"]
        self.refused([
            ("missing field", "candidates", without_title, "title: required field is missing"),
            ("unknown field", "candidates", self.candidate(extra="x"), "extra: unknown field"),
            ("abstract as plain text", "candidates",
             self.candidate(abstract_inverted_index="Meetings cause overload."),
             "abstract_inverted_index: must be object or null"),
            ("no_doi flag", "candidates", self.candidate(doi=None), "no_doi: must be true exactly when doi is null"),
            ("passed although a criterion is not met", "candidates",
             self.candidate(screening=screening(impact="not_met")), "screening.passed: must be true exactly when"),
            ("passed although an exclusion signal is named", "candidates",
             self.candidate(screening=screening(signals=["digital_as_treatment"])),
             "screening.passed: must be true exactly when"),
            ("facets that do not fit the facet criterion", "candidates",
             self.candidate(screening=dict(screening(), facets=[])), "screening.facets: the facet criterion is 'met'"),
            ("recommendation after failed screening", "candidates",
             self.candidate(screening=screening(passed=False, impact="not_met")),
             "recommendation: a hit that fails screening gets none"),
            ("screening without abstract", "candidates", self.candidate(abstract_inverted_index=None),
             "screening: a hit without abstract is not screened"),
        ])

    def test_decisions(self):
        def decided(**fields):
            return self.candidate(decision=dict(APPROVED, **fields))

        self.refused([
            ("unknown status", "candidates", decided(status="Approve"),
             "decision.status: 'Approve' is not allowed; allowed values: '', 'Approved', 'Rejected', 'Hold'"),
            ("no person", "candidates", decided(decided_by=""), "decision.decided_by: is required"),
            ("no real date", "candidates", decided(decided_on="12.12.2026"), "decision.decided_on: is required as a real date"),
            ("rejection without reason", "candidates", decided(status="Rejected"), "decision.note: a rejection needs its reason"),
            ("hold without missing information", "candidates", decided(status="Hold"),
             "decision.note: a hold needs the missing information"),
            ("half-filled", "candidates", decided(status=""), "decision.status: is empty although other decision fields are filled"),
        ])

    def test_corpus_records(self):
        wrong_value = dict(FINDING, impact_type="Strain")
        self.refused([
            ("source without candidate", "corpus/sources", SOURCE, "candidate_id: no candidate record C-W100 exists"),
            ("source without finding", "corpus/sources", SOURCE, "a source needs at least one finding"),
            ("finding without source", "corpus/findings", FINDING, "source_id: no source record S-W100 exists"),
            ("classification value outside the list", "corpus/findings", wrong_value, "impact_type: 'Strain' is not allowed"),
        ])

    def test_runs(self):
        other_run = self.candidate()
        other_run["discovery"]["run_id"] = "flow1-2026-01-01T0000Z"
        self.refused([
            ("record points to a missing run", "candidates", other_run,
             "discovery.run_id: no run manifest runs/flow1-2026-01-01T0000Z.json exists"),
            ("key in the query", "runs", dict(RUN, query="https://api.openalex.org/works?api_key=SECRET"),
             "query: must be recorded without the API key"),
            ("end before start", "runs", dict(RUN, ended_at="2026-12-11T08:00:00Z"), "ended_at: lies before started_at"),
            ("flow1 run without query, facet or searches", "runs", dict(RUN, query=None),
             "a flow1 run records its query and its facet, or one search per facet"),
            ("searches next to a single query", "runs",
             dict(RUN, searches=[{"facet": "F1", "query": "https://api.openalex.org/works?filter=x",
                                  "hits": 1, "duplicates": 0, "new": 1}]),
             "a run with searches records no single query and no single facet"),
        ])

    def test_broken_json_and_wrong_file_name(self):
        folder = self.root / "candidates"
        folder.mkdir()
        (folder / "C-W100.json").write_text('{"id": "C-W100",\n "title": }', encoding="utf-8")
        self.assert_violation("not valid JSON (line 2")
        self.write("candidates", self.candidate(), name="other.json")
        self.assert_violation("file name must be C-W100.json")


class Tools(RepoCase):
    def test_schema_with_unsupported_keyword_is_an_error(self):
        with self.assertRaises(SchemaError):
            check_schema("x", {"type": "string", "maxLength": 3})

    def test_exit_codes(self):
        def run(root):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                return validate.main(["--root", str(root)]), out.getvalue()

        self.assertEqual(run(self.root), (0, ""))
        self.write("candidates", self.candidate(extra="x"))
        self.assertEqual(run(self.root), (1, "candidates/C-W100.json: extra: unknown field\n"))
        self.assertEqual(run(self.root / "missing")[0], 2)


if __name__ == "__main__":
    unittest.main()
