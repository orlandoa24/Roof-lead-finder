from datetime import date

import pytest

from roof_lead_finder import db
from roof_lead_finder.analyze import analyze, estimate_roof
from roof_lead_finder.classify import (
    NEW_CONSTRUCTION, OTHER, ROOF_REPAIR, ROOF_REPLACEMENT, classify_permit,
)
from roof_lead_finder.config import Settings
from roof_lead_finder.export import leads_csv
from roof_lead_finder.ingest import detect_mapping, import_permits, import_properties
from roof_lead_finder import leads as leads_mod
from roof_lead_finder.leads import Filters, Params, grid_cell, query_homes, rank_areas, summary, tier_for
from roof_lead_finder.normalize import (
    address_key, is_attached, normalize_material, normalize_zip, owner_type, parse_date, parse_flag,
)
from roof_lead_finder.sources.census_geocoder import parse_response

TODAY = date(2026, 6, 1)


# ---------- address & date normalization ----------

@pytest.mark.parametrize("raw, key", [
    ("1234 North Oak Hollow Drive", "1234 N OAK HOLW DR"),
    ("1234 N. Oak Hollow Dr., Austin, TX 78701", "1234 N OAK HOLW DR"),
    ("1234 n oak hollow dr apt 2", "1234 N OAK HOLW DR"),
    ("1234 N OAK HOLLOW DR #2B", "1234 N OAK HOLW DR"),
    ("1200-1204 Main Street", "1200 MAIN ST"),
    ("55 First Avenue TX 75001", "55 1ST AVE"),
    ("", ""),
])
def test_address_key(raw, key):
    assert address_key(raw) == key


def test_parse_date_formats():
    assert parse_date("2019-03-04T00:00:00.000") == date(2019, 3, 4)
    assert parse_date("03/04/2019") == date(2019, 3, 4)
    assert parse_date("3/4/19") == date(2019, 3, 4)
    assert parse_date("2019-03-04") == date(2019, 3, 4)
    assert parse_date(1551657600000) == date(2019, 3, 4)  # ArcGIS epoch ms
    assert parse_date("Mar 4, 2019") == date(2019, 3, 4)
    assert parse_date("not a date") is None


def test_normalize_zip():
    assert normalize_zip("78701-1234") == "78701"
    assert normalize_zip(2134) == "02134"
    assert normalize_zip(None) == ""


@pytest.mark.parametrize("raw, material", [
    ("Asphalt/Fiberglass Shingle", "shingle"),
    ("Concrete Tile", "tile"),
    ("Clay tile", "tile"),
    ("Metal - Standing Seam", "metal"),
    ("Built-up / tar & gravel", "flat"),
    ("Thatch", "other"),
    ("", None),
    (None, None),
])
def test_normalize_material(raw, material):
    assert normalize_material(raw) == material


# ---------- permit classification ----------

@pytest.mark.parametrize("texts, expected", [
    (("Roofing", "Residential reroof, tear off comp shingles"), ROOF_REPLACEMENT),
    (("Building", "RE-ROOF 28 SQ"), ROOF_REPLACEMENT),
    (("Roofing",), ROOF_REPLACEMENT),
    (("Building", "Replace existing roof with metal"), ROOF_REPLACEMENT),
    (("Building", "Install new architectural shingles"), ROOF_REPLACEMENT),
    (("Roofing", "Roof repair - patch leak"), ROOF_REPAIR),
    (("Electrical", "Install 7.2 kW roof mounted solar PV"), OTHER),
    (("Electrical", "Solar PV install with reroof"), ROOF_REPLACEMENT),
    (("Mechanical", "Replace rooftop unit"), OTHER),
    (("Building", "Waterproofing of foundation"), OTHER),
    (("Residential", "New", "New single family residence"), NEW_CONSTRUCTION),
    (("Residential Building", "New", ""), NEW_CONSTRUCTION),
    (("Plumbing", "Water heater"), OTHER),
    (("Building", "Screen room addition with roof"), OTHER),
    (("Roofing", "Pool cage / screen roof"), OTHER),
    (("Mechanical", "Change out A/C condenser on roof"), OTHER),
    (("Roof", "Reroof over existing shingles"), ROOF_REPLACEMENT),
    ((None, None), OTHER),
])
def test_classify(texts, expected):
    assert classify_permit(*texts) == expected


