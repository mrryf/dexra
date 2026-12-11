#!/usr/bin/env python3
"""Search OpenAlex with the three-part keyword search and write the new hits
as candidate records.

Usage:
    python3 openalex_search.py --facet F4 --weeks 4 [--run-id ID] [--dry-run]

The query is built from scope/scope.json: work context AND facet AND impact,
in title or abstract. The facet and the time window are settings of the run.
The complete result set is fetched, page by page. Hits that are technical
duplicates of each other or of an existing candidate are dropped; the rest
become candidate records with an empty decision.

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
the limits, the query and the counts. The same object is saved as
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
from dexra_records import SCOPE_FILE, load_json, normalise_doi  # noqa: E402

API = "https://api.openalex.org/works"
KEY_FILE = Path.home() / ".config" / "openalex" / "key"
PROXY_SWITCH = "OPENALEX_KEY_FROM_PROXY"
PUBLICATION_TYPES = "article|review|preprint|book-chapter"
FIELDS = ("id,doi,title,display_name,publication_year,publication_date,type,language,"
          "authorships,primary_location,abstract_inverted_index")
PAGE_SIZE = 100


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
    url = search_url(scope, args.facet, published_from.isoformat(), published_to.isoformat())
    run_id = args.run_id or now.strftime("flow1-%Y-%m-%dT%H%MZ")
    saved = root / ".work" / run_id / "search.json"
    if saved.exists() and not args.dry_run:
        raise CannotStart(f"a search with the run id {run_id} has already run; start again in a minute")

    hits = [normalise(work) for work in fetch(url, read_key())]
    kept, duplicates = deduplicate(hits, *known(root))
    written = [] if args.dry_run else create_candidates(root, kept, {
        "run_id": run_id,
        "discovered_on": published_to.isoformat(),
        "source": "openalex",
        "facet": args.facet,
        "query": url,
    })
    summary = {
        "run_id": run_id,
        "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "facet": args.facet,
        "published_from": published_from.isoformat(),
        "published_to": published_to.isoformat(),
        "query": url,
        "hits": len(hits),
        "duplicates": len(duplicates),
        "new": len(kept),
        "without_doi": sum(hit["doi"] is None for hit in kept),
        "without_abstract": sum(hit["abstract_inverted_index"] is None for hit in kept),
        "written": written,
        "dry_run": args.dry_run,
    }
    if not args.dry_run:
        # Kept for the run manifest, so that nobody has to retype the query.
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary["summary_file"] = saved.relative_to(root).as_posix()
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Three-part keyword search in OpenAlex.")
    parser.add_argument("--facet", required=True, choices=["F1", "F2", "F3", "F4", "F5"])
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
