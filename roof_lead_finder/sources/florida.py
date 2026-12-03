"""Load Florida counties from free public data.

Every Florida county's homes come from the Florida Department of Revenue:
  * the NAL tax roll (address, year built, owner, use code), and
  * the parcel map (PIN) shapefile, for each home's map location.

Some counties' property appraisers publish more, which is added where available:
  * Manatee: county-wide building permits (reroofs back to 1993) and
    appraiser neighborhood names.
  * Sarasota: roof material (shingle / tile / metal) and neighborhood names.
    Sarasota County publishes no bulk permit file.

Charlotte and DeSoto have no current bulk permit download. For those counties
roof ages fall back to year built (assumes the original roof) and are marked
low confidence. To add their permits, request a CSV of roofing and new-home
permits from the county building department (a Florida public-records request)
and import it with ``import-permits --county charlotte``.
"""

from __future__ import annotations

import csv
import html
import io
import re
import sqlite3
import struct
import sys
import urllib.parse
import zipfile
from collections.abc import Iterator
from pathlib import Path

from ..classify import NEW_CONSTRUCTION, ROOF_REPAIR, ROOF_REPLACEMENT
from ..ingest import import_permits, import_properties
from ..normalize import normalize_material
from . import session

DOR = "https://floridarevenue.com"
DOR_SITE = "/property/dataportal"
DOR_LIB = "/property/dataportal/Documents/PTO Data Portal"

COUNTIES = {
    "sarasota": {"name": "Sarasota", "co_no": 68},
    "manatee": {"name": "Manatee", "co_no": 51},
    "charlotte": {"name": "Charlotte", "co_no": 18},
    "desoto": {"name": "DeSoto", "co_no": 24},
    # Other counties load the same way (state data only); add them here.
    "lee": {"name": "Lee", "co_no": 46},
    "hillsborough": {"name": "Hillsborough", "co_no": 39},
    "pinellas": {"name": "Pinellas", "co_no": 62},
    "hardee": {"name": "Hardee", "co_no": 35},
}

# Florida insurers start requiring roof inspections, or refusing to renew,
# around 15 years for shingle roofs (Florida law bars refusing a policy
# solely for roof age under 15), so that is the default "old" age here.
FLORIDA_SETTINGS = {
    "old_roof_years": 15,
    "material_extra_years": {"tile": 10, "metal": 15},
    "eddm_cost_per_piece": 0.25,
    "addressed_cost_per_piece": 0.45,
}

# Florida DOR use codes: 001 single family, 002 mobile home.
SINGLE_FAMILY = {"001"}
MOBILE_HOME = {"002"}

MANATEE_PERMITS_URL = "https://www.manateepao.gov/data/manatee_permit_data.csv"
MANATEE_CAMA_URL = "https://www.manateepao.gov/data/manatee_ccdf.zip"
SARASOTA_DETAIL_URL = "https://www.sc-pa.com/downloads/SCPA_Detailed_Data.zip"

# Manatee Property Appraiser permit type codes (PAO_TYPE_CODE).
MANATEE_ROOF = {"32A", "32B", "B127", "B126", "02BLDR", "03E"}
MANATEE_NEW = {"31A", "31B", "CNS", "B100", "23A"}


# ---------- downloads ----------

def _api_list(sess, folder: str, what: str) -> list[dict]:
    path = urllib.parse.quote(folder)
    url = f"{DOR}{DOR_SITE}/_api/web/GetFolderByServerRelativeUrl('{path}')/{what}?$select=Name"
    resp = sess.get(url, headers={"Accept": "application/json;odata=nometadata"}, timeout=120)
    resp.raise_for_status()
    return resp.json()["value"]


def _latest_folders(names: list[str]) -> list[str]:
    """Roll folders such as 2026F / 2026P, newest first, final before preliminary."""
    rolls = [n for n in names if re.fullmatch(r"\d{4}[FP]", n)]
    return sorted(rolls, key=lambda n: (n[:4], n[4] == "F"), reverse=True)