# ---------- roof age estimation ----------

def test_reroof_permit_wins():
    est = estimate_roof(1975, date(2005, 6, 1), None, date(1998, 1, 1), TODAY)
    assert est["confidence"] == "high" and est["roof_year"] == 2005
    assert est["roof_age"] == pytest.approx(21.0, abs=0.1)
    assert est["age_is_minimum"] == 0


def test_original_roof_after_records_begin():
    est = estimate_roof(2004, None, None, date(1998, 1, 1), TODAY)
    assert est["confidence"] == "high" and est["roof_year"] == 2004
    assert est["roof_age"] == pytest.approx(21.9, abs=0.1)


def test_old_house_gets_minimum_age():
    est = estimate_roof(1960, None, None, date(2000, 1, 1), TODAY)
    assert est["age_is_minimum"] == 1 and est["confidence"] == "medium"
    assert est["roof_age"] == pytest.approx(26.4, abs=0.1)


def test_no_permit_data_uses_house_age():
    est = estimate_roof(1990, None, None, None, TODAY)
    assert est["confidence"] == "low" and est["roof_age"] == pytest.approx(35.9, abs=0.1)


def test_new_construction_permit_supplies_year_built():
    est = estimate_roof(None, None, date(2020, 3, 1), date(1998, 1, 1), TODAY)
    assert est["roof_year"] == 2020 and est["confidence"] == "high"


def test_reroof_before_build_is_ignored():
    # A reroof permit older than the house (lot was rebuilt) doesn't apply.
    est = estimate_roof(2015, date(2005, 1, 1), None, date(1998, 1, 1), TODAY)
    assert est["roof_year"] == 2015


def test_tiers():
    assert tier_for(None, 18) == "unknown"
    assert tier_for(24, 18) == "hot"
    assert tier_for(18, 18) == "warm"
    assert tier_for(16, 18) == "watch"
    assert tier_for(5, 18) == "newer"


def test_grid_cells_are_stable():
    a, bounds = grid_cell(32.81, -97.04, 0.0045)
    b, _ = grid_cell(32.8101, -97.0401, 0.0045)
    assert a == b
    (s, w), (n, e) = bounds
    assert s <= 32.81 <= n and w <= -97.04 <= e


# ---------- end to end ----------

@pytest.fixture
def conn():
    leads_mod._CALIBRATION_CACHE.clear()
    c = db.connect(":memory:")
    yield c
    c.close()


def settings(**kw):
    return Settings(db_path=":memory:", as_of=TODAY.isoformat(), **kw)


def all_homes(conn, params, **filters):
    return query_homes(conn, params, Filters(**filters))[1]


PARCELS = [
    {"SITUS_ADDRESS": "100 Oak Street", "SITUS_ZIP": "75001", "YEAR_BUILT": "1975",
     "SUBDIVISION": "OLDTOWN", "Latitude": "32.80", "Longitude": "-97.00", "OWNER_NAME": "A Smith"},
    {"SITUS_ADDRESS": "102 Oak Street", "SITUS_ZIP": "75001", "YEAR_BUILT": "1975",
     "SUBDIVISION": "OLDTOWN", "Latitude": "32.8001", "Longitude": "-97.00", "OWNER_NAME": ""},
    {"SITUS_ADDRESS": "104 Oak Street", "SITUS_ZIP": "75001", "YEAR_BUILT": "1976",
     "SUBDIVISION": "OLDTOWN", "Latitude": "32.8002", "Longitude": "-97.00"},
    {"SITUS_ADDRESS": "5 New Lane", "SITUS_ZIP": "75002", "YEAR_BUILT": "2022",
     "SUBDIVISION": "NEWBUILD", "Latitude": "32.90", "Longitude": "-97.10"},
    {"SITUS_ADDRESS": "7 New Lane", "SITUS_ZIP": "75002", "YEAR_BUILT": "2023",
     "SUBDIVISION": "NEWBUILD", "Latitude": "32.9001", "Longitude": "-97.10"},
]
PERMITS = [
    {"Permit Num": "1", "Issued Date": "01/15/2000", "Permit Type": "Plumbing",
     "Description": "water heater", "Original Address 1": "100 OAK ST, DEMO, TX 75001"},
    {"Permit Num": "2", "Issued Date": "06/01/2021", "Permit Type": "Roofing",
     "Description": "Reroof, tear off", "Original Address 1": "104 OAK ST, DEMO, TX 75001"},
    {"Permit Num": "3", "Issued Date": "06/01/2004", "Permit Type": "Roofing",
     "Description": "Reroof", "Original Address 1": "900 ELM ST, DEMO, TX 75001",
     "Latitude": "32.81", "Longitude": "-97.01"},
]


