"""Match permits to homes and estimate how old each home's roof is.

How a roof's age is estimated, best evidence first:

1. A reroof permit on file           -> age since the latest reroof (high confidence)
2. Built after permit records begin,  -> original roof: age since built (high)
   and no reroof permit since
3. Built before permit records begin, -> at least (today - records start) years old.
   and no reroof permit since            Shown as a minimum age (medium)
4. No year built, no reroof permit    -> at least (today - records start) (low)
5. No permit data for the county      -> house age, i.e. assumes original roof (low)

Permit coverage is per county: a county with no permit data imported falls
under rule 5 even when other counties have permits.

Unpermitted reroofs happen, so even "high" confidence is an estimate.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from datetime import date

from . import db
from .classify import NEW_CONSTRUCTION, ROOF_REPAIR, ROOF_REPLACEMENT
from .config import Settings
from .leads import grid_cell

RELEVANT = (ROOF_REPLACEMENT, ROOF_REPAIR, NEW_CONSTRUCTION)


def coverage_starts(conn: sqlite3.Connection, settings: Settings) -> dict[str, date]:
    """First date each county's permit records reliably cover.

    Permit coverage is tracked per county because each county (and often each
    city) keeps its own records: Manatee permits say nothing about whether a
    Sarasota home was reroofed. A county with no permits gets no entry.

    Uses configured dates where set (``permit_coverage`` per county, or
    ``permit_coverage_start`` for all); otherwise the 0.1st percentile of
    issue dates, so a few mis-keyed ancient dates do not skew it.
    """
    starts: dict[str, date] = {}
    counties = [r[0] for r in conn.execute(
        "SELECT DISTINCT county FROM permits WHERE issue_date IS NOT NULL")]
    for county in counties:
        # What matters is when reroofs start showing up, so use reroof permits
        # when the county has enough of them; otherwise all permits.
        for where in ("AND category = 'roof_replacement'", ""):
            total = conn.execute(
                f"SELECT COUNT(*) FROM permits WHERE issue_date IS NOT NULL AND county = ? {where}",
                (county,),
            ).fetchone()[0]
            if total >= 50 or (where == "" and total):
                break
        row = conn.execute(
            f"SELECT issue_date FROM permits WHERE issue_date IS NOT NULL AND county = ? {where} "
            "ORDER BY issue_date LIMIT 1 OFFSET ?",
            (county, int(total * 0.001)),
        ).fetchone()
        starts[county] = date.fromisoformat(row[0])
    if settings.permit_coverage_start:
        configured = date.fromisoformat(settings.permit_coverage_start)
        starts = {c: configured for c in starts} or {"": configured}
    for county, value in (settings.permit_coverage or {}).items():
        if value:
            starts[county] = date.fromisoformat(value)
        else:
            starts.pop(county, None)
    return starts


def _years_between(start: date, end: date) -> float:
    return round((end - start).days / 365.25, 1)


def match_permits(conn: sqlite3.Connection, settings: Settings) -> dict:
    """Link roof and new-construction permits to homes.

    By parcel ID when the permit has one and the county's homes have them;
    otherwise by normalized address within the same county.
    """
    conn.execute("UPDATE permits SET property_id = NULL")
    conn.execute("DELETE FROM roof_estimates")
    conn.execute("DELETE FROM properties WHERE from_permits = 1")

    by_address: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    by_parcel: dict[tuple[str, str], int] = {}
    counties_with_parcels: set[str] = set()
    counties_with_homes: set[str] = set()
    for row in conn.execute("SELECT id, address_key, zip, county, parcel_id FROM properties"):
        by_address[(row["county"], row["address_key"])].append((row["id"], row["zip"]))
        counties_with_homes.add(row["county"])
        if row["parcel_id"]:
            by_parcel[(row["county"], row["parcel_id"])] = row["id"]
            counties_with_parcels.add(row["county"])

    stats = {"matched": 0, "matched_by_parcel": 0, "created": 0, "ambiguous": 0, "unmatched": 0}
    placeholders = ",".join("?" * len(RELEVANT))
    permits = conn.execute(
        f"SELECT id, address, address_key, zip, city, state, lat, lon, category, county, parcel_id "
        f"FROM permits WHERE category IN ({placeholders}) ORDER BY issue_date",
        RELEVANT,
    ).fetchall()
    updates = []
    for p in permits:
        county = p["county"]
        if p["parcel_id"] and county in counties_with_parcels:
            match = by_parcel.get((county, p["parcel_id"]))
            if match is None:
                # A parcel we did not import (condo, commercial, ...): not a lead.
                stats["unmatched"] += 1
                continue
            stats["matched"] += 1
            stats["matched_by_parcel"] += 1
            updates.append((match, p["id"]))
            continue

        candidates = by_address.get((county, p["address_key"]), [])
        match = None
        if p["zip"]:
            same_zip = [c for c in candidates if c[1] == p["zip"]]
            if len(same_zip) == 1:
                match = same_zip[0][0]
            elif not same_zip and len(candidates) == 1 and candidates[0][1] == "":
                match = candidates[0][0]
        elif len(candidates) == 1:
            match = candidates[0][0]
        if match is None and len(candidates) > 1:
            stats["ambiguous"] += 1
            continue
        if match is None:
            # Only build homes from permits where there are no property records:
            # otherwise an unmatched permit is for a parcel we chose to leave out.
            if (not settings.create_properties_from_permits or p["category"] == ROOF_REPAIR
                    or county in counties_with_homes):
                stats["unmatched"] += 1
                continue
            cur = conn.execute(
                "INSERT INTO properties (address_key, zip, address, city, state, lat, lon, county, "
                "parcel_id, from_permits) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (p["address_key"], p["zip"], p["address"], p["city"], p["state"], p["lat"], p["lon"],
                 county, p["parcel_id"]),
            )
            match = cur.lastrowid
            by_address[(county, p["address_key"])].append((match, p["zip"]))
            stats["created"] += 1
        else:
            stats["matched"] += 1
        updates.append((match, p["id"]))
    conn.executemany("UPDATE permits SET property_id = ? WHERE id = ?", updates)

    # Borrow coordinates from permits for homes that have none.
    conn.execute(
        """UPDATE properties SET
               lat = (SELECT lat FROM permits WHERE property_id = properties.id AND lat IS NOT NULL LIMIT 1),
               lon = (SELECT lon FROM permits WHERE property_id = properties.id AND lat IS NOT NULL LIMIT 1)
           WHERE lat IS NULL AND EXISTS
               (SELECT 1 FROM permits WHERE property_id = properties.id AND lat IS NOT NULL)"""
    )
    return stats


def estimate_roof(year_built: int | None, last_roof: date | None, built_permit: date | None,
                  records_start: date | None, today: date) -> dict:
    """Estimate one roof's age. See the module docstring for the rules."""
    if year_built is None and built_permit is not None:
        year_built = built_permit.year
    built_date = date(year_built, 7, 1) if year_built else None
    if built_date and built_date > today:
        built_date = today

    if last_roof and not (built_date and last_roof < date(year_built, 1, 1)):
        return {"roof_year": last_roof.year, "roof_age": _years_between(last_roof, today),
                "age_is_minimum": 0, "confidence": "high",
                "basis": f"Reroof permit {last_roof.isoformat()}"}
    if records_start is None:
        if built_date is None:
            return {"roof_year": None, "roof_age": None, "age_is_minimum": 0,
                    "confidence": None, "basis": "No year built or permit data"}
        return {"roof_year": year_built, "roof_age": _years_between(built_date, today),
                "age_is_minimum": 0, "confidence": "low",
                "basis": f"Built {year_built}; no permit data to check for a reroof"}
    since = records_start.year
    if built_date and built_date >= records_start:
        return {"roof_year": year_built, "roof_age": _years_between(built_date, today),
                "age_is_minimum": 0, "confidence": "high",
                "basis": f"Original roof: built {year_built}, no reroof permit since"}
    if built_date:
        return {"roof_year": None, "roof_age": _years_between(records_start, today),
                "age_is_minimum": 1, "confidence": "medium",
                "basis": f"Built {year_built}; no reroof permit since records began ({since})"}
    return {"roof_year": None, "roof_age": _years_between(records_start, today),
            "age_is_minimum": 1, "confidence": "low",
            "basis": f"Year built unknown; no reroof permit since records began ({since})"}