def find_dor_files(county: str) -> dict[str, str]:
    """Server paths of the newest NAL roll and parcel (PIN) map for a county."""
    info = COUNTIES[county]
    sess = session()
    found: dict[str, str] = {}
    nal_root = f"{DOR_LIB}/Tax Roll Data Files/NAL"
    for folder in _latest_folders([f["Name"] for f in _api_list(sess, nal_root, "Folders")]):
        for f in _api_list(sess, f"{nal_root}/{folder}", "Files"):
            if f["Name"].lower().startswith(f"{info['name'].lower()} {info['co_no']}"):
                found["nal"] = f"{nal_root}/{folder}/{f['Name']}"
                break
        if "nal" in found:
            break
    map_root = f"{DOR_LIB}/Map Data"
    for folder in _latest_folders([f["Name"] for f in _api_list(sess, map_root, "Folders")]):
        sub = f"{map_root}/{folder}/{folder} PIN"
        try:
            files = _api_list(sess, sub, "Files")
        except Exception:  # noqa: BLE001 - folder layout varies by year
            continue
        for f in files:
            if f["Name"].lower().startswith(county) and f["Name"].lower().endswith(".zip"):
                found["pin"] = f"{sub}/{f['Name']}"
                break
        if "pin" in found:
            break
    return found


