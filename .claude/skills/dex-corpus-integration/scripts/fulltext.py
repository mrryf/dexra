"""The text a run extracts the findings of an approved source from.

Used by integrate.py; not a command of its own. Standard library only.

Where OpenAlex holds the full text of a work as TEI XML (the field
has_content.grobid_xml), the file is fetched from content.openalex.org and
turned into text: the title and the paragraphs under their headings, without
tables, references, funding notes and annex. A PDF is never fetched.

A file is used only if it passes two checks. At least half of the sentences
of the stored abstract occur in it; otherwise it is not the text of this
publication. And at least 1000 words stand under headings; otherwise the
conversion left too little. If a file is missing, cannot be fetched or fails
a check, the abstract is the text, and the reason is returned.

A request that OpenAlex refuses with HTTP 429 is tried again after the time
the refusal names: at most three times per request and at most five minutes
per wait. There is no fixed pause between two downloads.

The full text is for the run only. It is written to .work/, which Git
ignores, and is never stored in a record.

The API key is handled as in the search script of Flow 1: from the
environment variable OPENALEX_API_KEY or the file ~/.config/openalex/key, sent
in a request header and never printed. With OPENALEX_KEY_FROM_PROXY=1 the
proxy of the cloud environment adds it, and no header is sent from here.
"""
from __future__ import annotations

import http.client
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / ".claude" / "skills" / "dex-research-discovery" / "scripts"))

from dexra_records import plain, rebuild_abstract  # noqa: E402
from openalex_search import CannotStart, read_key, request_headers  # noqa: E402,F401

API = "https://api.openalex.org/works"
TEI = "{http://www.tei-c.org/ns/1.0}"
FULL_TEXT, ABSTRACT = "full_text", "abstract"
RETRIES = 3                # after a refusal with HTTP 429, per request
MAX_WAIT_SECONDS = 300     # per wait, whatever the refusal names
DEFAULT_WAIT_SECONDS = 60  # if the refusal names no time
MIN_BODY_WORDS = 1000      # under headings
MIN_SENTENCE_WORDS = 8     # an abstract sentence shorter than this is not compared
MIN_SHARE = 0.5            # of the abstract sentences that must occur in the file
BATCH = 50
NO_HEADING = "(no heading)"
HEADING_MARK = "## "

# What a failed request can raise: an unreachable host, a timeout, an HTTP
# error, a connection cut half-way.
FETCH_ERRORS = (OSError, http.client.HTTPException)


def http_get():
    """A function that fetches one URL with the key. Raises CannotStart without a key."""
    headers = request_headers(read_key())

    def get(url: str) -> bytes:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as response:
            return response.read()
    return get


def why(err: Exception) -> str:
    if isinstance(err, urllib.error.HTTPError):
        return f"HTTP {err.code}" + (f", also after {RETRIES} more tries" if err.code == 429 else "")
    return type(err).__name__


def patient(get, wait):
    """Wraps get: a request refused with HTTP 429 is tried again after the time the refusal names.

    OpenAlex refuses requests for a while when an account spends faster than
    it may, and says in the header Retry-After how long to wait.
    """
    def get_again(url: str) -> bytes:
        for tries_left in range(RETRIES, -1, -1):
            try:
                return get(url)
            except urllib.error.HTTPError as err:
                if err.code != 429 or not tries_left:
                    raise
                named = str((err.headers or {}).get("Retry-After") or "")
                wait(min(int(named), MAX_WAIT_SECONDS) if named.isdigit() else DEFAULT_WAIT_SECONDS)
    return get_again


def available(openalex_ids: list[str], get) -> dict[str, str | None]:
    """For each work the address of its TEI XML file, or None if OpenAlex holds none."""
    found: dict[str, str | None] = {}
    for start in range(0, len(openalex_ids), BATCH):
        batch = openalex_ids[start:start + BATCH]
        url = f"{API}?filter=openalex_id:{'|'.join(batch)}&select=id,has_content,content_urls&per-page={BATCH}"
        for work in json.loads(get(url)).get("results") or []:
            has = (work.get("has_content") or {}).get("grobid_xml")
            address = (work.get("content_urls") or {}).get("grobid_xml")
            found[str(work.get("id", "")).rsplit("/", 1)[-1]] = address if has and address else None
    return {work: found.get(work) for work in openalex_ids}


def _text(element) -> str:
    return " ".join("".join(element.itertext()).split())


