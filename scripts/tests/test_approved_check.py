"""Tests for the Approved check and the run manifest.

Both read from a Git repository, so each test builds a small one: the branch
"main" stands for the base branch that holds the merged decisions, and the
branch "work" for the branch of a run.
"""
import contextlib
import copy
import io
import json
import subprocess
import unittest

from fixtures import FINDING, SOURCE, RepoCase, validate  # first: makes the scripts importable

import approved_check  # noqa: E402
import run_manifest  # noqa: E402

APPROVED = {"status": "Approved", "decided_by": "Reviewer", "decided_on": "2026-12-12", "note": ""}
UNDECIDED = {"status": "", "decided_by": "", "decided_on": "", "note": ""}


def quiet(function, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = function(*args)
    return code, out.getvalue()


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

    def main_holds(self, decision: dict) -> None:
        """Put a candidate with this decision on main, then open the branch of a run."""
        self.write("candidates", self.candidate(decision=decision))
        self.commit("candidate with decision")
        self.git("checkout", "-q", "-b", "work")

    def integrate(self, **source_changes) -> None:
        self.write("corpus/sources", dict(copy.deepcopy(SOURCE), **source_changes))
        self.write("corpus/findings", FINDING)

    def check(self, *extra: str):
        return quiet(approved_check.main, ["--root", str(self.root), "--base", "main", *extra])

    def assert_refused(self, fragment: str):
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn(fragment, out)


class ApprovedCheck(GitCase):
    def test_approved_on_main_passes(self):
        self.main_holds(APPROVED)
        self.integrate()
        self.assertEqual(self.check(), (0, ""))
        self.assertEqual(validate.validate(self.root), [])

    def test_integration_without_approved_is_refused(self):
        for name, decision, fragment in (
            ("no decision", UNDECIDED, "C-W100 is not Approved on main (status there: empty)"),
            ("hold", dict(APPROVED, status="Hold", note="reason"), "status there: Hold"),
            ("rejected", dict(APPROVED, status="Rejected", note="reason"), "status there: Rejected"),
            ("approval without person", dict(APPROVED, decided_by=""), "names no person"),
            ("approval without date", dict(APPROVED, decided_on=""), "has no real date"),
        ):
            with self.subTest(name):
                self.setUp()
                self.main_holds(decision)
                self.integrate()
                self.assert_refused(fragment)

    def test_approval_written_by_the_run_itself_is_refused(self):
        # main still holds an empty decision; the run enters the approval on its branch.
        self.main_holds(UNDECIDED)
        self.write("candidates", self.candidate(decision=APPROVED))
        self.integrate()
        self.commit("run approves its own candidate")
        self.assert_refused("C-W100 is not Approved on main")

    def test_decision_changed_together_with_the_integration_is_refused(self):
        self.main_holds(APPROVED)
        self.write("candidates", self.candidate(decision=dict(APPROVED, note="changed by the run")))
        self.integrate()
        self.assert_refused("the decision of C-W100 differs from main")

    def test_source_must_carry_the_approval_of_main(self):
        self.main_holds(APPROVED)
        self.integrate(approved_by="Someone else")
        self.assert_refused("approved_by and approved_on must equal the decision")

    def test_single_candidate_and_missing_base_branch(self):
        self.main_holds(APPROVED)
        self.assertEqual(self.check("--candidate", "C-W100"), (0, ""))
        self.assertEqual(self.check("--candidate", "C-W999")[0], 1)   # not on main
        self.assertEqual(self.check("--candidate", "../../x")[0], 1)  # not an id
        self.assertEqual(quiet(approved_check.main, ["--root", str(self.root), "--base", "no-such-branch"])[0], 2)


class RunManifest(GitCase):
    ARGS = ["--run-id", "flow1-2026-12-11T0900Z", "--started-at", "2026-12-11T09:00:00Z",
            "--ended-at", "2026-12-11T09:20:00Z", "--facet", "F4",
            "--published-from", "2026-11-13", "--published-to", "2026-12-11",
            "--query", "https://api.openalex.org/works?filter=example",
            "--hits", "3", "--duplicates", "1", "--base", "main"]

    def setUp(self):
        super().setUp()
        self.manifest_path = self.root / "runs" / "flow1-2026-12-11T0900Z.json"
        self.manifest_path.unlink()

    def write_manifest(self, args):
        return quiet(run_manifest.main, [*args, "--root", str(self.root)])

    def test_manifest_of_a_flow1_run(self):
        start = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "-b", "work")
        self.write("candidates", self.candidate())
        self.write("candidates", self.candidate(
            id="C-W200", openalex_id="W200", doi=None, no_doi=True, abstract_inverted_index=None,
            screening=None, recommendation={"value": "Insufficient information", "reason": "No abstract."}))
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "screener.md").write_text(
            "---\nname: screener\ndescription: Screens one hit.\ntools: Read\n"
            "model: example-model\neffort: medium\n---\n\nBody.\n", encoding="utf-8")

        self.assertEqual(self.write_manifest(self.ARGS), (0, "runs/flow1-2026-12-11T0900Z.json\n"))
        first = self.manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(first)
        self.assertEqual(manifest["scope_version"], "0.1")
        self.assertEqual(manifest["start_commit"], start)
        self.assertEqual(manifest["record_ids"], ["C-W100", "C-W200"])
        self.assertEqual(manifest["counts"], {
            "hits": 3, "duplicates": 1, "candidates": 2, "without_doi": 1,
            "without_abstract": 1, "screened": 1, "passed_screening": 1,
            "sources": 0, "findings": 0})
        self.assertEqual(manifest["models"], [{"subagent": "screener", "model": "example-model", "effort": "medium"}])
        self.assertEqual(validate.validate(self.root), [])

        self.write_manifest(self.ARGS)  # a second run writes the same file
        self.assertEqual(self.manifest_path.read_text(encoding="utf-8"), first)

    def test_query_with_key_is_refused_and_nothing_is_written(self):
        args = list(self.ARGS)
        args[args.index("--query") + 1] = "https://api.openalex.org/works?filter=x&api_key=SECRET"
        self.assertEqual(self.write_manifest(args)[0], 1)
        self.assertFalse(self.manifest_path.exists())


if __name__ == "__main__":
    unittest.main()