def download(url: str, dest: Path, refresh: bool = False) -> Path:
    if dest.exists() and dest.stat().st_size > 0 and not refresh:
        _say(f"  already downloaded: {dest.name}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with session().get(url, stream=True, timeout=600) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with tmp.open("wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                fh.write(chunk)
                done += len(chunk)
                size = f"{done / 1e6:,.0f} MB" + (f" of {total / 1e6:,.0f} MB" if total else "")
                print(f"\r  downloading {dest.name}: {size}   ", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr, flush=True)
    tmp.replace(dest)
    return dest


def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def fetch_county(county: str, raw: Path) -> dict[str, Path]:
    """Download everything available for a county into raw/<county>/."""
    out = raw / county
    files = {}
    paths = find_dor_files(county)
    if "nal" not in paths:
        raise RuntimeError(f"No tax roll found for {county} on the Florida DOR data portal")
    files["nal"] = download(DOR + urllib.parse.quote(paths["nal"]), out / "nal.zip")
    if "pin" in paths:
        files["pin"] = download(DOR + urllib.parse.quote(paths["pin"]), out / "pin.zip")
    if county == "manatee":
        files["permits"] = download(MANATEE_PERMITS_URL, out / "manatee_permit_data.csv")
        files["cama"] = download(MANATEE_CAMA_URL, out / "manatee_ccdf.zip")
    if county == "sarasota":
        files["detail"] = download(SARASOTA_DETAIL_URL, out / "SCPA_Detailed_Data.zip")
    return files


def existing_files(county: str, raw: Path) -> dict[str, Path]:
    out = raw / county
    names = {"nal": "nal.zip", "pin": "pin.zip", "permits": "manatee_permit_data.csv",
             "cama": "manatee_ccdf.zip", "detail": "SCPA_Detailed_Data.zip"}
    return {k: out / v for k, v in names.items() if (out / v).exists()}


# ---------- readers ----------

def _csv_in_zip(path: Path, pattern: str = r"\.(csv|txt)$", name: str | None = None) -> Iterator[dict]:
    with zipfile.ZipFile(path) as zf:
        member = name or next(n for n in zf.namelist() if re.search(pattern, n, re.I))
        with zf.open(member) as raw:
            yield from csv.DictReader(io.TextIOWrapper(raw, encoding="latin-1", newline=""))


def _shape_boxes(shp: bytes) -> Iterator[tuple[float, float, float, float] | None]:
    """Bounding box of each record in a .shp file, in file order (None for empty shapes).

    Reads the bytes directly: faster than building full geometries, and
    tolerant of the empty polygons some county files contain.
    """
    pos, end = 100, len(shp)
    while pos + 8 <= end:
        (length_words,) = struct.unpack(">i", shp[pos + 4:pos + 8])
        content = pos + 8
        (shape_type,) = struct.unpack("<i", shp[content:content + 4])
        if shape_type == 0 or length_words * 2 < 36:
            yield None
        elif shape_type in (1, 11, 21):  # point types: x, y
            x, y = struct.unpack("<2d", shp[content + 4:content + 20])
            yield (x, y, x, y)
        else:
            yield struct.unpack("<4d", shp[content + 4:content + 36])
        pos = content + length_words * 2


def parcel_points(pin_zip: Path) -> dict[str, tuple[float, float]]:
    """Parcel id -> (lat, lon) at the center of each parcel's bounding box."""
    import shapefile
    from pyproj import CRS, Transformer

    with zipfile.ZipFile(pin_zip) as zf:
        shp_name = next(n for n in zf.namelist() if n.lower().endswith(".shp"))
        base = shp_name[:-4]
        shp = zf.read(shp_name)
        dbf = io.BytesIO(zf.read(base + ".dbf"))
        prj = zf.read(base + ".prj").decode("latin-1")
    to_wgs84 = Transformer.from_crs(CRS.from_wkt(prj), "EPSG:4326", always_xy=True)
    reader = shapefile.Reader(dbf=dbf)
    field = next(f[0] for f in reader.fields[1:] if f[0].upper() in ("PARCELNO", "PARCEL_ID", "PARCELID"))
    ids, xs, ys = [], [], []
    for rec, box in zip(reader.iterRecords(fields=[field]), _shape_boxes(shp)):
        pid = (rec[0] or "").strip()
        if not pid or box is None:
            continue
        ids.append(pid)
        xs.append((box[0] + box[2]) / 2)
        ys.append((box[1] + box[3]) / 2)
    lons, lats = to_wgs84.transform(xs, ys)
    return {pid: (round(lat, 6), round(lon, 6)) for pid, lat, lon in zip(ids, lats, lons)}


def sarasota_details(detail_zip: Path) -> tuple[dict[str, str], dict[str, str]]:
    """(parcel -> roof material, parcel -> neighborhood name) from the SCPA download."""
    with zipfile.ZipFile(detail_zip) as zf:
        def rows(name):
            with zf.open(name) as raw:
                yield from csv.DictReader(io.TextIOWrapper(raw, encoding="latin-1", newline=""))
        covers = {r["Code"].strip(): r["Description"].strip() for r in rows("LookupRoofCover.txt")}
        nbhd_names = {r["Code"].strip(): r["Description"].strip() for r in rows("LookupNeighborhoodCode.txt")}
        material: dict[str, str] = {}
        for r in rows("Building.txt"):
            if r["cardnumber"].strip() not in ("1", ""):
                continue
            mat = normalize_material(covers.get(r["roofcover"].strip()))
            if mat:
                material.setdefault(r["parcelid"].strip(), mat)
        neighborhood: dict[str, str] = {}
        for r in rows("PropertyOwnerLegal.txt"):
            name = nbhd_names.get(r["NBC"].strip())
            if name and "do not use" not in name.lower():
                neighborhood[r["ParcelID"].strip()] = name
    return material, neighborhood


def manatee_neighborhoods(cama_zip: Path) -> dict[str, str]:
    out = {}
    for r in _csv_in_zip(cama_zip):
        name = html.unescape(html.unescape(r.get("PAR_NBHD_NAME") or "")).strip()
        if name:
            out[r["PARID"].strip()] = name
    return out


_CHARLOTTE_LEGAL = re.compile(r"^([A-Z]{2,4})\s+(\d{3})\b")


def _neighborhood(county: str, row: dict, names: dict[str, str]) -> str | None:
    pid = row["PARCEL_ID"].strip()
    if pid in names:
        return names[pid]
    if county == "charlotte":
        # Charlotte legal descriptions start with a subdivision code and section,
        # e.g. "PCH 022 1120 0061" = Port Charlotte Section 22.
        m = _CHARLOTTE_LEGAL.match((row.get("S_LEGAL") or "").strip())
        if m:
            return f"{m.group(1)} {m.group(2)}"
    code = (row.get("NBRHD_CD") or "").strip()
    return f"{COUNTIES[county]['name']} nbhd {code}" if code else None


def _owner_street(row: dict) -> str | None:
    street = " ".join(x.strip() for x in (row.get("OWN_ADDR1"), row.get("OWN_ADDR2")) if x and x.strip())
    return street or None


def _number(value) -> float:
    try:
        return float(str(value or "").strip() or 0)
    except ValueError:
        return 0.0


def nal_homes(county: str, files: dict[str, Path], use_codes: set[str]) -> Iterator[dict]:
    points = parcel_points(files["pin"]) if "pin" in files else {}
    material: dict[str, str] = {}
    names: dict[str, str] = {}
    if county == "sarasota" and "detail" in files:
        material, names = sarasota_details(files["detail"])
    if county == "manatee" and "cama" in files:
        names = manatee_neighborhoods(files["cama"])
    for row in _csv_in_zip(files["nal"], r"\.csv$"):
        if (row.get("DOR_UC") or "").strip() not in use_codes:
            continue
        pid = row["PARCEL_ID"].strip()
        address = " ".join(x.strip() for x in (row.get("PHY_ADDR1"), row.get("PHY_ADDR2")) if x and x.strip())
        lat, lon = points.get(pid, (None, None))
        yield {
            "parcel_id": pid,
            "address": address,
            "city": (row.get("PHY_CITY") or "").strip() or None,
            "state": "FL",
            "zip": (row.get("PHY_ZIPCD") or "").strip(),
            "year_built": (row.get("ACT_YR_BLT") or "").strip(),
            "neighborhood": _neighborhood(county, row, names),
            "owner_name": (row.get("OWN_NAME") or "").strip() or None,
            "owner_address": _owner_street(row),
            "owner_city": (row.get("OWN_CITY") or "").strip() or None,
            "owner_state": (row.get("OWN_STATE") or "").strip() or None,
            "owner_zip": (row.get("OWN_ZIPCD") or "").strip() or None,
            # Florida's homestead exemption is only for the owner's permanent home.
            "homestead": "1" if _number(row.get("JV_HMSTD")) > 0 else "0",
            "lot_sqft": (row.get("LND_SQFOOT") or "").strip(),
            "land_use": "Mobile home" if row["DOR_UC"].strip() in MOBILE_HOME else "Single family",
            "roof_material": material.get(pid),
            "lat": lat,
            "lon": lon,
        }


def manatee_permits(path: Path) -> Iterator[dict]:
    with path.open(newline="", encoding="latin-1") as fh:
        for r in csv.DictReader(fh):
            notes = " ".join(x.strip() for x in (r.get("PERMIT_NOTES1"), r.get("PERMIT_NOTES2"),
                                                  r.get("PERMIT_NOTES3")) if x and x.strip())
            desc = " | ".join(x for x in ((r.get("PERMIT_DESCRIPTION") or "").strip(), notes) if x)
            yield {
                # The same permit can cover several parcels: keep one row per parcel.
                "permit_number": f"{r['PERMIT_NUMBER'].strip()}:{r['PARID'].strip()}",
                "parcel_id": r["PARID"].strip(),
                "status": (r.get("PERMIT_STATUS") or "").strip() or None,
                "issue_date": (r.get("PERMIT_ISSUE_DATE") or r.get("BUILDING_FINAL_DATE")
                               or r.get("PERMIT_APPLICATION_DATE") or "").strip(),
                "permit_type": " | ".join(x.strip() for x in (r.get("PAO_TYPE_DESC"), r.get("PERMIT_TYPE"),
                                                             r.get("PERMIT_SUBTYPE")) if x and x.strip()),
                "pao_code": (r.get("PAO_TYPE_CODE") or "").strip().upper(),
                "description": desc,
                "address": (r.get("PROPERTY_ADDRESS") or "").strip(),
                "valuation": r.get("PERMIT_VALUE"),
            }


def manatee_category(row: dict) -> str | None:
    code = row.get("pao_code", "")
    if code in MANATEE_ROOF:
        return ROOF_REPLACEMENT
    if code in MANATEE_NEW:
        return NEW_CONSTRUCTION
    return None


# ---------- orchestration ----------

def load_counties(conn: sqlite3.Connection, counties: list[str], raw: Path, download: bool = True,
                  include_mobile_homes: bool = False) -> dict:
    unknown = [c for c in counties if c not in COUNTIES]
    if unknown:
        raise SystemExit(f"Unknown county: {', '.join(unknown)}. Known: {', '.join(COUNTIES)}")
    use_codes = SINGLE_FAMILY | (MOBILE_HOME if include_mobile_homes else set())
    report = {}
    for county in counties:
        _say(f"{COUNTIES[county]['name']} County:")
        files = fetch_county(county, raw) if download else existing_files(county, raw)
        if "nal" not in files:
            raise SystemExit(f"No downloaded tax roll for {county} in {raw / county}")
        _say("  loading homes...")
        result = {"homes": import_properties(conn, nal_homes(county, files, use_codes), county=county)["stats"]}
        if "permits" in files and county == "manatee":
            _say("  loading permits...")
            result["permits"] = import_permits(
                conn, manatee_permits(files["permits"]), source="manatee-pao", county=county,
                categorize=manatee_category, keep={ROOF_REPLACEMENT, ROOF_REPAIR, NEW_CONSTRUCTION},
            )["stats"]
        else:
            result["permits"] = "none published for this county"
        report[county] = result
    return report
