"""Shared helpers for the DEXRA record files.

Used by the rule scripts in this folder. Standard library only.

A record is one JSON file. Where the records live:

    scope/scope.json          the research scope
    candidates/<id>.json      candidate records
    corpus/sources/<id>.json  approved sources
    corpus/findings/<id>.json findings of approved sources
    runs/<id>.json            run manifests
"""
from __future__ import annotations

import datetime
import json
import re
import unicodedata
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

# Record type -> (folder relative to the repository root, schema file).
RECORD_AREAS = {
    "candidate": ("candidates", "candidate.schema.json"),
    "source": ("corpus/sources", "source.schema.json"),
    "finding": ("corpus/findings", "finding.schema.json"),
    "run": ("runs", "run.schema.json"),
}
SCOPE_FILE = "scope/scope.json"
SCOPE_SCHEMA = "scope.schema.json"

# Keywords of JSON Schema that check_schema understands. A schema file that
# uses any other keyword is rejected, so that a misspelt keyword cannot switch
# a rule off without anyone noticing.
_CHECKED = {
    "type", "enum", "const", "pattern", "required", "properties",
    "additionalProperties", "items", "minItems", "minLength", "minimum",
}
_IGNORED = {"$schema", "title", "description"}

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


class SchemaError(Exception):
    """The schema file itself is not usable."""


def load_json(path: Path):
    """Read one JSON file. Raises ValueError with a readable message."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except json.JSONDecodeError as err:
        raise ValueError(
            f"not valid JSON (line {err.lineno}, column {err.colno}): {err.msg}"
        ) from None


def load_schema(name: str) -> dict:
    return load_json(SCHEMA_DIR / name)


def _is_type(value, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name not in _TYPES:
        raise SchemaError(f"unknown type in schema: {name!r}")
    return isinstance(value, _TYPES[name])


def check_schema(value, schema: dict, where: str = "") -> list[str]:
    """Check a value against a schema. Returns a list of messages.

    Supports the subset of JSON Schema listed in _CHECKED. An empty list
    means the value is valid.
    """
    unknown = set(schema) - _CHECKED - _IGNORED
    if unknown:
        raise SchemaError(f"unsupported schema keyword(s) at {where or 'top'}: {sorted(unknown)}")

    label = where or "record"
    problems: list[str] = []

    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, name) for name in names):
            problems.append(f"{label}: must be {' or '.join(names)}")
            return problems

    if "const" in schema and value != schema["const"]:
        problems.append(f"{label}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        allowed = ", ".join(repr(item) for item in schema["enum"])
        problems.append(f"{label}: {value!r} is not allowed; allowed values: {allowed}")

    if isinstance(value, str):
        if "minLength" in schema and len(value.strip()) < schema["minLength"]:
            problems.append(f"{label}: must not be empty")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            problems.append(f"{label}: {value!r} does not have the expected form")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{label}: must be at least {schema['minimum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            problems.append(f"{label}: needs at least {schema['minItems']} entry(ies)")
        if "items" in schema:
            for index, item in enumerate(value):
                problems += check_schema(item, schema["items"], f"{where}[{index}]")

    if isinstance(value, dict):
        prefix = f"{where}." if where else ""
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{prefix}{key}: required field is missing")
        properties = schema.get("properties", {})
        for key, item in value.items():
            if key in properties:
                problems += check_schema(item, properties[key], f"{prefix}{key}")
            elif schema.get("additionalProperties") is False:
                problems.append(f"{prefix}{key}: unknown field")

    return problems


def record_files(root: Path, record_type: str) -> list[Path]:
    """All record files of one type, sorted by name."""
    folder = root / RECORD_AREAS[record_type][0]
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.json"))


def is_date(text: str) -> bool:
    """True for a real calendar date written as YYYY-MM-DD."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text or ""):
        return False
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def is_timestamp(text: str) -> bool:
    """True for a real UTC time written as YYYY-MM-DDTHH:MM:SSZ."""
    try:
        datetime.datetime.strptime(text or "", "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def normalise_doi(raw) -> str | None:
    """Bring a DOI into the one form the records use.

    Lower case, without resolver prefix or "doi:" label, without surrounding
    whitespace. Returns None if the input holds no DOI.
    """
    if not isinstance(raw, str):
        return None
    doi = raw.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/",
                   "http://dx.doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix):].strip()
    return doi if doi.startswith("10.") and "/" in doi else None


def work_key(title, authors) -> str | None:
    """A key that is the same for two records of one publication.

    Built from the normalised title and the set of author name parts: lower
    case, without accents and punctuation. The order of the names and of
    their parts does not matter. Returns None when there is too little to
    compare: no author names, or a title of fewer than four words.
    """
    def words(text) -> list[str]:
        if not isinstance(text, str):
            return []
        plain = unicodedata.normalize("NFKD", text)
        plain = "".join(char for char in plain if not unicodedata.combining(char))
        return re.findall(r"[a-z0-9]+", plain.lower())

    title_words = words(title)
    name_parts = sorted({part for name in authors or [] for part in words(name)})
    if len(title_words) < 4 or not name_parts:
        return None
    return " ".join(title_words) + " | " + " ".join(name_parts)


def facets_problem(screening: dict) -> str | None:
    """The content facets of a screening result must fit its verdict on the facet criterion."""
    facets = screening.get("facets")
    verdict = (screening.get("criteria") or {}).get("facet")
    if verdict == "met" and not facets:
        return "screening.facets: the facet criterion is 'met', so at least one facet must be named"
    if verdict == "not_met" and facets:
        return "screening.facets: the facet criterion is 'not_met', so no facet can be named"
    return None


def rebuild_abstract(inverted_index) -> str:
    """Rebuild the abstract text from the word index.

    The index maps each word to the positions where it occurs. The text is
    for use at run time only; it is never written into a record.
    """
    if not inverted_index:
        return ""
    words = {}
    for word, positions in inverted_index.items():
        for position in positions:
            words[position] = word
    return " ".join(words[position] for position in sorted(words))


def plain(text: str) -> str:
    """Text with unified Unicode form and single spaces, for comparing."""
    return " ".join(unicodedata.normalize("NFC", text).split())