def analyze(conn: sqlite3.Connection, settings: Settings) -> dict:
    """Rebuild permit matches and roof estimates. Run after every import."""
    match_stats = match_permits(conn, settings)
    starts = coverage_starts(conn, settings)
    today = settings.today

    roof_dates: dict[int, list[str]] = defaultdict(list)
    built_dates: dict[int, str] = {}
    for row in conn.execute(
        "SELECT property_id, category, issue_date FROM permits "
        "WHERE property_id IS NOT NULL AND issue_date IS NOT NULL"
    ):
        if row["category"] == ROOF_REPLACEMENT:
            roof_dates[row["property_id"]].append(row["issue_date"])
        elif row["category"] == NEW_CONSTRUCTION:
            prev = built_dates.get(row["property_id"])
            built_dates[row["property_id"]] = min(prev, row["issue_date"]) if prev else row["issue_date"]

    rows, built_updates = [], []
    for prop in conn.execute("SELECT id, year_built, county, lat, lon FROM properties"):
        pid = prop["id"]
        dates = roof_dates.get(pid, [])
        last_roof = date.fromisoformat(max(dates)) if dates else None
        built_permit = date.fromisoformat(built_dates[pid]) if pid in built_dates else None
        est = estimate_roof(prop["year_built"], last_roof, built_permit, starts.get(prop["county"]), today)
        if prop["year_built"] is None and built_permit is not None:
            built_updates.append((built_permit.year, pid))
        cell = grid_cell(prop["lat"], prop["lon"], settings.grid_size_deg)[0] if prop["lat"] is not None else None
        rows.append((pid, last_roof.isoformat() if last_roof else None, est["roof_year"],
                     est["roof_age"], est["age_is_minimum"], est["confidence"], est["basis"],
                     len(dates), cell))
    conn.executemany(
        "INSERT INTO roof_estimates (property_id, last_roof_date, roof_year, roof_age, "
        "age_is_minimum, confidence, basis, roof_permits, grid_cell) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.executemany("UPDATE properties SET year_built = ? WHERE id = ?", built_updates)
    _count_owner_homes(conn)
    coverage = {county: start.isoformat() for county, start in starts.items()}
    db.set_meta(conn, "coverage", json.dumps(coverage))
    db.set_meta(conn, "coverage_start", min(coverage.values()) if coverage else None)
    db.set_meta(conn, "analyzed_at", today.isoformat())
    db.set_meta(conn, "analysis_id", str(time.time_ns()))  # changes on every run; keys caches
    db.set_meta(conn, "grid_size_deg", str(settings.grid_size_deg))
    conn.commit()
    return {**match_stats, "properties": len(rows), "coverage": coverage,
            "coverage_start": min(coverage.values()) if coverage else None}


def _count_owner_homes(conn: sqlite3.Connection) -> None:
    """How many homes each owner name holds, to spot large landlords."""
    rows = conn.execute("""SELECT owner_name, COUNT(*) FROM properties WHERE owner_name IS NOT NULL
                           GROUP BY owner_name""").fetchall()
    conn.execute("UPDATE properties SET owner_homes = NULL WHERE owner_name IS NULL")
    conn.executemany("UPDATE properties SET owner_homes = ? WHERE owner_name = ?",
                     ((n, name) for name, n in rows))
