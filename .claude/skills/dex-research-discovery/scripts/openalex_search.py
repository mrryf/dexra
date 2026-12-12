#!/usr/bin/env python3
"""Search OpenAlex with the three-part keyword search and write the new hits
as candidate records.

Usage:
    python3 openalex_search.py --facet F4 --weeks 4 [--run-id ID] [--dry-run]
    python3 openalex_search.py --facet all --weeks 2 [--run-id ID] [--dry-run]

The query is built from scope/scope.json: work context AND facet AND impact,
in title or abstract. The facet and the time window are settings of the run.
The complete result set is fetched, page by page. Hits that are technical
duplicates of each other or of an existing candidate are dropped; the rest
become candidate records with an empty decision.

--facet all searches every facet of the scope file in one run, one query per
facet, in the order of the scope file. All queries are fetched before a
record is written, so that a failed query leaves nothing behind. A
publication that more than one facet finds becomes one candidate; it carries
the first facet that found it, and counts as a duplicate for the later ones.

--dry-run searches and counts but writes nothing.

The API key is read from the environment variable OPENALEX_API_KEY or, if
that is not set, from the file ~/.config/openalex/key. It is sent in a
request header, so it is not part of the query that gets recorded. It is
never printed.

In a cloud run the key is a network secret of the cloud environment: the
proxy of the environment adds the header after the request has left the
session. The environment sets OPENALEX_KEY_FROM_PROXY=1 for that. The script
then needs no key and sends no Authorization header of its own.

Output: one JSON object on standard output with the run id, the start time,
the limits, the query and the counts. A run over all facets has "facets" and
"searches" (facet, query and counts per facet) instead of "facet" and
"query". The same object is saved as
.work/<run id>/search.json; the last step of the flow hands that file to
scripts/run_manifest.py.
Exit codes: 0 done (also with zero hits); 2 could not start (no key, wrong
arguments, scope file unreadable); 3 OpenAlex did not answer as expected.
"""
from __future__ import annotations

import argparse
import datetime
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))

from candidates import create_candidates  # noqa: E402
from dedup import deduplicate, known  # noqa: E402
from dexra_records import SCOPE_FILE, load_json, normalise_doi, work_key  # noqa: E402

API = "https://api.openalex.org/works"
KEY_FILE = Path.home() / ".config" / "openalex" / "key"
PROXY_SWITCH = "OPENALEX_KEY_FROM_PROXY"
PUBLICATION_TYPES = "article|review|preprint|book-chapter"
FIELDS = ("id,doi,title,display_name,publication_year,publication_date,type,language,"
          "authorships,primary_location,abstract_inverted_index")
PAGE_SIZE = 100
ALL_FACETS = "all"


class CannotStart(Exception):
    pass


class OpenAlexError(Exception):
    pass


def read_key() -> str | None:
    """The key, or None when the proxy of the environment adds it to the request."""
    if os.environ.get(PROXY_SWITCH, "").strip() == "1":
        return None
    key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if not key and KEY_FILE.is_file():
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    if not key:
        raise CannotStart("no OpenAlex key found: set OPENALEX_API_KEY or create ~/.config/openalex/key")
    return key


