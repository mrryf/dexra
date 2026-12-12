"""Tests for the scripts of Flow 1: the OpenAlex search and the candidate records.

No test calls OpenAlex; the search gets its works from a stand-in.
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import sys
import unittest
from unittest import mock

from fixtures import REPO, GitCase, validate  # first: makes the scripts importable

sys.path.insert(0, str(REPO / ".claude" / "skills" / "dex-research-discovery" / "scripts"))

import candidates  # noqa: E402
import openalex_search  # noqa: E402
import run_manifest  # noqa: E402

NOW = datetime.datetime(2026, 12, 11, 9, 0, tzinfo=datetime.timezone.utc)
RUN = "flow1-2026-12-11T0900Z"
KEY = "test-key-never-real"


def work(number: int, doi=None, abstract=True) -> dict:
    return {
        "id": f"https://openalex.org/W{number}",
        "doi": doi,
        "title": f"Study {number}",
        "publication_year": 2026,
        "publication_date": "2026-12-01",
        "type": "article",
        "language": "en",
        "authorships": [{"author": {"display_name": "A. Example"}}],
        "primary_location": {"source": {"display_name": "Example Journal"}, "landing_page_url": "https://example.org/x"},
        "abstract_inverted_index": {"Meetings": [0], "cause": [1], "overload.": [2]} if abstract else None,
    }


WORKS = [
    work(1, doi="https://doi.org/10.1234/A"),
    work(2, doi="10.1234/a"),          # same DOI in another spelling: duplicate
    work(3, abstract=False),            # no DOI, no abstract
]


def quiet(function, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        return function(*args), out.getvalue()


class Flow1(GitCase):
    def setUp(self):
        super().setUp()
        (self.root / "runs" / f"{RUN}.json").unlink()
        self.commit("no manifest yet")
        self.urls = []

    def search(self, dry_run=False, now=NOW, facet="F4", fail_at=None) -> dict:
        def fetch(url, key):
            self.urls.append(url)
            self.assertEqual(key, KEY)
            if fail_at is not None and len(self.urls) == fail_at:
                raise openalex_search.OpenAlexError("no answer")
            return WORKS

        args = argparse.Namespace(facet=facet, weeks=4, run_id=None, dry_run=dry_run)
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": KEY}):
            # A cloud environment sets the switch; the test must not depend on where it runs.
            os.environ.pop(openalex_search.PROXY_SWITCH, None)
            return openalex_search.run(args, root=self.root, fetch=fetch, now=now)

    def record(self, number: int) -> dict:
        return json.loads((self.root / "candidates" / f"C-W{number}.json").read_text(encoding="utf-8"))

    def result(self, number: int, kind: str, content) -> None:
        folder = self.root / ".work" / RUN
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"C-W{number}.{kind}.json").write_text(json.dumps(content), encoding="utf-8")

    def test_search_writes_candidates_and_the_manifest_follows(self):
        self.assertEqual(self.search(dry_run=True)["written"], [])
        self.assertFalse((self.root / "candidates").exists())

        summary = self.search()
        self.assertEqual((summary["hits"], summary["duplicates"], summary["written"]), (3, 1, ["C-W1", "C-W3"]))

        # The query: three blocks joined by AND, limited to the window, without the key.
        query = self.urls[-1]
        self.assertIn("search.title_and_abstract=%28employee+OR+", query)
        self.assertEqual(query.count("+AND+"), 2)
        self.assertIn("%22information+overload%22", query)
        self.assertIn("from_publication_date%3A2026-11-13%2Cto_publication_date%3A2026-12-11", query)
        self.assertNotIn(KEY, json.dumps(summary))

        # The records: normalised DOI, flags, and never a decision.
        first, third = self.record(1), self.record(3)
        self.assertEqual((first["doi"], first["no_doi"], first["url"]), ("10.1234/a", False, "https://doi.org/10.1234/a"))
        self.assertEqual((third["doi"], third["no_doi"]), (None, True))
        self.assertEqual(third["recommendation"]["value"], "Insufficient information")
        for record in (first, third):
            self.assertEqual(record["decision"], candidates.EMPTY_DECISION)

        # A later search finds nothing new; one under the same run id is refused.
        later = self.search(now=NOW + datetime.timedelta(minutes=5))
        self.assertEqual((later["duplicates"], later["written"]), (3, []))
        with self.assertRaises(openalex_search.CannotStart):
            self.search()

        # The manifest is built from the saved summary, and the repository is valid.
        code, out = quiet(run_manifest.main, ["--search-summary", str(self.root / summary["summary_file"]),
                                              "--ended-at", "2026-12-11T09:20:00Z",
                                              "--base", "main", "--root", str(self.root)])
        self.assertEqual((code, out), (0, f"runs/{RUN}.json\n"))
        manifest = json.loads((self.root / "runs" / f"{RUN}.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["query"], manifest["counts"]["hits"], manifest["counts"]["duplicates"]), (query, 3, 1))
        self.assertEqual(validate.validate(self.root), [])

    def test_run_over_all_facets_writes_each_publication_once(self):
        # A query that fails leaves nothing behind: every facet is fetched before a record is written.
        with self.assertRaises(openalex_search.OpenAlexError):
            self.search(facet="all", fail_at=3)
        self.assertFalse((self.root / "candidates").exists())

        self.urls.clear()
        summary = self.search(facet="all")
        self.assertEqual(len(self.urls), 5)  # one query per facet
        self.assertEqual((summary["facet"], summary["query"], summary["facets"]),
                         (None, None, ["F1", "F2", "F3", "F4", "F5"]))
        self.assertEqual((summary["hits"], summary["duplicates"], summary["written"]), (15, 13, ["C-W1", "C-W3"]))
        self.assertEqual([(s["facet"], s["hits"], s["duplicates"], s["new"]) for s in summary["searches"]],
                         [("F1", 3, 1, 2)] + [(facet, 3, 3, 0) for facet in ("F2", "F3", "F4", "F5")])
        # The record carries the first facet that found it, and that facet's query.
        self.assertEqual((self.record(1)["discovery"]["facet"], self.record(1)["discovery"]["query"]),
                         ("F1", self.urls[0]))

        code, out = quiet(run_manifest.main, ["--search-summary", str(self.root / summary["summary_file"]),
                                              "--ended-at", "2026-12-11T09:20:00Z",
                                              "--base", "main", "--root", str(self.root)])
        self.assertEqual(code, 0)
        manifest = json.loads((self.root / "runs" / f"{RUN}.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["query"], manifest["limits"]["facet"], len(manifest["searches"])), (None, None, 5))
        self.assertEqual(validate.validate(self.root), [])
        self.assertEqual(quiet(candidates.main, ["numbers", "--run-id", RUN, "--root", str(self.root)])[1].splitlines()[:4], [
            "- Facets: F1, F2, F3, F4, F5", "- Published: 2026-11-13 to 2026-12-11",
            "- F1: 3 hits, 1 duplicates, 2 new", "- F2: 3 hits, 3 duplicates, 0 new"])

    def test_key_comes_from_the_environment_or_the_proxy_adds_it(self):
        cases = [
            ({"OPENALEX_API_KEY": KEY}, KEY),
            ({"OPENALEX_KEY_FROM_PROXY": "1"}, None),
            ({"OPENALEX_KEY_FROM_PROXY": "1", "OPENALEX_API_KEY": KEY}, None),  # the switch wins
        ]
        with mock.patch.object(openalex_search, "KEY_FILE", self.root / "no-key-file"):
            for environment, key in cases:
                with self.subTest(environment=sorted(environment)), mock.patch.dict(os.environ, environment, clear=True):
                    self.assertEqual(openalex_search.read_key(), key)
            # Neither a key nor the switch: the search does not start.
            with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(openalex_search.CannotStart):
                openalex_search.read_key()

        # Without a key the script sends no header of its own; the proxy adds it.
        self.assertEqual(openalex_search.request_headers(KEY)["Authorization"], f"Bearer {KEY}")
        self.assertNotIn("Authorization", openalex_search.request_headers(None))

    def test_results_of_the_subagents_are_applied_without_touching_the_decision(self):
        self.search()
        code, out = quiet(candidates.main, ["work-files", "--run-id", RUN, "--root", str(self.root)])
        self.assertEqual(out, f"C-W1\t.work/{RUN}/C-W1.txt\n")
        self.assertIn("Meetings cause overload.", (self.root / ".work" / RUN / "C-W1.txt").read_text(encoding="utf-8"))

        # The reviewer has decided in the meantime; a result file tries to overrule both.
        decided = self.record(1)
        decided["decision"] = {"status": "Hold", "decided_by": "Reviewer", "decided_on": "2026-12-12", "note": "wait"}
        candidates.save(self.root / "candidates" / "C-W1.json", decided)
        self.result(1, "screening", {
            "criteria": {"work_context": "met", "facet": "met", "impact": "met", "digital_lever": "unclear"},
            "facets": ["F4", "F2", "F4"], "exclusion_signals": [], "passed": False,
            "decision": {"status": "Approved", "decided_by": "Agent", "decided_on": "2026-12-12", "note": ""}})
        self.result(1, "recommendation", {"value": "Consider inclusion", "reason": "The lever is unclear."})

        code, out = quiet(candidates.main, ["apply", "--run-id", RUN, "--root", str(self.root)])
        self.assertEqual((code, out), (0, "C-W1\tscreening\nC-W1\trecommendation\n"))
        record = self.record(1)
        self.assertTrue(record["screening"]["passed"])  # worked out by the script, not taken from the file
        self.assertEqual(record["screening"]["facets"], ["F2", "F4"])
        self.assertEqual(record["recommendation"]["value"], "Consider inclusion")
        self.assertEqual(record["decision"], decided["decision"])
        self.assertIn("| [C-W1](candidates/C-W1.json) | Study 1 | 2026 | Consider inclusion |",
                      quiet(candidates.main, ["queue", "--run-id", RUN, "--root", str(self.root)])[1])

        # The numbers for the pull request come from the manifest and the records, not from counting by hand.
        self.assertEqual(quiet(candidates.main, ["numbers", "--run-id", RUN, "--root", str(self.root)])[0], 2)  # no manifest yet
        quiet(run_manifest.main, ["--search-summary", str(self.root / ".work" / RUN / "search.json"),
                                  "--ended-at", "2026-12-11T09:20:00Z", "--base", "main", "--root", str(self.root)])
        self.assertEqual(quiet(candidates.main, ["numbers", "--run-id", RUN, "--root", str(self.root)])[1].splitlines(), [
            "- Facet: F4", "- Published: 2026-11-13 to 2026-12-11", "- Hits: 3", "- Duplicates: 1", "- Candidates: 2",
            "- Without DOI: 1", "- Without abstract: 1", "- Screened: 1", "- Passed screening: 1",
            "- Recommend inclusion: 0", "- Consider inclusion: 1", "- Recommend rejection: 0"])

        quiet(candidates.main, ["clean", "--run-id", RUN, "--root", str(self.root)])
        self.assertFalse((self.root / ".work" / RUN).exists())

    def test_refused_results(self):
        self.search()
        failing = {"criteria": {"work_context": "not_met", "facet": "met", "impact": "met", "digital_lever": "met"},
                   "facets": ["F4"], "exclusion_signals": []}
        for name, number, kind, content, fragment in (
            ("verdict outside the list", 1, "screening",
             dict(failing, criteria=dict(failing["criteria"], impact="yes")), "'yes' is not allowed"),
            ("no facets named", 1, "screening",
             {"criteria": failing["criteria"], "exclusion_signals": []}, "facets"),
            ("facet criterion met without a facet", 1, "screening", dict(failing, facets=[]), "at least one facet"),
            ("facet criterion not met with a facet", 1, "screening",
             dict(failing, criteria=dict(failing["criteria"], facet="not_met")), "no facet can be named"),
            ("not an object", 1, "screening", ["met"], "must be a JSON object"),
            ("screening of a hit without abstract", 3, "screening", failing, "a hit without abstract is not screened"),
            ("recommendation before screening", 1, "recommendation",
             {"value": "Recommend inclusion", "reason": "x"}, "only a hit that passed screening"),
        ):
            with self.subTest(name):
                self.result(number, kind, content)
                applied, refused = candidates.apply_results(self.root, RUN)
                (self.root / ".work" / RUN / f"C-W{number}.{kind}.json").unlink()
                self.assertEqual(applied, [])
                self.assertTrue(any(fragment in line for line in refused), refused)

        # A hit that fails screening gets no recommendation.
        self.result(1, "screening", failing)
        self.result(1, "recommendation", {"value": "Recommend inclusion", "reason": "x"})
        applied, refused = candidates.apply_results(self.root, RUN)
        self.assertEqual(applied, ["C-W1\tscreening"])
        self.assertFalse(self.record(1)["screening"]["passed"])
        self.assertIsNone(self.record(1)["recommendation"])


if __name__ == "__main__":
    unittest.main()
