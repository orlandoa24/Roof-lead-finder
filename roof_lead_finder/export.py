"""CSV exports: an addressed mailing list and an area ranking for EDDM planning."""

from __future__ import annotations

import csv
import io

# The first columns are the envelope: the owner's name at the owner's own
# mailing address, so letters for rentals and second homes go to the owner,
# not the tenant. The property address follows.
LEAD_COLUMNS = [
    ("name", "Name"), ("mail_address", "Mailing Address"), ("mail_city", "Mailing City"),
    ("mail_state", "Mailing State"), ("mail_zip", "Mailing ZIP"),
    ("address", "Property Address"), ("city", "Property City"), ("zip", "Property ZIP"),
    ("occupancy_label", "Owner"), ("attached", "Townhome / Villa"),
    ("roof_age", "Est. Roof Age (yrs)"), ("age_is_minimum", "Age Is Minimum"),
    ("tier", "Tier"), ("score", "Score"), ("confidence", "Confidence"),
    ("p_old", "Chance Roof Is Old (no-permit counties)"),
    ("roof_material", "Roof Material"), ("threshold", "Old At (yrs)"),
    ("last_roof_date", "Last Reroof Permit"), ("year_built", "Year Built"),
    ("basis", "How Estimated"), ("neighborhood", "Neighborhood"),
    ("carrier_route", "Carrier Route"), ("owner_name", "Owner Name (as recorded)"),
    ("county", "County"), ("parcel_id", "Parcel ID"), ("lat", "Latitude"), ("lon", "Longitude"),
]

OCCUPANCY_LABELS = {
    "owner": "Lives there",
    "absentee": "Lives elsewhere (rental or 2nd home)",
    "company": "Company / large landlord",
    "unknown": "",
}

AREA_COLUMNS = [
    ("rank", "Rank"), ("label", "Area"), ("homes", "Homes"), ("old_roofs", "Old Roofs"),
    ("old_share", "Old Roof Share"), ("old_owner_occupied", "Old Roofs, Owner Lives There"),
    ("mail_list", "Old Roofs to Mail (owners, at their address)"),
    ("owner_occupied_share", "Owner-Occupied Share"), ("absentee_owned", "Owner Lives Elsewhere"),
    ("company_owned", "Company-Owned"), ("townhomes", "Townhomes / Villas"), ("hot", "Hot Leads"), ("new_builds", "New Builds"),
    ("recent_reroofs", "Recently Reroofed"), ("avg_roof_age", "Avg Est. Roof Age"),
    ("low_confidence", "Low-Confidence Estimates"),
    ("estimated_homes", "Homes Without Permit Data (old count estimated)"),
    ("recommendation", "Recommendation"), ("eddm_cost", "EDDM Cost (all homes)"),
    ("eddm_cost_per_old_roof", "EDDM Cost per Old Roof (owner lives there)"),
    ("addressed_cost", "Addressed Cost (old roofs only)"), ("zips", "ZIPs"),
    ("carrier_routes", "Carrier Routes"), ("cities", "Cities"), ("counties", "Counties"),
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
        if h.get("owner_name") and h.get("owner_address") and (h.get("owner_city") or h.get("owner_zip")):
            row.update(mail_address=h["owner_address"], mail_city=h.get("owner_city"),
                       mail_state=h.get("owner_state"), mail_zip=h.get("owner_zip"))
        else:
            row.update(mail_address=h.get("address"), mail_city=h.get("city"),
                       mail_state=h.get("state"), mail_zip=h.get("zip"))
        row["occupancy_label"] = OCCUPANCY_LABELS.get(h.get("occupancy") or "unknown", "")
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