def request_headers(key: str | None) -> dict:
    headers = {"User-Agent": "dexra-research-agent"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def block(terms: list[str]) -> str:
    """One block of the search: any of its terms. Phrases are quoted."""
    parts = [term if re.fullmatch(r"\w+", term) else f'"{term}"' for term in terms]
    return "(" + " OR ".join(parts) + ")"


def build_search(scope: dict, facet: str) -> str:
    """Work context AND facet AND impact; an impact term is never searched alone."""
    facet_terms = next(item["search_terms"] for item in scope["facets"] if item["id"] == facet)
    impact_terms = [term for item in scope["impact_types"] for term in item["search_terms"]]
    return " AND ".join(block(terms) for terms in
                        (scope["work_context"]["search_terms"], facet_terms, impact_terms))


def search_url(scope: dict, facet: str, published_from: str, published_to: str) -> str:
    languages = "|".join(scope["further_settings"]["languages"])
    filters = (f"from_publication_date:{published_from},to_publication_date:{published_to},"
               f"language:{languages},type:{PUBLICATION_TYPES}")
    query = urllib.parse.urlencode({
        "search.title_and_abstract": build_search(scope, facet),
        "filter": filters,
        "select": FIELDS,
        "per_page": PAGE_SIZE,
    })
    return f"{API}?{query}"


def fetch_all(url: str, key: str | None) -> list[dict]:
    """Fetch every page of the result set."""
    works, cursor = [], "*"
    while cursor:
        request = urllib.request.Request(
            f"{url}&cursor={urllib.parse.quote(cursor)}", headers=request_headers(key))
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                page = json.load(response)
        except urllib.error.HTTPError as err:
            raise OpenAlexError(f"OpenAlex answered HTTP {err.code} ({err.reason})") from None
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as err:
            # Covers an unreachable host, a timeout, a connection cut half-way and an unreadable answer.
            raise OpenAlexError(f"OpenAlex could not be reached or answered unreadably: {type(err).__name__}") from None
        results = page.get("results") or []
        works.extend(results)
        cursor = page.get("meta", {}).get("next_cursor") if results else None
    return works


def normalise(work: dict) -> dict:
    """The metadata fields of a candidate record, from one OpenAlex work."""
    doi = normalise_doi(work.get("doi"))
    location = work.get("primary_location") or {}
    date = work.get("publication_date")
    return {
        "openalex_id": work["id"].rsplit("/", 1)[-1],
        "title": (work.get("title") or work.get("display_name") or "(no title)").strip(),
        "authors": [name for name in ((entry.get("author") or {}).get("display_name")
                                      for entry in work.get("authorships") or []) if name],
        "publication_year": work.get("publication_year"),
        "publication_date": date if isinstance(date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else None,
        "type": work.get("type"),
        "language": work.get("language"),
        "doi": doi,
        "url": f"https://doi.org/{doi}" if doi else (location.get("landing_page_url") or work["id"]),
        "found_on": (location.get("source") or {}).get("display_name"),
        "abstract_inverted_index": work.get("abstract_inverted_index") or None,
    }


def run(args, root: Path = ROOT, fetch=fetch_all, now: datetime.datetime | None = None) -> dict:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        scope = load_json(root / SCOPE_FILE)
    except (OSError, ValueError) as err:
        raise CannotStart(f"cannot read {SCOPE_FILE}: {err}") from None
    published_to = now.date()
    published_from = published_to - datetime.timedelta(weeks=args.weeks)
    all_facets = args.facet == ALL_FACETS
    facets = [item["id"] for item in scope["facets"]] if all_facets else [args.facet]
    run_id = args.run_id or now.strftime("flow1-%Y-%m-%dT%H%MZ")
    saved = root / ".work" / run_id / "search.json"
    if saved.exists() and not args.dry_run:
        raise CannotStart(f"a search with the run id {run_id} has already run; start again in a minute")

    # Every query is fetched before a record is written: a query that fails leaves nothing behind.
    key = read_key()
    fetched = []
    for facet in facets:
        url = search_url(scope, facet, published_from.isoformat(), published_to.isoformat())
        fetched.append((facet, url, [normalise(work) for work in fetch(url, key)]))

    seen_dois, seen_ids, seen_works = known(root)
    searches, all_kept, written = [], [], []
    for facet, url, hits in fetched:
        # What an earlier facet of this run kept counts as known for the later ones.
        kept, duplicates = deduplicate(hits, seen_dois, seen_ids, seen_works)
        for hit in kept:
            seen_ids.add(hit["openalex_id"])
            if hit["doi"] is not None:
                seen_dois.add(hit["doi"])
            work = work_key(hit["title"], hit["authors"])
            if work is not None:
                seen_works.add(work)
        if not args.dry_run:
            written += create_candidates(root, kept, {
                "run_id": run_id,
                "discovered_on": published_to.isoformat(),
                "source": "openalex",
                "facet": facet,
                "query": url,
            })
        all_kept += kept
        searches.append({"facet": facet, "query": url, "hits": len(hits),
                         "duplicates": len(duplicates), "new": len(kept)})
    summary = {
        "run_id": run_id,
        "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "facet": None if all_facets else args.facet,
        "published_from": published_from.isoformat(),
        "published_to": published_to.isoformat(),
        "query": None if all_facets else searches[0]["query"],
        "hits": sum(search["hits"] for search in searches),
        "duplicates": sum(search["duplicates"] for search in searches),
        "new": len(all_kept),
        "without_doi": sum(hit["doi"] is None for hit in all_kept),
        "without_abstract": sum(hit["abstract_inverted_index"] is None for hit in all_kept),
        "written": written,
        "dry_run": args.dry_run,
    }
    if all_facets:
        summary["facets"] = facets
        summary["searches"] = searches
    if not args.dry_run:
        # Kept for the run manifest, so that nobody has to retype the query.
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary["summary_file"] = saved.relative_to(root).as_posix()
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Three-part keyword search in OpenAlex.")
    parser.add_argument("--facet", required=True, choices=["F1", "F2", "F3", "F4", "F5", ALL_FACETS],
                        help="one facet, or 'all' for every facet of the scope file in one run")
    parser.add_argument("--weeks", required=True, type=int, help="time window: published in the last N weeks")
    parser.add_argument("--run-id", help="default: flow1-<start time in UTC>")
    parser.add_argument("--dry-run", action="store_true", help="search and count, write nothing")
    args = parser.parse_args(argv)
    if args.weeks < 1:
        parser.error("--weeks must be at least 1")
    try:
        summary = run(args)
    except CannotStart as err:
        print(f"openalex_search: {err}", file=sys.stderr)
        return 2
    except OpenAlexError as err:
        print(f"openalex_search: {err}", file=sys.stderr)
        return 3
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
