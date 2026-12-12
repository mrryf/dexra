"""Tests for the decision checklist: printing it and copying the ticks into the records."""
import contextlib
import io
import json
import unittest
from unittest import mock

from fixtures import RepoCase  # first: makes the scripts importable

import decisions  # noqa: E402

RUN = "flow1-2026-12-11T0900Z"
EMPTY = {"status": "", "decided_by": "", "decided_on": "", "note": ""}


def quiet(function, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        return function(*args), out.getvalue()


class Checklist(RepoCase):
    def setUp(self):
        super().setUp()
        self.write("candidates", self.candidate())
        second = self.candidate(id="C-W200", openalex_id="W200", doi="10.1234/example.200", title="A [second]\nstudy")
        second["screening"]["facets"] = ["F2", "F4"]
        self.write("candidates", second)
        failed = self.candidate(id="C-W300", openalex_id="W300", doi="10.1234/example.300", recommendation=None)
        failed["screening"]["passed"] = False
        self.write("candidates", failed)

    def decision(self, candidate_id: str) -> dict:
        return json.loads((self.root / "candidates" / f"{candidate_id}.json").read_text(encoding="utf-8"))["decision"]

    def body(self, ticked=(), complete=False) -> str:
        code, text = quiet(decisions.main, ["checklist", "--run-id", RUN, "--root", str(self.root)])
        self.assertEqual(code, 0)
        for candidate_id in ticked:
            text = text.replace(f"- [ ] {candidate_id} ", f"- [x] {candidate_id} ")
        if complete:
            text = text.replace("- [ ] Review complete", "- [x] Review complete")
        # The description as GitHub hands it over: other text around it, Windows line ends.
        return ("## Run\n\n- [x] C-W300 · outside the checklist\n\n" + text + "\n").replace("\n", "\r\n")

    def apply(self, body: str, *, number="8", by="reviewer", on="2026-12-12"):
        path = self.root / "body.md"
        path.write_text(body, encoding="utf-8", newline="")
        return quiet(decisions.main, ["apply", "--body-file", str(path), "--pull-request", number,
                                      "--decided-by", by, "--decided-on", on, "--root", str(self.root)])

    def test_checklist_lists_the_candidates_that_passed_screening(self):
        text = quiet(decisions.main, ["checklist", "--run-id", RUN, "--root", str(self.root)])[1]
        self.assertIn("- [ ] C-W100 · **Consider inclusion** · [Information overload in hybrid meetings]"
                      "(<https://doi.org/10.1234/example.100>) (2026) · search F4<br>Three criteria are met; the lever is unclear.",
                      text)
        self.assertIn("- [ ] C-W200 · **Consider inclusion** · [A \\[second\\] study](", text)
        self.assertIn("(2026) · F2, F4 (search F4)<br>", text)  # the facets the study is about, then the search facet
        self.assertNotIn("C-W300", text)
        self.assertEqual(text.count("- [ ] Review complete"), 1)

        # Ordered by recommendation, whatever the ids; a rejection is one short line without the reason.
        self.write("candidates", self.candidate(
            id="C-W050", openalex_id="W050", doi="10.1234/example.050",
            recommendation={"value": "Recommend rejection", "reason": "The remedy is organisational."}))
        text = quiet(decisions.main, ["checklist", "--run-id", RUN, "--root", str(self.root)])[1]
        self.assertLess(text.index("### Consider inclusion (2)"), text.index("### Recommend rejection (1)"))
        self.assertLess(text.index("C-W200"), text.index("C-W050"))
        self.assertIn("- [ ] C-W050 · **Recommend rejection** · [Information overload in hybrid meetings]"
                      "(<https://doi.org/10.1234/example.100>) (2026) · search F4\n", text)
        self.assertNotIn("The remedy is organisational.", text)

        # A checklist that does not fit into the description of a pull request is refused, not shortened.
        with mock.patch.object(decisions, "LIMIT", 200):
            self.assertEqual(quiet(decisions.main, ["checklist", "--run-id", RUN, "--root", str(self.root)]), (1, ""))

    def test_ticks_become_decisions_only_when_the_review_is_complete(self):
        self.assertEqual(self.apply(self.body(ticked=["C-W100"])), (0, ""))
        self.assertEqual(self.decision("C-W100"), EMPTY)

        code, out = self.apply(self.body(ticked=["C-W100"], complete=True))
        self.assertEqual((code, out), (0, "C-W100\tApproved\nC-W200\tRejected\n"))
        self.assertEqual(self.decision("C-W100"), {
            "status": "Approved", "decided_by": "reviewer", "decided_on": "2026-12-12",
            "note": "Approved in the checklist of pull request #8."})
        self.assertEqual(self.decision("C-W200"), {
            "status": "Rejected", "decided_by": "reviewer", "decided_on": "2026-12-12",
            "note": "Not approved in the checklist of pull request #8."})
        self.assertEqual(self.decision("C-W300"), EMPTY)  # not in the checklist, although ticked outside it
        self.assertEqual([line for line in self.violations() if "decision" in line], [])

        # The same ticks on a later day change nothing; changed ticks do; taking "complete" back empties.
        self.assertEqual(self.apply(self.body(ticked=["C-W100"], complete=True), on="2026-12-13"), (0, ""))
        self.assertEqual(self.apply(self.body(ticked=["C-W100", "C-W200"], complete=True), on="2026-12-13"),
                         (0, "C-W200\tApproved\n"))
        self.assertEqual(self.decision("C-W100")["decided_on"], "2026-12-12")
        self.assertEqual(self.apply(self.body(ticked=["C-W100", "C-W200"])), (0, "C-W100\temptied\nC-W200\temptied\n"))
        self.assertEqual((self.decision("C-W100"), self.decision("C-W200")), (EMPTY, EMPTY))

    def test_a_decision_entered_by_hand_is_kept(self):
        by_hand = {"status": "Hold", "decided_by": "Reviewer", "decided_on": "2026-12-11", "note": "wait for the journal"}
        self.write("candidates", self.candidate(decision=by_hand))
        for complete in (True, False):
            with self.subTest(complete=complete):
                code, out = self.apply(self.body(complete=complete))
                self.assertEqual(code, 0)
                self.assertIn("C-W100\tkept: Hold, entered by hand\n", out)
                self.assertEqual(self.decision("C-W100"), by_hand)

    def test_refused_checklists_write_nothing(self):
        good = self.body(ticked=["C-W100"], complete=True)
        line_200 = next(line for line in good.splitlines() if line.startswith("- [ ] C-W200 "))
        for name, body, kwargs, code in (
            ("candidate twice", good.replace(line_200, line_200.replace("C-W200", "C-W100")), {}, 1),
            ("candidate without record", good.replace("C-W200 ", "C-W999 "), {}, 1),
            ("no line for the end of the review", good.replace("Review complete", "Review done"), {}, 1),
            ("two start lines", good.replace(decisions.START, decisions.START + "\r\n" + decisions.START), {}, 1),
            ("no real date", good, {"on": "12.12.2026"}, 2),
            ("no person", good, {"by": " "}, 2),
            ("no pull request number", good, {"number": "0"}, 2),
        ):
            with self.subTest(name):
                self.assertEqual(self.apply(body, **kwargs), (code, ""))
                self.assertEqual((self.decision("C-W100"), self.decision("C-W200")), (EMPTY, EMPTY))

    def test_a_description_without_checklist_changes_nothing(self):
        self.assertEqual(self.apply("## Run\n\n- [x] C-W100 · ticked, but there is no checklist\n"), (0, ""))
        self.assertEqual(self.decision("C-W100"), EMPTY)


if __name__ == "__main__":
    unittest.main()
