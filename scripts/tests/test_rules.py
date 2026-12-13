"""Tests for deduplication, abstract rebuilding and the quote check."""
import contextlib
import copy
import io
import unittest

from fixtures import FINDING, SOURCE, RepoCase  # first: makes the scripts importable

import abstract  # noqa: E402
import dedup  # noqa: E402
import quote_check  # noqa: E402
from dexra_records import normalise_doi, rebuild_abstract  # noqa: E402

ABSTRACT = {"Frequent": [0], "virtual": [1], "meetings": [2], "were": [3], "linked": [4],
            "to": [5], "higher": [6], "exhaustion": [7], "among": [8], "employees.": [9]}


def quiet(function, *args):
    """Call a command-line main without its output; return (exit code, stdout)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = function(*args)
    return code, out.getvalue()


class Deduplication(RepoCase):
    def test_doi_normalisation(self):
        for raw in ("10.1234/Example.100", "https://doi.org/10.1234/EXAMPLE.100",
                    "http://dx.doi.org/10.1234/example.100", "doi:10.1234/example.100",
                    "  10.1234/example.100  "):
            self.assertEqual(normalise_doi(raw), "10.1234/example.100", raw)
        for raw in (None, "", "not a doi", "https://example.org/paper"):
            self.assertIsNone(normalise_doi(raw), raw)

    def test_fresh_hits(self):
        hits = [
            {"openalex_id": "W1", "doi": "10.1/a"},
            {"openalex_id": "W2", "doi": "10.1/a"},   # same DOI within the run
            {"openalex_id": "W3", "doi": "10.1/old"},  # DOI of an existing record
            {"openalex_id": "W9", "doi": None},        # work that is already a record
            {"openalex_id": "W4", "doi": None},        # no DOI: kept
            {"openalex_id": "W5", "doi": None},        # no DOI: kept, not merged with W4
        ]
        kept, duplicates = dedup.deduplicate(hits, {"10.1/old"}, {"W9"})
        self.assertEqual([hit["openalex_id"] for hit in kept], ["W1", "W4", "W5"])
        self.assertEqual([hit["openalex_id"] for hit in duplicates], ["W2", "W3", "W9"])

    def test_same_title_and_authors(self):
        first = {"openalex_id": "W1", "doi": "10.1/preprint", "title": "The Calibration Paradox: A Study of Users",
                 "authors": ["Khanh-Duy Phan", "Bao Quoc Truong-Dinh"]}
        hits = [
            first,
            dict(first, openalex_id="W2", doi="10.1/article", title="The calibration paradox – a study of users",
                 authors=["Bao Quoc Truong-Dinh", "Phan Khanh Duy"]),          # one publication, second DOI
            dict(first, openalex_id="W3", doi="10.1/other", authors=["C. Else"]),  # same title, other authors: kept
            dict(first, openalex_id="W4", doi="10.1/short", title="Editorial"),    # too short to compare: kept
            dict(first, openalex_id="W5", doi="10.1/second", title="Information Overload in Hybrid Meetings",
                 authors=["B. Example", "A. Example"]),                            # an existing record
        ]
        self.write("candidates", self.candidate())
        kept, duplicates = dedup.deduplicate(hits, *dedup.known(self.root))
        self.assertEqual([hit["openalex_id"] for hit in kept], ["W1", "W3", "W4"])
        self.assertEqual([hit["openalex_id"] for hit in duplicates], ["W2", "W5"])

    def test_check_of_the_records(self):
        self.write("candidates", self.candidate(doi=None, no_doi=True))
        self.write("candidates", self.candidate(id="C-W200", openalex_id="W200", doi=None, no_doi=True))
        self.assertEqual(quiet(dedup.main, ["check", "--root", str(self.root)]), (0, ""))

        self.write("candidates", self.candidate())
        self.write("candidates", self.candidate(id="C-W200", openalex_id="W200"))
        code, out = quiet(dedup.main, ["check", "--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("duplicate DOI 10.1234/example.100 in candidate records", out)

        # The same title and authors under two DOIs: refused for sources, not checked for candidates.
        self.write("candidates", self.candidate(id="C-W200", openalex_id="W200", doi="10.1234/example.200"))
        self.assertEqual(quiet(dedup.main, ["check", "--root", str(self.root)]), (0, ""))
        self.write("corpus/sources", copy.deepcopy(SOURCE))
        self.write("corpus/sources", dict(copy.deepcopy(SOURCE), id="S-W200", openalex_id="W200",
                                          candidate_id="C-W200", doi="10.1234/example.200"))
        code, out = quiet(dedup.main, ["check", "--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("same title and authors in source records", out)


class Abstracts(RepoCase):
    def test_rebuild(self):
        index = {"the": [0, 3], "meeting": [1], "ended": [2], "day.": [4]}
        self.assertEqual(rebuild_abstract(index), "the meeting ended the day.")
        self.assertEqual(rebuild_abstract(None), "")

        path = self.write("candidates", self.candidate())
        self.assertEqual(quiet(abstract.main, [str(path)]), (0, "Meetings cause overload.\n"))
        without = self.write("candidates", self.candidate(id="C-W200", abstract_inverted_index=None))
        self.assertEqual(quiet(abstract.main, [str(without)])[0], 1)


class Quotes(RepoCase):
    def check(self, quote: str, **fields):
        self.write("candidates", self.candidate())
        self.write("corpus/sources", dict(copy.deepcopy(SOURCE), abstract_inverted_index=ABSTRACT))
        self.write("corpus/findings", dict(FINDING, quote=quote, **fields))
        return quiet(quote_check.main, ["--root", str(self.root)])

    def test_quote_found_whatever_the_spacing(self):
        self.assertEqual(self.check("virtual  meetings were\nlinked to higher exhaustion"), (0, ""))

    def test_refused_quotes(self):
        in_abstract = "virtual meetings were linked to higher exhaustion"
        for name, quote, fields, fragment in (
            ("changed word", "virtual meetings were linked to lower exhaustion", {}, "does not occur word for word"),
            ("changed case", "Virtual meetings were linked to higher exhaustion", {}, "does not occur word for word"),
            ("left-out word", "meetings were linked to exhaustion among employees.", {}, "does not occur word for word"),
            ("too short", "higher exhaustion", {}, "shorter than 5 words"),
            ("from the abstract, with a section", in_abstract, {"basis": "abstract", "section": "Results"}, "has no section"),
            ("from the full text, without its section", "a passage that only the full text holds",
             {"basis": "full_text", "section": None}, "names the section"),
            ("from the full text, too short", "higher exhaustion", {"basis": "full_text", "section": "Results"}, "shorter than 5 words"),
        ):
            with self.subTest(name):
                code, out = self.check(quote, **fields)
                self.assertEqual(code, 1)
                self.assertIn(fragment, out)


if __name__ == "__main__":
    unittest.main()
