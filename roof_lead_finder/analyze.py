"""Match permits to homes and estimate how old each home's roof is.

How a roof's age is estimated, best evidence first:

1. A reroof permit on file           -> age since the latest reroof (high confidence)
2. Built after permit records begin,  -> original roof: age since built (high)
   and no reroof permit since
3. Built before permit records begin, -> at least (today - records start) years old.
   and no reroof permit since            Shown as a minimum age (medium)
4. No year built, no reroof permit    -> at least (today - records start) (low)
5. No permit data at all              -> house age, i.e. assumes original roof (low)

Unpermitted reroofs happen, so even "high" confidence is an estimate.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date

from . import db
from .classify import NEW_CONSTRUCTION, ROOF_REPAIR, ROOF_REPLACEMENT
from .config import Settings

RELEVANT = (ROOF_REPLACEMENT, ROOF_REPAIR, NEW_CONSTRUCTION)


def coverage_start(conn: sqlite3.Connection, settings: Settings) -> date | None:
    """First date the permit records reliably cover.

    Uses the configured date if set; otherwise the 0.1st percentile of issue
    dates, so a handful of mis-keyed ancient dates do not skew it.
    """
    if settings.permit_coverage_start:
        return date.fromisoformat(settings.permit_coverage_start)
    total = conn.execute("SELECT COUNT(*) FROM permits WHERE issue_date IS NOT NULL").fetchone()[0]
    if not total:
        return None
    offset = int(total * 0.001)
    row = conn.execute(
        "SELECT issue_date FROM permits WHERE issue_date IS NOT NULL ORDER BY issue_date LIMIT 1 OFFSET ?",
        (offset,),
    ).fetchone()
    return date.fromisoformat(row[0]) if row else None


def _years_between(start: date, end: date) -> float:
    return round((end - start).days / 365.25, 1)


def match_permits(conn: sqlite3.Connection, settings: Settings) -> dict:
    """Link roof and new-construction permits to properties by address."""
    conn.execute("UPDATE permits SET property_id = NULL")
    conn.execute("DELETE FROM roof_estimates")
    conn.execute("DELETE FROM properties WHERE from_permits = 1")

    index: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for row in conn.execute("SELECT id, address_key, zip FROM properties"):
        index[row["address_key"]].append((row["id"], row["zip"]))

    stats = {"matched": 0, "created": 0, "ambiguous": 0, "unmatched": 0}
    placeholders = ",".join("?" * len(RELEVANT))
    permits = conn.execute(
        f"SELECT id, address, address_key, zip, city, state, lat, lon, category FROM permits "
        f"WHERE category IN ({placeholders}) ORDER BY issue_date",
        RELEVANT,
    ).fetchall()
    updates = []
    for p in permits:
        candidates = index.get(p["address_key"], [])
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
            if not (settings.create_properties_from_permits and p["category"] != ROOF_REPAIR):
                stats["unmatched"] += 1
                continue
            cur = conn.execute(
                "INSERT INTO properties (address_key, zip, address, city, state, lat, lon, from_permits) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (p["address_key"], p["zip"], p["address"], p["city"], p["state"], p["lat"], p["lon"]),
            )
            match = cur.lastrowid
            index[p["address_key"]].append((match, p["zip"]))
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
    start = coverage_start(conn, settings)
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
    for prop in conn.execute("SELECT id, year_built FROM properties"):
        pid = prop["id"]
        dates = roof_dates.get(pid, [])
        last_roof = date.fromisoformat(max(dates)) if dates else None
        built_permit = date.fromisoformat(built_dates[pid]) if pid in built_dates else None
        est = estimate_roof(prop["year_built"], last_roof, built_permit, start, today)
        if prop["year_built"] is None and built_permit is not None:
            built_updates.append((built_permit.year, pid))
        rows.append((pid, last_roof.isoformat() if last_roof else None, est["roof_year"],
                     est["roof_age"], est["age_is_minimum"], est["confidence"], est["basis"],
                     len(dates)))
    conn.executemany(
        "INSERT INTO roof_estimates (property_id, last_roof_date, roof_year, roof_age, "
        "age_is_minimum, confidence, basis, roof_permits) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.executemany("UPDATE properties SET year_built = ? WHERE id = ?", built_updates)
    db.set_meta(conn, "coverage_start", start.isoformat() if start else None)
    db.set_meta(conn, "analyzed_at", today.isoformat())
    conn.commit()
    return {**match_stats, "properties": len(rows), "coverage_start": start.isoformat() if start else None}
