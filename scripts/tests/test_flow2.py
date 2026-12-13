"""Tests for the integration script of Flow 2.

Each test builds a small Git repository: the branch "main" holds the merged
decisions, the branch "work" is the branch of the run.
"""
import contextlib
import datetime
import io
import json
import sys
import unittest
import urllib.error

from fixtures import REPO, GitCase, validate  # first: makes the scripts importable

sys.path.insert(0, str(REPO / ".claude" / "skills" / "dex-corpus-integration" / "scripts"))

import approved_check  # noqa: E402
import fulltext  # noqa: E402
import integrate  # noqa: E402
import quote_check  # noqa: E402
import run_manifest  # noqa: E402

NOW = datetime.datetime(2026, 12, 13, 9, 0, tzinfo=datetime.timezone.utc)
RUN = "flow2-2026-12-13T0900Z"
APPROVED = {"status": "Approved", "decided_by": "Reviewer", "decided_on": "2026-12-12", "note": ""}
UNDECIDED = {"status": "", "decided_by": "", "decided_on": "", "note": ""}
ABSTRACT = {"Frequent": [0], "virtual": [1], "meetings": [2], "were": [3], "linked": [4],
            "to": [5], "higher": [6], "exhaustion": [7], "among": [8], "employees.": [9]}
FINDING = {
    "research_question": None,
    "claim": "Frequent virtual meetings go along with higher exhaustion.",
    "method": None, "sample": None, "region": None, "context": None,
    "facet": "F4", "impact_type": "Belastung", "lever_type": "Informationsfluss",
    "direction": "more meetings, more exhaustion", "limitations": None, "agent_note": None,
    "quote": "virtual meetings were linked to higher exhaustion", "section": None,
}
RESULT = ("Frequent virtual meetings were linked to higher exhaustion among employees. "
          "The link held after the controls were added.")


def tei(*sections, filler: int = 1000) -> bytes:
    """A TEI XML file as OpenAlex delivers it: (number, heading, paragraph) per section, plus filler text."""
    body = "".join(f'<div><head n="{number}">{heading}</head><p>{text}</p><p>{"word " * filler}</p></div>'
                   for number, heading, text in sections)
    return (f'<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body>{body}</body>'
            "<back><div><p>References are not part of the text.</p></div></back></text></TEI>").encode()


def openalex(files: dict):
    """Stands in for OpenAlex. files maps a work id to its TEI XML file, to the error the download
    raises, or to a list of such answers, one per try."""
    def get(url: str) -> bytes:
        if url.startswith(fulltext.API):
            works = url.split("openalex_id:")[1].split("&")[0].split("|")
            return json.dumps({"results": [{
                "id": f"https://openalex.org/{work}",
                "has_content": {"grobid_xml": work in files},
                "content_urls": {"grobid_xml": f"https://content.openalex.org/works/{work}.grobid-xml"
                                 if work in files else None},
            } for work in works]}).encode()
        answer = files[url.rsplit("/", 1)[1].split(".")[0]]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    return get
AGREES = {"result": "agrees", "note": None}
DISPUTED = {"result": "disputed", "note": "The abstract does not name a region."}