def test_mapping_detection():
    m = detect_mapping(PERMITS[0].keys(), "permits")
    assert m["permit_number"] == "Permit Num"
    assert m["issue_date"] == "Issued Date"
    assert m["address"] == "Original Address 1"
    assert m["type_columns"] == ["Permit Type"]
    m = detect_mapping(PARCELS[0].keys(), "properties")
    assert m["year_built"] == "YEAR_BUILT" and m["neighborhood"] == "SUBDIVISION"


def test_end_to_end(conn):
    s = settings()
    import_properties(conn, PARCELS)
    res = import_permits(conn, PERMITS, source="test")
    assert res["stats"]["roof_replacement"] == 2
    result = analyze(conn, s)
    assert result["matched"] == 1          # 104 Oak St reroof
    # 900 Elm St isn't on the property roll (e.g. a condo or commercial parcel when
    # the roll is single-family homes), so it isn't turned into a lead.
    assert result["created"] == 0
    assert result["coverage_start"] == "2000-01-15"
    assert result["coverage"] == {"": "2000-01-15"}

    params = Params.from_settings(s)
    homes = {h["address"]: h for h in all_homes(conn, params)}
    assert homes["100 Oak Street"]["age_is_minimum"] == 1   # built 1975, no reroof since 2000
    assert homes["100 Oak Street"]["tier"] == "hot"
    assert homes["104 Oak Street"]["tier"] == "newer"        # reroofed 2021
    assert homes["104 Oak Street"]["recent_reroof"]
    assert homes["5 New Lane"]["is_new_build"]

    areas = rank_areas(conn, params, "neighborhood", min_homes=1)
    assert [a["id"] for a in areas] == ["OLDTOWN", "NEWBUILD"]
    old = areas[0]
    assert old["homes"] == 3 and old["old_roofs"] == 2 and old["recent_reroofs"] == 1
    assert old["recommendation"] == "EDDM"                   # 67% >= 0.25/0.45
    assert areas[1]["recommendation"] == "Low priority" and areas[1]["new_builds"] == 2

    leads = all_homes(conn, params, min_age=params.old_roof_years, exclude_new_builds=True)
    assert {h["address"] for h in leads} == {"100 Oak Street", "102 Oak Street"}
    csv_text = leads_csv(leads)
    assert "A Smith" in csv_text and "Current Resident" in csv_text


def test_reimport_updates_instead_of_duplicating(conn):
    s = settings()
    import_properties(conn, PARCELS)
    import_properties(conn, [{"Address": "100 OAK ST", "Zip": "75001", "Carrier Route": "C012"}])
    analyze(conn, s)
    rows = conn.execute("SELECT * FROM properties WHERE address_key = '100 OAK ST'").fetchall()
    assert len(rows) == 1
    assert rows[0]["carrier_route"] == "C012" and rows[0]["year_built"] == 1975


def test_reanalyze_is_idempotent(conn):
    s = settings()
    import_properties(conn, PARCELS)
    import_permits(conn, PERMITS, source="test")
    first = analyze(conn, s)
    second = analyze(conn, s)
    assert first == second
    assert conn.execute("SELECT COUNT(*) FROM properties").fetchone()[0] == 5


