"""Import permit and property (assessor/parcel) records from CSV or API rows.

Column names differ in every city's export, so each canonical field has a list
of common column names. Detection compares names case- and punctuation-
insensitively. Pass ``overrides`` ({"issue_date": "IssuedDate"}) to force one.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from .classify import classify_permit
from .normalize import (
    address_key, extract_zip, is_attached, join_address, normalize_material, normalize_zip, owner_type,
    parse_date, parse_flag, parse_float, parse_year,
)

# Permits in these states never happened (or were not built), so they are skipped.
DEAD_STATUSES = {"canceled", "cancelled", "void", "voided", "withdrawn", "denied", "rejected"}

PERMIT_FIELDS: dict[str, list[str]] = {
    "parcel_id": ["parcel_id", "parid", "parcelid", "parcel_number", "parcel_no", "folio", "pin",
                  "strap", "account_number"],
    "status": ["permit_status", "status", "status_current", "current_status"],
    "permit_number": ["permit_number", "permit_num", "permitnumber", "permit_no", "permit_id",
                      "permit", "application_number", "record_id", "record_number",
                      "case_number", "folder_number", "id"],
    "address": ["address", "original_address1", "site_address", "street_address", "full_address",
                "location_address", "property_address", "permit_address", "situs_address",
                "project_address", "addr", "address_full", "address1", "original_address"],
    "street_number": ["street_number", "street_no", "house_number", "house_no", "st_num", "addr_num"],
    "street_direction": ["street_direction", "street_dir", "pre_direction", "predir", "st_dir"],
    "street_name": ["street_name", "st_name", "street"],
    "street_suffix": ["street_suffix", "suffix", "street_type", "st_type"],
    "zip": ["zip", "zipcode", "zip_code", "original_zip", "postal_code", "zip5", "postcode"],
    "city": ["city", "original_city", "municipality", "site_city"],
    "state": ["state", "original_state", "site_state"],
    "issue_date": ["issue_date", "issued_date", "issueddate", "date_issued", "issued",
                   "permit_issue_date", "issuedate", "final_date", "finaled_date",
                   "applied_date", "application_date", "filed_date", "status_date", "date"],
    "description": ["description", "work_description", "project_description", "scope_of_work",
                    "permit_description", "work_desc", "desc", "comments", "job_description",
                    "proposed_work", "work_scope"],
    "valuation": ["valuation", "total_valuation", "job_value", "project_value", "estimated_cost",
                  "reported_cost", "declared_valuation", "total_job_valuation", "value",
                  "construction_cost", "est_project_cost"],
    "lat": ["latitude", "lat", "y", "point_y", "y_coord"],
    "lon": ["longitude", "lon", "lng", "long", "x", "point_x", "x_coord"],
    "location": ["location", "geocoded_column", "the_geom", "geom", "point", "location_1"],
}
# Every one of these that exists is fed to the classifier.
PERMIT_TYPE_COLUMNS = [
    "permit_type", "permit_type_desc", "permittype", "permit_class", "permit_class_mapped",
    "work_class", "work_type", "worktype", "permit_subtype", "subtype", "type", "type_desc",
    "permit_type_description", "record_type", "category", "permit_category", "work_class_desc",
]

PROPERTY_FIELDS: dict[str, list[str]] = {
    "parcel_id": ["parcel_id", "parid", "parcelid", "parcel_number", "parcel_no", "folio", "pin",
                  "strap", "account_number", "account"],
    "roof_material": ["roof_material", "roof_cover", "roofcover", "roof_type", "roofing_material"],
    "address": ["situs_address", "site_address", "property_address", "prop_address", "address",
                "full_address", "location_address", "physical_address", "situs", "addr",
                "street_address", "address1", "situs_addr"],
    "street_number": ["situs_num", "street_number", "street_no", "house_number", "house_no",
                      "st_num", "addr_num"],
    "street_direction": ["situs_dir", "street_direction", "street_dir", "pre_direction", "predir"],
    "street_name": ["situs_street", "street_name", "st_name", "street"],
    "street_suffix": ["situs_suffix", "street_suffix", "suffix", "street_type", "st_type"],
    "zip": ["situs_zip", "zip", "zipcode", "zip_code", "postal_code", "zip5", "site_zip"],
    "city": ["situs_city", "city", "site_city", "municipality"],
    "state": ["situs_state", "state", "site_state"],
    "year_built": ["year_built", "yr_built", "yearbuilt", "yrbuilt", "built_year", "act_yr_blt",
                   "year_built_actual", "actual_year_built", "yr_blt", "yearblt", "eff_year_built",
                   "effective_year_built"],
    "neighborhood": ["neighborhood", "subdivision", "subdivision_name", "subdiv", "subdiv_name",
                     "nbhd", "neighborhood_name", "nbhd_name", "community_area", "legal_subdivision"],
    "carrier_route": ["carrier_route", "crrt", "cr_rt", "carrierroute", "route", "carrier_rt"],
    "owner_name": ["owner_name", "owner", "owner1", "ownername", "owner_name1", "py_owner_name"],
    "owner_address": ["owner_address", "mail_address", "mailing_address", "owner_mailing_address",
                      "owner_mail_address", "mail_addr", "owner_addr"],
    "owner_city": ["owner_city", "mail_city", "mailing_city", "own_city", "owner_mail_city"],
    "owner_state": ["owner_state", "mail_state", "mailing_state", "own_state", "owner_mail_state"],
    "owner_zip": ["owner_zip", "mail_zip", "mailing_zip", "own_zipcd", "owner_zipcode", "mail_zipcode",
                  "owner_mail_zip"],
    "homestead": ["homestead", "homestead_exemption", "hmstd", "jv_hmstd", "owner_occupied",
                  "owner_occ", "homestead_flag", "homestead_exempt"],
    "lot_sqft": ["lot_sqft", "lot_size_sqft", "land_sqft", "lnd_sqfoot", "lot_area", "land_area_sqft",
                 "lot_square_feet"],
    "land_use": ["land_use", "landuse", "property_class", "use_code", "prop_type", "property_type",
                 "class", "land_use_desc", "state_class", "use_desc"],
    "lat": ["latitude", "lat", "y", "point_y", "y_coord"],
    "lon": ["longitude", "lon", "lng", "long", "x", "point_x", "x_coord"],
    "location": ["location", "geocoded_column", "the_geom", "geom", "point", "location_1"],
}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def detect_mapping(columns: Iterable[str], kind: str, overrides: dict | None = None) -> dict:
    """Map canonical field names to the source columns that hold them."""
    fields_spec = PERMIT_FIELDS if kind == "permits" else PROPERTY_FIELDS
    by_norm: dict[str, str] = {}
    for col in columns:
        by_norm.setdefault(_norm(col), col)
    mapping: dict = {}
    used: set[str] = set()
    for field, candidates in fields_spec.items():
        for cand in candidates:
            col = by_norm.get(_norm(cand))
            if col and col not in used:
                mapping[field] = col
                used.add(col)
                break
    if kind == "permits":
        type_cols = []
        for cand in PERMIT_TYPE_COLUMNS:
            col = by_norm.get(_norm(cand))
            if col and col not in used and col not in type_cols:
                type_cols.append(col)
        mapping["type_columns"] = type_cols
    for field, col in (overrides or {}).items():
        if field == "type_columns" and isinstance(col, str):
            col = [c.strip() for c in col.split(",") if c.strip()]
        mapping[field] = col
    return mapping


def _point(value) -> tuple[float | None, float | None]:
    """Extract (lat, lon) from a Socrata location object or WKT/tuple text."""
    if not value:
        return None, None
    if isinstance(value, dict):
        if "coordinates" in value:
            lon, lat = value["coordinates"][:2]
            return parse_float(lat), parse_float(lon)
        return parse_float(value.get("latitude")), parse_float(value.get("longitude"))
    text = str(value)
    m = re.search(r"POINT\s*\(\s*(-?[\d.]+)\s+(-?[\d.]+)\s*\)", text, re.I)
    if m:
        return float(m.group(2)), float(m.group(1))
    m = re.search(r"\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)", text)
    if m:
        return float(m.group(1)), float(m.group(2))
    return None, None


def _get(row: dict, mapping: dict, field: str):
    col = mapping.get(field)
    if not col:
        return None
    value = row.get(col)
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _address_from(row: dict, mapping: dict) -> str | None:
    addr = _get(row, mapping, "address")
    if isinstance(addr, dict):  # Socrata "human_address" style objects
        addr = addr.get("address") or addr.get("human_address")
    if addr:
        return str(addr)
    composed = join_address(
        _get(row, mapping, "street_number"), _get(row, mapping, "street_direction"),
        _get(row, mapping, "street_name"), _get(row, mapping, "street_suffix"),
    )
    return composed or None


def _coords(row: dict, mapping: dict) -> tuple[float | None, float | None]:
    lat, lon = parse_float(_get(row, mapping, "lat")), parse_float(_get(row, mapping, "lon"))
    if lat is None or lon is None:
        lat, lon = _point(_get(row, mapping, "location"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None, None
    return lat, lon


def read_csv(path: str | Path) -> Iterator[dict]:
    raw = Path(path).read_bytes()
    yield from read_csv_bytes(raw)


def read_csv_bytes(raw: bytes) -> Iterator[dict]:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    yield from csv.DictReader(io.StringIO(text, newline=""))


def import_permits(conn: sqlite3.Connection, rows: Iterable[dict], source: str = "permits",
                   overrides: dict | None = None, county: str = "",
                   categorize: Callable[[dict], str | None] | None = None,
                   keep: set[str] | None = None) -> dict:
    """Insert or update permits. Returns import statistics.

    ``county`` tags the permits so roof estimates only use permits from the
    county a home is in. ``categorize(row)`` may return a category for a raw
    row (e.g. from a county's permit type codes); None falls back to the
    keyword classifier. ``keep`` limits which categories are stored, so a
    county-wide file need not store every fence and water-heater permit.
    """
    mapping: dict | None = None
    stats = Counter()
    batch = []
    for row in rows:
        if mapping is None:
            mapping = detect_mapping(row.keys(), "permits", overrides)
        stats["rows"] += 1
        address = _address_from(row, mapping)
        key = address_key(address)
        parcel = _clean_id(_get(row, mapping, "parcel_id"))
        if not key and not parcel:
            stats["skipped_no_address"] += 1
            continue
        status = _get(row, mapping, "status")
        if status and str(status).strip().lower() in DEAD_STATUSES:
            stats["skipped_canceled"] += 1
            continue
        issued = parse_date(_get(row, mapping, "issue_date"))
        description = _get(row, mapping, "description")
        type_text = " | ".join(str(row[c]).strip() for c in mapping.get("type_columns", [])
                               if row.get(c) not in (None, ""))
        category = (categorize(row) if categorize else None) or classify_permit(type_text, description)
        stats[category] += 1
        if keep is not None and category not in keep:
            stats["skipped_not_kept"] += 1
            continue
        number = _get(row, mapping, "permit_number")
        if number is None:
            number = "h:" + hashlib.sha1(f"{key}|{issued}|{type_text}|{description}".encode()).hexdigest()[:16]
        lat, lon = _coords(row, mapping)
        zip_code = normalize_zip(_get(row, mapping, "zip")) or extract_zip(address)
        batch.append((
            source, str(number), address, key, zip_code, _get(row, mapping, "city"),
            _get(row, mapping, "state"), issued.isoformat() if issued else None,
            type_text or None, description, parse_float(_get(row, mapping, "valuation")),
            lat, lon, category, parcel, county, status,
        ))
        if len(batch) >= 5000:
            _flush_permits(conn, batch)
    _flush_permits(conn, batch)
    conn.commit()
    stats["imported"] = (stats["rows"] - stats["skipped_no_address"] - stats["skipped_canceled"]
                         - stats["skipped_not_kept"])
    return {"stats": dict(stats), "mapping": mapping or {}}


def _clean_id(value) -> str | None:
    if value is None:
        return None
    text = re.sub(r"[\s\-]", "", str(value)).upper()
    return text or None


def _flush_permits(conn: sqlite3.Connection, batch: list) -> None:
    if not batch:
        return
    conn.executemany(
        """INSERT INTO permits (source, permit_number, address, address_key, zip, city, state,
               issue_date, permit_type, description, valuation, lat, lon, category,
               parcel_id, county, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, permit_number) DO UPDATE SET
               address = excluded.address, address_key = excluded.address_key,
               zip = excluded.zip, city = excluded.city, state = excluded.state,
               issue_date = excluded.issue_date, permit_type = excluded.permit_type,
               description = excluded.description, valuation = excluded.valuation,
               lat = excluded.lat, lon = excluded.lon, category = excluded.category,
               parcel_id = excluded.parcel_id, county = excluded.county, status = excluded.status""",
        batch,
    )
    batch.clear()


def import_properties(conn: sqlite3.Connection, rows: Iterable[dict],
                      overrides: dict | None = None, county: str = "") -> dict:
    """Insert or update properties (e.g. a county assessor / parcel export).

    Re-importing a file updates matching homes and only overwrites fields the
    file actually has, so a later file can add carrier routes or owner names.
    """
    mapping: dict | None = None
    stats = Counter()
    batch = []
    for row in rows:
        if mapping is None:
            mapping = detect_mapping(row.keys(), "properties", overrides)
        stats["rows"] += 1
        address = _address_from(row, mapping)
        key = address_key(address)
        if not key or not re.match(r"\d", key):
            stats["skipped_no_address"] += 1
            continue
        lat, lon = _coords(row, mapping)
        zip_code = normalize_zip(_get(row, mapping, "zip")) or extract_zip(address)
        lot = parse_float(_get(row, mapping, "lot_sqft"))
        year = parse_year(_get(row, mapping, "year_built"))
        if year is not None and year < 1800:
            year = None
        batch.append((
            key, zip_code, address, _get(row, mapping, "city"), _get(row, mapping, "state"),
            lat, lon, year, _get(row, mapping, "neighborhood"), _get(row, mapping, "carrier_route"),
            _get(row, mapping, "owner_name"), _get(row, mapping, "owner_address"),
            _get(row, mapping, "land_use"), _clean_id(_get(row, mapping, "parcel_id")), county,
            normalize_material(_get(row, mapping, "roof_material")),
            parse_flag(_get(row, mapping, "homestead")), owner_type(_get(row, mapping, "owner_name")),
            _get(row, mapping, "owner_city"), _get(row, mapping, "owner_state"),
            normalize_zip(_get(row, mapping, "owner_zip")) or None, lot,
            is_attached(_get(row, mapping, "neighborhood"), lot),
        ))
        if len(batch) >= 5000:
            _flush_properties(conn, batch)
    _flush_properties(conn, batch)
    conn.commit()
    stats["imported"] = stats["rows"] - stats["skipped_no_address"]
    return {"stats": dict(stats), "mapping": mapping or {}}


def _flush_properties(conn: sqlite3.Connection, batch: list) -> None:
    if not batch:
        return
    conn.executemany(
        """INSERT INTO properties (address_key, zip, address, city, state, lat, lon, year_built,
               neighborhood, carrier_route, owner_name, owner_address, land_use,
               parcel_id, county, roof_material, homestead, owner_type, owner_city, owner_state,
               owner_zip, lot_sqft, attached, from_permits)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
           ON CONFLICT(address_key, zip) DO UPDATE SET
               address = COALESCE(excluded.address, address),
               city = COALESCE(excluded.city, city),
               state = COALESCE(excluded.state, state),
               lat = COALESCE(excluded.lat, lat),
               lon = COALESCE(excluded.lon, lon),
               year_built = COALESCE(excluded.year_built, year_built),
               neighborhood = COALESCE(excluded.neighborhood, neighborhood),
               carrier_route = COALESCE(excluded.carrier_route, carrier_route),
               owner_name = COALESCE(excluded.owner_name, owner_name),
               owner_address = COALESCE(excluded.owner_address, owner_address),
               land_use = COALESCE(excluded.land_use, land_use),
               parcel_id = COALESCE(excluded.parcel_id, parcel_id),
               county = CASE WHEN excluded.county != '' THEN excluded.county ELSE county END,
               roof_material = COALESCE(excluded.roof_material, roof_material),
               homestead = COALESCE(excluded.homestead, homestead),
               owner_type = COALESCE(excluded.owner_type, owner_type),
               owner_city = COALESCE(excluded.owner_city, owner_city),
               owner_state = COALESCE(excluded.owner_state, owner_state),
               owner_zip = COALESCE(excluded.owner_zip, owner_zip),
               lot_sqft = COALESCE(excluded.lot_sqft, lot_sqft),
               attached = CASE WHEN excluded.neighborhood IS NULL AND excluded.lot_sqft IS NULL
                               THEN attached ELSE excluded.attached END,
               from_permits = 0""",
        batch,
    )
    batch.clear()