def read_file(data: bytes) -> tuple[list[tuple[str, list[str]]], str]:
    """The sections of a TEI XML file as (heading, paragraphs), and all its text.

    Raises ValueError if the file cannot be read as TEI XML.
    """
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("the file declares entities")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as err:
        raise ValueError(f"the file is not readable XML ({err})") from None
    body = root.find(f"{TEI}text/{TEI}body")
    sections = []
    for div in body.findall(f"{TEI}div") if body is not None else []:
        head = div.find(f"{TEI}head")
        heading = " ".join(part for part in ((head.get("n") or "") if head is not None else "",
                                             _text(head) if head is not None else "") if part)
        paragraphs = [text for text in (_text(p) for p in div.findall(f"{TEI}p")) if text]
        sections.append((heading or NO_HEADING, paragraphs))
    return sections, _text(root)


def _comparable(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).lower()
    return re.sub(r"[^a-z0-9 ]", "", " ".join(text.split()))


def file_problem(sections: list[tuple[str, list[str]]], whole: str, abstract: str) -> str | None:
    """Why the file is not used, or None if it passes both checks."""
    sentences = [s for s in re.split(r"(?<=[.!?]) ", abstract) if len(s.split()) >= MIN_SENTENCE_WORDS]
    if not sentences:
        return "the abstract has no sentence long enough to compare the file with"
    text = _comparable(whole)
    found = sum(1 for sentence in sentences if _comparable(sentence) in text)
    if found < MIN_SHARE * len(sentences):
        return (f"the file is not the text of this publication: {found} of {len(sentences)} "
                "sentences of the abstract occur in it")
    words = sum(len(paragraph.split()) for _, paragraphs in sections for paragraph in paragraphs)
    if words < MIN_BODY_WORDS:
        return f"the file has too little text under headings: {words} words"
    return None


def render(title: str, sections: list[tuple[str, list[str]]]) -> str:
    lines = [f"Title: {title}", "", "Full text:", ""]
    for heading, paragraphs in sections:
        lines += [HEADING_MARK + heading, ""]
        for paragraph in paragraphs:
            lines += [paragraph, ""]
    return "\n".join(lines).rstrip() + "\n"


def render_abstract(title: str, abstract: str) -> str:
    return f"Title: {title}\n\nAbstract:\n{abstract}\n"


def paragraphs_by_heading(text: str) -> dict[str, list[str]]:
    """The paragraphs of a rendered full text, by heading. Two sections with one heading are joined."""
    found: dict[str, list[str]] = {}
    heading = None
    for line in text.splitlines():
        if line.startswith(HEADING_MARK):
            heading = line[len(HEADING_MARK):]
            found.setdefault(heading, [])
        elif heading is not None and line.strip():
            found[heading].append(line)
    return found


def texts(candidates: list[dict], get, wait=time.sleep) -> dict[str, dict]:
    """For each candidate: the text for the run, its basis and, for an abstract, the reason.

    Never raises for a file that is missing, unreachable or unusable: the
    abstract is then the text. wait is called with the seconds to pause after
    a refused request.
    """
    get = patient(get, wait)
    try:
        addresses = available([record["openalex_id"] for record in candidates], get) if candidates else {}
        failed = None
    except (*FETCH_ERRORS, ValueError) as err:
        addresses, failed = {}, f"OpenAlex could not be asked for full texts ({why(err)})"
    result = {}
    for record in candidates:
        abstract = rebuild_abstract(record["abstract_inverted_index"])
        address = addresses.get(record["openalex_id"])
        reason = failed or (None if address else "OpenAlex holds no full text of this work")
        text = None
        if address:
            try:
                sections, whole = read_file(get(address))
                reason = file_problem(sections, whole, abstract)
                if reason is None:
                    text = render(record["title"], sections)
            except FETCH_ERRORS as err:
                reason = f"the file could not be fetched ({why(err)})"
            except ValueError as err:
                reason = str(err)
        result[record["id"]] = {
            "basis": FULL_TEXT if text else ABSTRACT,
            "reason": None if text else reason,
            "text": text or render_abstract(record["title"], abstract),
        }
    return result


def quote_place_problem(quote: str, section, text: str, min_words: int) -> str | None:
    """Why the quote of a finding from the full text does not hold, or None."""
    wanted = plain(quote)
    if len(wanted.split()) < min_words:
        return f"quote is shorter than {min_words} words"
    by_heading = paragraphs_by_heading(text)
    if not isinstance(section, str) or section not in by_heading:
        return "section is not a heading of the text, copied exactly"
    if not any(wanted in plain(paragraph) for paragraph in by_heading[section]):
        return "quote does not occur word for word in one paragraph under the section named"
    return None