def test_permit_only_mode(conn):
    import_permits(conn, PERMITS, source="test")
    analyze(conn, settings())
    homes = all_homes(conn, Params.from_settings(settings()))
    assert {h["address"] for h in homes} == {
        "104 OAK ST, DEMO, TX 75001", "900 ELM ST, DEMO, TX 75001"}


def test_carrier_route_grouping(conn):
    import_properties(conn, [dict(p, CRRT="C001") for p in PARCELS])
    analyze(conn, settings())
    params = Params.from_settings(settings())
    areas = rank_areas(conn, params, "carrier_route")
    assert {a["id"] for a in areas} == {"75001-C001", "75002-C001"}


def test_census_response_parsing():
    text = ('"1","100 OAK ST, DEMO, TX, 75001","Match","Exact","100 OAK ST, DEMO, TX, 75001",'
            '"-97.0001,32.8001","123","L"\n'
            '"2","9 NOWHERE, DEMO, TX, 75001","No_Match"\n')
    assert parse_response(text) == {"1": (32.8001, -97.0001)}


def test_demo_generates_ranked_neighborhoods(conn, tmp_path):
    from roof_lead_finder.demo import generate
    from roof_lead_finder.ingest import read_csv

    parcels, permits = generate(tmp_path, today=TODAY)
    import_properties(conn, read_csv(parcels))
    import_permits(conn, read_csv(permits), source="demo")
    s = settings()
    analyze(conn, s)
    params = Params.from_settings(s)
    areas = rank_areas(conn, params, "neighborhood")
    order = [a["id"] for a in areas]
    assert order[-1] == "CEDAR PARK ESTATES"          # new construction ranks last
    assert set(order[:2]) == {"MAPLE RIDGE", "OAK HOLLOW"}


# ---------- several counties, parcel IDs, calibration ----------

def county_homes(county, n, built, prefix):
    return [{"PARCEL_ID": f"{prefix}-{i:04d}", "SITUS_ADDRESS": f"{i} {prefix} Way", "SITUS_ZIP": "34200",
             "YEAR_BUILT": str(built), "SUBDIVISION": f"{prefix} {built}", "Roof Cover": "Asphalt Shingle",
             "Latitude": "27.3", "Longitude": "-82.5"} for i in range(n)]


def test_parcel_matching_and_calibration(conn):
    s = settings(old_roof_years=15, permit_coverage={"manatee": "1995-01-01"})
    # Permit county: 100 homes built 1985, 90 of them reroofed in 2018; 40 built 2008, none reroofed.
    import_properties(conn, county_homes("manatee", 100, 1985, "M85") + county_homes("manatee", 40, 2008, "M08"),
                      county="manatee")
    permits = [{"Permit Number": f"R{i}", "PARID": f"M85{i:04d}", "Issue Date": "2018-05-01",
                "Permit Type": "Reroof", "Status": "Finaled"} for i in range(90)]
    permits.append({"Permit Number": "X1", "PARID": "M85-0095", "Issue Date": "2019-01-01",
                    "Permit Type": "Reroof", "Status": "Void"})
    res = import_permits(conn, permits, source="t", county="manatee")
    assert res["stats"]["skipped_canceled"] == 1
    # No-permit county: the same build periods.
    import_properties(conn, county_homes("sarasota", 50, 1985, "S85") + county_homes("sarasota", 50, 2008, "S08"),
                      county="sarasota")
    result = analyze(conn, s)
    assert result["matched"] == 90 and set(result["coverage"]) == {"manatee"}

    params = Params.from_settings(s)
    calib = leads_mod.calibration(conn, params)
    rows = {(b, x): p for b, x, p in calib["rows"]}
    assert rows[(1985, 0.0)] == pytest.approx(0.10)   # 10 of 100 still on the 1985 roof
    assert rows[(2005, 0.0)] == pytest.approx(1.0)    # 2008 roofs are 18 yrs old in 2026

    sar = all_homes(conn, params, county="sarasota")
    assert {round(h["p_old"], 2) for h in sar} == {0.10, 1.0}
    assert all(h["roof_material"] == "shingle" for h in sar)
    assert all(h["p_old"] is None for h in all_homes(conn, params, county="manatee"))

    # Area counts for the no-permit county are expected values, not raw counts.
    by_county = {a["id"]: a for a in rank_areas(conn, params, "county", min_homes=1)}
    assert by_county["sarasota"]["old_roofs"] == 55      # 50 * 0.10 + 50 * 1.0
    assert by_county["manatee"]["old_roofs"] == 50       # 10 + 40, verified
    assert by_county["sarasota"]["estimated_homes"] == 100

    # A min-likelihood filter drops the 1985 Sarasota homes (10% chance).
    likely = all_homes(conn, params, county="sarasota", min_likelihood=0.25)
    assert len(likely) == 50 and all(h["year_built"] == 2008 for h in likely)

    s_sum = summary(conn, params, "sarasota")
    assert s_sum["homes"] == 100 and s_sum["old_roofs"] == 55 and s_sum["hot_verified"] == 0


