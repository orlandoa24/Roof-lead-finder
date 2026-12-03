"""Add map coordinates to homes with the free US Census Bureau batch geocoder.

No API key needed. Up to 10,000 addresses per request; this sends smaller
batches. Docs: https://geocoding.geo.census.gov/geocoder/
"""

from __future__ import annotations

import csv
import io
import sqlite3

from . import session

URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
BATCH = 1000


def parse_response(text: str) -> dict[str, tuple[float, float]]:
    """Map input id -> (lat, lon) for matched rows of a batch response."""
    out = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 6 or row[2].strip().lower() != "match":
            continue
        try:
            lon, lat = (float(v) for v in row[5].split(","))
        except ValueError:
            continue
        out[row[0].strip()] = (lat, lon)
    return out


def geocode_missing(conn: sqlite3.Connection, default_city: str | None = None,
                    default_state: str | None = None, limit: int | None = None) -> dict:
    rows = conn.execute(
        "SELECT id, address, city, state, zip FROM properties WHERE lat IS NULL AND address IS NOT NULL"
        + (f" LIMIT {int(limit)}" if limit else "")
    ).fetchall()
    s = session()
    matched = 0
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        buf = io.StringIO()
        writer = csv.writer(buf)
        for r in chunk:
            street = r["address"].split(",")[0]
            writer.writerow([r["id"], street, r["city"] or default_city or "",
                             r["state"] or default_state or "", r["zip"] or ""])
        resp = s.post(
            URL,
            data={"benchmark": "Public_AR_Current"},
            files={"addressFile": ("addresses.csv", buf.getvalue(), "text/csv")},
            timeout=600,
        )
        resp.raise_for_status()
        results = parse_response(resp.text)
        conn.executemany(
            "UPDATE properties SET lat = ?, lon = ? WHERE id = ?",
            [(lat, lon, int(pid)) for pid, (lat, lon) in results.items()],
        )
        conn.commit()
        matched += len(results)
    return {"attempted": len(rows), "matched": matched}
