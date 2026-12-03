"""Address and date normalization, so permits can be matched to properties."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

SUFFIXES = {
    "ALLEY": "ALY", "AVENUE": "AVE", "AV": "AVE", "BEND": "BND", "BOULEVARD": "BLVD",
    "CENTER": "CTR", "CIRCLE": "CIR", "COURT": "CT", "COVE": "CV", "CREEK": "CRK",
    "CROSSING": "XING", "DRIVE": "DR", "EXPRESSWAY": "EXPY", "FREEWAY": "FWY",
    "GLEN": "GLN", "GROVE": "GRV", "HEIGHTS": "HTS", "HIGHWAY": "HWY", "HILL": "HL",
    "HOLLOW": "HOLW", "LANE": "LN", "MEADOW": "MDW", "MEADOWS": "MDWS",
    "PARKWAY": "PKWY", "PKY": "PKWY", "PLACE": "PL", "PLAZA": "PLZ", "POINT": "PT",
    "RIDGE": "RDG", "ROAD": "RD", "SQUARE": "SQ", "STREET": "ST", "STR": "ST",
    "TERRACE": "TER", "TRAIL": "TRL", "TRL": "TRL", "VIEW": "VW", "VISTA": "VIS",
}
DIRECTIONS = {
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
    "NORTHEAST": "NE", "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW",
}
ORDINALS = {
    "FIRST": "1ST", "SECOND": "2ND", "THIRD": "3RD", "FOURTH": "4TH", "FIFTH": "5TH",
    "SIXTH": "6TH", "SEVENTH": "7TH", "EIGHTH": "8TH", "NINTH": "9TH", "TENTH": "10TH",
}
TOKEN_MAP = {**SUFFIXES, **DIRECTIONS, **ORDINALS}

_UNIT_RE = re.compile(r"\s(?:APT|APARTMENT|UNIT|STE|SUITE|BLDG|BUILDING|FLOOR|LOT|SPC|SPACE|RM|ROOM)\b.*$")
_HASH_UNIT_RE = re.compile(r"\s?#\s*\S+.*$")
_TRAILING_STATE_ZIP_RE = re.compile(r"\s[A-Z]{2}\s+\d{5}(?:-?\d{4})?$")
_TRAILING_ZIP_RE = re.compile(r"\s\d{5}(?:-?\d{4})?$")
_RANGE_RE = re.compile(r"^(\d+)[A-Z]?\s*-\s*\d+[A-Z]?\b")
_ZIP_RE = re.compile(r"(\d{5})")


def normalize_zip(value) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if re.fullmatch(r"\d{1,5}(\.0)?", text):
        text = text.split(".")[0].zfill(5)  # spreadsheets drop leading zeros
    match = _ZIP_RE.search(text)
    return match.group(1) if match else ""


def extract_zip(address: str | None) -> str:
    """Return a ZIP code found at the end of a one-line address, if any."""
    if not address:
        return ""
    match = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", address.strip())
    return match.group(1) if match else ""


def address_key(address: str | None) -> str:
    """Canonical form of a street address used for matching.

    "1234 North Oak Hollow Drive, Apt 2, Austin, TX 78701" -> "1234 N OAK HOLW DR"
    """
    if not address:
        return ""
    text = str(address).upper().strip()
    text = text.split(",")[0]                    # drop ", CITY, ST ZIP"
    text = text.replace(".", "")
    text = _TRAILING_STATE_ZIP_RE.sub("", text)
    text = _TRAILING_ZIP_RE.sub("", text)
    text = _HASH_UNIT_RE.sub("", text)
    text = _UNIT_RE.sub("", text)
    text = re.sub(r"[^A-Z0-9 \-]", " ", text)
    text = _RANGE_RE.sub(r"\1", text)            # "1200-1204 MAIN" -> "1200 MAIN"
    tokens = [TOKEN_MAP.get(tok, tok) for tok in text.replace("-", " ").split()]
    return " ".join(tokens)


def join_address(*parts) -> str:
    return " ".join(str(p).strip() for p in parts if p not in (None, "") and str(p).strip())


_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%d-%b-%Y",
    "%b %d %Y", "%B %d %Y", "%Y%m%d",
)


def parse_date(value) -> date | None:
    """Parse the date formats commonly found in open-data permit exports."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        # ArcGIS returns epoch milliseconds.
        seconds = value / 1000 if abs(value) > 1e11 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).date()
    text = str(value).strip()
    if re.fullmatch(r"-?\d{12,14}", text):
        return parse_date(int(text))
    iso = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(iso).date()
    except ValueError:
        pass
    candidate = text.split(" ")[0] if re.match(r"\d", text) else text.replace(",", "")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(candidate, fmt).date()
        except ValueError:
            continue
    return None


def parse_year(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        year = int(float(str(value).strip()))
    except ValueError:
        parsed = parse_date(value)
        return parsed.year if parsed else None
    return year if 1700 <= year <= 2100 else None


def parse_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


_MATERIALS = (
    ("tile", re.compile(r"tile|clay|slate|terra", re.I)),
    ("metal", re.compile(r"metal|galv|enamel|steel|alum|tin\b|standing seam|sheet mtl", re.I)),
    ("flat", re.compile(r"built[\s-]?up|membrane|\btar\b|gravel|\broll\b|elastomer|tpo|epdm|modified|bitumen|concrete$|^concrete", re.I)),
    ("shingle", re.compile(r"shingle|asphalt|fbrgls|fiberglass shingle|composition|comp\b|shake|cedar", re.I)),
)


def normalize_material(value) -> str | None:
    """Group a roof-cover description into shingle / tile / metal / flat / other."""
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if text.lower() in ("none", "n/a", "na", "unknown"):
        return None
    for name, pattern in _MATERIALS:
        if pattern.search(text):
            return name
    return "other"
