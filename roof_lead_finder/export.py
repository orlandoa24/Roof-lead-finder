"""CSV exports: an addressed mailing list and an area ranking for EDDM planning."""

from __future__ import annotations

import csv
import io

LEAD_COLUMNS = [
    ("name", "Name"), ("address", "Address"), ("city", "City"), ("state", "State"), ("zip", "ZIP"),
    ("roof_age", "Est. Roof Age (yrs)"), ("age_is_minimum", "Age Is Minimum"),
    ("tier", "Tier"), ("score", "Score"), ("confidence", "Confidence"),
    ("last_roof_date", "Last Reroof Permit"), ("year_built", "Year Built"),
    ("basis", "How Estimated"), ("neighborhood", "Neighborhood"),
    ("carrier_route", "Carrier Route"), ("owner_name", "Owner"),
    ("owner_address", "Owner Mailing Address"), ("lat", "Latitude"), ("lon", "Longitude"),
]

AREA_COLUMNS = [
    ("rank", "Rank"), ("label", "Area"), ("homes", "Homes"), ("old_roofs", "Old Roofs"),
    ("old_share", "Old Roof Share"), ("hot", "Hot Leads"), ("new_builds", "New Builds"),
    ("recent_reroofs", "Recently Reroofed"), ("median_roof_age", "Median Roof Age"),
    ("recommendation", "Recommendation"), ("eddm_cost", "EDDM Cost (all homes)"),
    ("eddm_cost_per_old_roof", "EDDM Cost per Old Roof"),
    ("addressed_cost", "Addressed Cost (old roofs only)"), ("zips", "ZIPs"),
    ("carrier_routes", "Carrier Routes"), ("neighborhoods", "Neighborhoods"),
    ("center", "Center (lat, lon)"),
]


def _cell(value):
    if isinstance(value, list):
        if value and isinstance(value[0], float):
            return ", ".join(f"{v:.5f}" for v in value)
        return "; ".join(str(v) for v in value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "" if value is None else value


def leads_csv(homes: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([title for _, title in LEAD_COLUMNS])
    for h in homes:
        row = dict(h)
        # Mail to the owner by name when known; "Current Resident" otherwise.
        row["name"] = h.get("owner_name") or "Current Resident"
        row["age_is_minimum"] = bool(h.get("age_is_minimum"))
        writer.writerow([_cell(row.get(key)) for key, _ in LEAD_COLUMNS])
    return buf.getvalue()


def areas_csv(areas: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([title for _, title in AREA_COLUMNS])
    for a in areas:
        writer.writerow([_cell(a.get(key)) for key, _ in AREA_COLUMNS])
    return buf.getvalue()