class Flow2(GitCase):
    def setUp(self):
        super().setUp()
        (self.root / "runs" / f"{RUN}.json").unlink()
        self.commit("no manifest of this run yet")
        self.get = openalex({})  # OpenAlex holds no full text, unless a test says otherwise
        self.waits = []

    def main_holds(self, decision: dict) -> None:
        self.write("candidates", self.candidate(decision=decision, abstract_inverted_index=ABSTRACT))
        self.commit("candidate with decision")
        self.git("checkout", "-q", "-b", "work")

    def run_script(self, *args: str):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = integrate.main([*args, "--base", "main"], root=self.root, now=NOW,
                                  get=self.get, wait=self.waits.append)
        return code, out.getvalue(), err.getvalue()

    def work_file(self, name: str, content) -> None:
        folder = self.root / ".work" / RUN
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(content), encoding="utf-8")

    def corpus_files(self) -> list[str]:
        return sorted(path.relative_to(self.root).as_posix() for path in (self.root / "corpus").rglob("*.json"))

    def test_approved_candidate_becomes_source_and_findings(self):
        self.main_holds(APPROVED)
        code, out, _ = self.run_script("start")
        summary = json.loads(out)
        self.assertEqual((code, summary["run_id"], summary["candidates"]), (0, RUN, ["C-W100"]))
        self.assertIn("virtual meetings were linked", (self.root / ".work" / RUN / "C-W100.txt").read_text(encoding="utf-8"))

        self.work_file("C-W100.findings.json", {"findings": [FINDING, dict(FINDING, region="Europe")]})
        self.work_file("C-W100.crosscheck-01.json", AGREES)
        self.work_file("C-W100.crosscheck-02.json", DISPUTED)
        self.assertEqual(self.run_script("check-findings", "--run-id", RUN)[:2], (0, "C-W100\t2 finding(s)\n"))
        code, out, _ = self.run_script("write", "--run-id", RUN)
        self.assertEqual(code, 0)
        self.assertEqual(self.corpus_files(), ["corpus/findings/F-W100-01.json", "corpus/findings/F-W100-02.json",
                                               "corpus/sources/S-W100.json"])

        source = json.loads((self.root / "corpus/sources/S-W100.json").read_text(encoding="utf-8"))
        second = json.loads((self.root / "corpus/findings/F-W100-02.json").read_text(encoding="utf-8"))
        self.assertEqual((source["approved_by"], source["approved_on"]), ("Reviewer", "2026-12-12"))
        self.assertEqual((second["source_id"], second["cross_check"]), ("S-W100", DISPUTED))  # disputed, still written

        # The manifest follows from the saved summary, and all checks hold.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_manifest.main(["--summary", str(self.root / summary["summary_file"]),
                                                "--ended-at", "2026-12-13T09:30:00Z",
                                                "--base", "main", "--root", str(self.root)]), 0)
        manifest = json.loads((self.root / "runs" / f"{RUN}.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["counts"]["sources"], manifest["counts"]["findings"]), (1, 2))
        self.assertEqual(validate.validate(self.root), [])
        self.assertEqual(quote_check.check(self.root), [])
        self.assertEqual(approved_check.check_sources(self.root, "main"), [])

        # The candidate is in the corpus now, so a new start leaves it alone.
        self.assertEqual(json.loads(self.run_script("start")[1])["candidates"], [])

    def test_a_publication_is_integrated_once(self):
        self.write("candidates", self.candidate(decision=APPROVED, abstract_inverted_index=ABSTRACT))
        self.write("candidates", self.candidate(id="C-W200", openalex_id="W200", doi="10.1234/example.200",
                                                decision=APPROVED, abstract_inverted_index=ABSTRACT))
        self.commit("one publication, approved under two ids")
        self.git("checkout", "-q", "-b", "work")
        code, out, err = self.run_script("start")
        self.assertEqual((code, json.loads(out)["candidates"]), (1, ["C-W100"]))
        self.assertIn("C-W200: is the same publication as C-W100", err)
        # Chosen by name, the other copy is taken.
        self.assertEqual(json.loads(self.run_script("start", "--candidate", "C-W200")[1])["candidates"], ["C-W200"])

    def test_candidate_without_approval_on_main_is_not_integrated(self):
        for name, on_main, on_branch in (
            ("no decision", UNDECIDED, None),
            ("approval entered on the branch of the run", UNDECIDED, APPROVED),
            ("hold", dict(APPROVED, status="Hold", note="wait"), None),
        ):
            with self.subTest(name):
                self.setUp()
                self.main_holds(on_main)
                if on_branch:
                    self.write("candidates", self.candidate(decision=on_branch, abstract_inverted_index=ABSTRACT))
                    self.commit("the run approves its own candidate")
                self.assertEqual(json.loads(self.run_script("start")[1])["candidates"], [])

                # Even with a hand-made start file and complete findings, write refuses.
                self.work_file("start.json", {"run_id": RUN, "started_at": "2026-12-13T09:00:00Z",
                                              "base": "main", "candidates": ["C-W100"]})
                self.work_file("C-W100.findings.json", {"findings": [FINDING]})
                self.work_file("C-W100.crosscheck-01.json", AGREES)
                code, out, err = self.run_script("write", "--run-id", RUN)
                self.assertEqual((code, out.strip()), (1, ""))
                self.assertIn("C-W100: refused", err)
                self.assertEqual(self.corpus_files(), [])

    def test_refused_findings(self):
        self.main_holds(APPROVED)
        self.run_script("start")
        for name, findings, cross_check, fragment in (
            ("quote not in the abstract", [dict(FINDING, quote="virtual meetings were linked to lower exhaustion")],
             AGREES, "quote does not occur word for word"),
            ("classification value outside the list", [dict(FINDING, impact_type="Strain")], AGREES, "'Strain' is not allowed"),
            ("section named for a finding from the abstract", [dict(FINDING, section="Results")], AGREES, "section must be null"),
            ("no finding", [], AGREES, "needs at least 1"),
            ("Cross-Check missing", [FINDING], None, "every finding needs its Cross-Check"),
            ("disputed without reason", [FINDING], {"result": "disputed", "note": None}, "a disputed finding needs the reason"),
        ):
            with self.subTest(name):
                self.work_file("C-W100.findings.json", {"findings": findings})
                path = self.root / ".work" / RUN / "C-W100.crosscheck-01.json"
                path.unlink(missing_ok=True)
                if cross_check:
                    self.work_file(path.name, cross_check)
                code, out, err = self.run_script("write", "--run-id", RUN)
                self.assertEqual(code, 1)
                self.assertIn(fragment, err)
                self.assertEqual(self.corpus_files(), [])

    def test_findings_from_the_full_text(self):
        self.main_holds(APPROVED)
        self.get = openalex({"W100": tei(("3", "Results", RESULT),
                                         ("4", "Discussion", "This paragraph speaks about something else entirely."))})
        code, out, _ = self.run_script("start")
        summary = json.loads(out)
        self.assertEqual((code, summary["texts"]),
                         (0, [{"candidate_id": "C-W100", "basis": "full_text", "reason": None}]))
        text = (self.root / ".work" / RUN / "C-W100.txt").read_text(encoding="utf-8")
        self.assertIn("Full text:\n\n## 3 Results\n\nFrequent virtual meetings", text)
        self.assertNotIn("References", text)

        from_text = dict(FINDING, quote="The link held after the controls were added.", section="3 Results")
        self.work_file("C-W100.crosscheck-01.json", AGREES)
        for name, changes, fragment in (
            ("section is not a heading of the text", {"section": "Results"}, "section is not a heading"),
            ("no section", {"section": None}, "section is not a heading"),
            ("quote stands under another section", {"quote": "This paragraph speaks about something else entirely."},
             "in one paragraph under the section named"),
        ):
            with self.subTest(name):
                self.work_file("C-W100.findings.json", {"findings": [dict(from_text, **changes)]})
                code, _, err = self.run_script("write", "--run-id", RUN)
                self.assertEqual(code, 1)
                self.assertIn(fragment, err)
                self.assertEqual(self.corpus_files(), [])

        self.work_file("C-W100.findings.json", {"findings": [from_text]})
        self.assertEqual(self.run_script("check-findings", "--run-id", RUN)[0], 0)
        self.assertEqual(self.run_script("write", "--run-id", RUN)[0], 0)
        finding = json.loads((self.root / "corpus/findings/F-W100-01.json").read_text(encoding="utf-8"))
        self.assertEqual((finding["basis"], finding["section"]), ("full_text", "3 Results"))

        # The manifest names the basis. The quote is not in the abstract, and the checks still hold.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_manifest.main(["--summary", str(self.root / summary["summary_file"]),
                                                "--ended-at", "2026-12-13T09:30:00Z",
                                                "--base", "main", "--root", str(self.root)]), 0)
        manifest = json.loads((self.root / "runs" / f"{RUN}.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["texts"], summary["texts"])
        self.assertEqual(validate.validate(self.root), [])
        self.assertEqual(quote_check.check(self.root), [])

    def test_abstract_is_taken_when_no_full_text_can_be_used(self):
        for name, files, fragment in (
            ("OpenAlex holds no file", {}, "holds no full text"),
            ("the file cannot be fetched", {"W100": OSError("connection cut")}, "could not be fetched"),
            ("the file is another publication", {"W100": tei(("1", "Introduction", "Granules float for many hours."))},
             "not the text of this publication: 0 of 1"),
            ("the file has too little text", {"W100": tei(("3", "Results", RESULT), filler=10)},
             "too little text under headings"),
            ("the file is not XML", {"W100": b"<html>not found"}, "not readable XML"),
        ):
            with self.subTest(name):
                self.setUp()
                self.main_holds(APPROVED)
                self.get = openalex(files)
                code, out, err = self.run_script("start")
                entry = json.loads(out)["texts"][0]
                self.assertEqual((code, entry["basis"]), (0, "abstract"))
                self.assertIn(fragment, entry["reason"])
                self.assertIn(fragment, err)
                text = (self.root / ".work" / RUN / "C-W100.txt").read_text(encoding="utf-8")
                self.assertIn("Abstract:\nFrequent virtual meetings", text)

    def test_refused_download_is_tried_again(self):
        def refusal(wait: str):
            return urllib.error.HTTPError("https://content.openalex.org/", 429, "Too Many Requests",
                                          {"Retry-After": wait}, None)
        good = tei(("3", "Results", RESULT))
        for name, answers, basis, waits in (
            ("refused once", [refusal("15"), good], "full_text", [15]),
            ("a long wait is cut to five minutes", [refusal("900"), good], "full_text", [300]),
            ("refused every time", [refusal("15") for _ in range(4)], "abstract", [15, 15, 15]),
        ):
            with self.subTest(name):
                self.setUp()
                self.main_holds(APPROVED)
                self.get = openalex({"W100": answers})
                entry = json.loads(self.run_script("start")[1])["texts"][0]
                self.assertEqual((entry["basis"], self.waits), (basis, waits))
                if basis == "abstract":
                    self.assertIn("HTTP 429, also after 3 more tries", entry["reason"])


if __name__ == "__main__":
    unittest.main()