def test_tile_roofs_get_a_longer_threshold(conn):
    s = settings(old_roof_years=15, material_extra_years={"tile": 10})
    rows = county_homes("x", 2, 2006, "T")
    rows[0]["Roof Cover"] = "Concrete Tile"
    import_properties(conn, rows, county="x")
    analyze(conn, s)
    homes = {h["roof_material"]: h for h in all_homes(conn, Params.from_settings(s))}
    assert homes["tile"]["threshold"] == 25 and not homes["tile"]["is_old"]
    assert homes["shingle"]["threshold"] == 15 and homes["shingle"]["is_old"]


# ---------- owners: who gets the letter ----------

@pytest.mark.parametrize("name, kind", [
    ("SMITH JOHN & MARY", "person"),
    ("JONES FAMILY TRUST", "person"),
    ("PROGRESS RESIDENTIAL BORROWER", "company"),
    ("IH6 PROPERTY FLORIDA LP", "company"),
    ("SUNSHINE RENTALS LLC", "company"),
    ("", None),
])
def test_owner_type(name, kind):
    assert owner_type(name) == kind


def test_attached_and_flags():
    assert is_attached("LEXINGTON TOWNHOMES", 5000) == 1
    assert is_attached("SPANISH POINT VILLAS", None) == 1
    assert is_attached("VILLAGE GREEN", 9000) == 0
    assert is_attached("OAK HOLLOW", 2200) == 1          # tiny lot: attached
    assert [parse_flag(v) for v in ("Y", "N", "50000", "0", "", None)] == [1, 0, 1, 0, None, None]


def owner_rows():
    base = {"SITUS_ZIP": "34232", "YEAR_BUILT": "1990", "SUBDIVISION": "PALM ACRES",
            "Latitude": "27.3", "Longitude": "-82.5", "Lot SqFt": "8000"}
    rows = [
        # Owner lives there.
        dict(base, SITUS_ADDRESS="1 Palm Dr", OWNER_NAME="DOE JANE", HOMESTEAD="Y",
             MAIL_ADDRESS="1 PALM DR", MAIL_CITY="SARASOTA", MAIL_STATE="FL", MAIL_ZIP="34232"),
        # Landlord living in Ohio: the letter goes to Ohio.
        dict(base, SITUS_ADDRESS="2 Palm Dr", OWNER_NAME="ROE RICHARD", HOMESTEAD="N",
             MAIL_ADDRESS="77 LAKE RD", MAIL_CITY="DAYTON", MAIL_STATE="OH", MAIL_ZIP="45402"),
        # Rental company.
        dict(base, SITUS_ADDRESS="3 Palm Dr", OWNER_NAME="SUNSHINE RENTALS LLC", HOMESTEAD="N",
             MAIL_ADDRESS="PO BOX 1", MAIL_CITY="DALLAS", MAIL_STATE="TX", MAIL_ZIP="75201"),
        # Townhome: the HOA likely owns the roof decision.
        dict(base, SITUS_ADDRESS="4 Palm Dr", OWNER_NAME="POE ANN", HOMESTEAD="Y", **{"Lot SqFt": "2100"}),
    ]
    return rows


