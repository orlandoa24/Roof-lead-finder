"""Generate a fictional demo city so the dashboard can be tried without real data.

Writes two CSVs shaped like real exports (an assessor parcel file and a
building-permit file) and imports them through the normal importers.
All addresses, owners and carrier routes are made up.
"""

from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

CITY, STATE = "Demo City", "TX"

# name, center (lat, lon), zip, homes, built range, reroof waves [(share, start, end)]
NEIGHBORHOODS = [
    ("Oak Hollow", (32.8120, -97.0420), "75001", 220, (1972, 1982),
     [(0.35, 2000, 2010), (0.15, 2015, 2024)]),
    ("Maple Ridge", (32.8250, -97.0100), "75002", 260, (1994, 2003),
     [(0.18, 2016, 2023)]),
    ("Cedar Park Estates", (32.8400, -96.9800), "75002", 240, (2017, 2024), []),
    ("Riverside", (32.7980, -97.0150), "75001", 200, (1955, 1968),
     [(0.65, 2021, 2022), (0.10, 2003, 2008)]),
    ("Willow Creek", (32.8050, -96.9850), "75003", 180, (1986, 1992),
     [(0.40, 2008, 2012), (0.10, 2019, 2025)]),
    ("Pecan Grove", (32.8300, -97.0450), "75003", 150, (2008, 2013), [(0.05, 2022, 2025)]),
]
STREET_WORDS = ["Elm", "Birch", "Hickory", "Aspen", "Juniper", "Sycamore", "Magnolia", "Laurel",
                "Cypress", "Dogwood", "Hawthorn", "Linden", "Poplar", "Redbud", "Spruce", "Walnut"]
SUFFIXES = ["Drive", "Lane", "Court", "Street", "Trail", "Circle", "Way", "Avenue"]
FIRST = ["James", "Maria", "Robert", "Linda", "Michael", "Patricia", "David", "Jennifer",
         "Carlos", "Susan", "Daniel", "Karen", "Jose", "Nancy", "Kevin", "Angela"]
LAST = ["Smith", "Garcia", "Johnson", "Brown", "Martinez", "Davis", "Lopez", "Wilson",
        "Anderson", "Thomas", "Moore", "Jackson", "Lee", "Walker", "Hall", "Young"]
REROOF_TEXT = [
    ("Roofing", "Replace", "Residential reroof - tear off and replace comp shingles"),
    ("Residential Building", "Repair", "RE-ROOF 28 SQ ARCHITECTURAL SHINGLES"),
    ("Roofing", "", "Roof replacement, like for like"),
    ("R- Roofing", "Remodel", "Remove and replace existing roof with new 30 yr shingles"),
    ("Building", "Alteration", "Reroof SFR, hail damage, insurance claim"),
]
NOISE_TEXT = [
    ("Mechanical", "Replace", "Replace HVAC condenser and furnace"),
    ("Electrical", "Upgrade", "Service upgrade to 200 amp panel"),
    ("Plumbing", "Replace", "Water heater replacement"),
    ("Building", "Addition", "Rear patio cover addition"),
    ("Electrical", "New", "Install 7.2 kW roof mounted solar PV system"),
    ("Roofing", "Repair", "Roof repair - replace damaged decking and patch leak"),
    ("Fence", "New", "6 ft wood privacy fence"),
]


def _rand_date(rng: random.Random, start_year: int, end_year: int, cap: date) -> date:
    start = date(start_year, 1, 1)
    end = min(date(end_year, 12, 31), cap)
    return start + timedelta(days=rng.randint(0, max((end - start).days, 0)))


def generate(out_dir: str | Path, today: date | None = None, seed: int = 7) -> tuple[Path, Path]:
    rng = random.Random(seed)
    today = today or date.today()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    parcels, permits = [], []
    permit_no = 1998_000
    used_streets: set[str] = set()

    for n_idx, (name, (clat, clon), zip_code, count, (b0, b1), waves) in enumerate(NEIGHBORHOODS):
        streets = []
        while len(streets) < 8:
            street = f"{rng.choice(STREET_WORDS)} {name.split()[0]} {rng.choice(SUFFIXES)}"
            if street not in used_streets:
                used_streets.add(street)
                streets.append(street)
        per_street = count // len(streets) + 1
        made = 0
        for s_idx, street in enumerate(streets):
            for h in range(per_street):
                if made >= count:
                    break
                made += 1
                number = 100 + h * 4 + (s_idx % 2)
                lat = clat + (s_idx - 3.5) * 0.0011 + rng.uniform(-0.00008, 0.00008)
                lon = clon + (h - per_street / 2) * 0.00028 + rng.uniform(-0.00008, 0.00008)
                built = rng.randint(b0, min(b1, today.year))
                route = f"C{(n_idx * 2 + (s_idx >= 4)) + 1:03d}"
                parcels.append({
                    "PROP_ID": f"{n_idx + 1}{made:05d}",
                    "SITUS_ADDRESS": f"{number} {street}",
                    "SITUS_CITY": CITY, "SITUS_STATE": STATE, "SITUS_ZIP": zip_code,
                    "YEAR_BUILT": built,
                    "SUBDIVISION": name.upper(),
                    "OWNER_NAME": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
                    "LAND_USE": "A1 SINGLE FAMILY",
                    "CARRIER_ROUTE": route,
                    "LATITUDE": round(lat, 6), "LONGITUDE": round(lon, 6),
                })
                # Permits use their own address style, e.g. "DR" vs "Drive".
                permit_addr = f"{number} {street.upper().replace('DRIVE', 'DR').replace('LANE', 'LN')}"
                one_line = f"{permit_addr}, {CITY.upper()}, {STATE} {zip_code}"
                if built >= 1999:
                    permit_no += 1
                    permits.append(_permit(permit_no, _rand_date(rng, built - 1, built - 1, today),
                                           ("Residential Building", "New",
                                            "New single family residence, 2 story"), one_line, lat, lon,
                                           rng.randint(180_000, 420_000)))
                roll = rng.random()
                acc = 0.0
                for share, y0, y1 in waves:
                    acc += share
                    if roll < acc and y0 > built:
                        permit_no += 1
                        permits.append(_permit(permit_no, _rand_date(rng, y0, y1, today),
                                               rng.choice(REROOF_TEXT), one_line, lat, lon,
                                               rng.randint(8_000, 24_000)))
                        break
                for _ in range(rng.choice([0, 0, 1, 1, 2])):
                    permit_no += 1
                    permits.append(_permit(permit_no, _rand_date(rng, max(built, 1998), today.year, today),
                                           rng.choice(NOISE_TEXT), one_line, lat, lon,
                                           rng.randint(800, 30_000)))

    parcels_path, permits_path = out / "demo_parcels.csv", out / "demo_permits.csv"
    _write(parcels_path, parcels)
    _write(permits_path, sorted(permits, key=lambda p: p["Issued Date"]))
    return parcels_path, permits_path


def _permit(number: int, issued: date, text: tuple, address: str, lat: float, lon: float,
            value: int) -> dict:
    ptype, work_class, desc = text
    return {
        "Permit Num": f"BP-{number}", "Issued Date": issued.strftime("%m/%d/%Y"),
        "Permit Type": ptype, "Work Class": work_class, "Description": desc,
        "Original Address 1": address, "Valuation": value,
        "Latitude": round(lat, 6), "Longitude": round(lon, 6),
    }


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