def test_mailing_list_goes_to_owners(conn):
    s = settings()
    import_properties(conn, owner_rows(), county="sarasota")
    analyze(conn, s)
    params = Params.from_settings(s)
    everyone = {h["address"]: h for h in all_homes(conn, params)}
    assert everyone["1 Palm Dr"]["occupancy"] == "owner"
    assert everyone["2 Palm Dr"]["occupancy"] == "absentee"
    assert everyone["3 Palm Dr"]["occupancy"] == "company"
    assert everyone["4 Palm Dr"]["attached"]

    leads = all_homes(conn, params, occupancy=["owner", "absentee"], skip_attached=True)
    assert {h["address"] for h in leads} == {"1 Palm Dr", "2 Palm Dr"}
    text = leads_csv(leads)
    assert "77 LAKE RD,DAYTON,OH,45402,2 Palm Dr" in text      # envelope: the owner's own address
    assert "Lives elsewhere" in text

    only_residents = all_homes(conn, params, occupancy=["owner"], skip_attached=True)
    assert [h["address"] for h in only_residents] == ["1 Palm Dr"]


def test_big_landlords_count_as_companies(conn):
    s = settings()
    rows = [{"SITUS_ADDRESS": f"{i} Elm St", "SITUS_ZIP": "34232", "YEAR_BUILT": "1990",
             "OWNER_NAME": "SMITH JOHN", "HOMESTEAD": "N"} for i in range(1, 12)]
    import_properties(conn, rows)
    analyze(conn, s)
    homes = all_homes(conn, Params.from_settings(s))
    assert {h["occupancy"] for h in homes} == {"company"}


def test_area_recommendations_account_for_owners(conn):
    s = settings()
    rows = []
    for i in range(10):   # Old roofs, all lived in by owners: EDDM.
        rows.append({"SITUS_ADDRESS": f"{i} Oak St", "SITUS_ZIP": "34232", "YEAR_BUILT": "1990",
                     "SUBDIVISION": "OWNERS GLEN", "OWNER_NAME": f"OWNER {i}", "HOMESTEAD": "Y"})
    for i in range(10):   # Same roofs, but a townhome community: HOA.
        rows.append({"SITUS_ADDRESS": f"{i} Bay Ct", "SITUS_ZIP": "34232", "YEAR_BUILT": "1990",
                     "SUBDIVISION": "BAYSIDE TOWNHOMES", "OWNER_NAME": f"TH OWNER {i}", "HOMESTEAD": "Y"})
    for i in range(10):   # Same roofs, all rentals: addressed letters to the landlords.
        rows.append({"SITUS_ADDRESS": f"{i} Pine Rd", "SITUS_ZIP": "34232", "YEAR_BUILT": "1990",
                     "SUBDIVISION": "PINE RENTALS", "OWNER_NAME": f"LANDLORD {i}", "HOMESTEAD": "N",
                     "MAIL_ADDRESS": "1 MAIN ST", "MAIL_CITY": "TAMPA", "MAIL_STATE": "FL", "MAIL_ZIP": "33601"})
    import_properties(conn, rows)
    analyze(conn, s)
    areas = {a["id"]: a for a in rank_areas(conn, Params.from_settings(s), "neighborhood", min_homes=1)}
    assert areas["OWNERS GLEN"]["recommendation"] == "EDDM"
    assert areas["BAYSIDE TOWNHOMES"]["recommendation"] == "HOA"
    assert areas["PINE RENTALS"]["recommendation"] == "Addressed list"
    assert areas["PINE RENTALS"]["old_owner_occupied"] == 0 and areas["PINE RENTALS"]["mail_list"] == 10
    assert areas["BAYSIDE TOWNHOMES"]["rank"] == 3
