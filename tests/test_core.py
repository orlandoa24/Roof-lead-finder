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
from roof_lead_finder.leads import Params, filter_leads, grid_cell, load_homes, rank_areas, tier_for
from roof_lead_finder.normalize import address_key, normalize_zip, parse_date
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
    c = db.connect(":memory:")
    yield c
    c.close()


def settings(**kw):
    return Settings(db_path=":memory:", as_of=TODAY.isoformat(), **kw)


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
    assert result["created"] == 1          # 900 Elm St has no parcel: created from permit
    assert result["coverage_start"] == "2000-01-15"

    params = Params.from_settings(s)
    homes = {h["address"]: h for h in load_homes(conn, params)}
    assert homes["100 Oak Street"]["age_is_minimum"] == 1   # built 1975, no reroof since 2000
    assert homes["100 Oak Street"]["tier"] == "hot"
    assert homes["104 Oak Street"]["tier"] == "newer"        # reroofed 2021
    assert homes["104 Oak Street"]["recent_reroof"]
    assert homes["900 ELM ST, DEMO, TX 75001"]["roof_year"] == 2004
    assert homes["5 New Lane"]["is_new_build"]

    areas = rank_areas(list(homes.values()), params, "neighborhood", min_homes=1)
    assert [a["id"] for a in areas] == ["OLDTOWN", "NEWBUILD"]
    old = areas[0]
    assert old["homes"] == 3 and old["old_roofs"] == 2 and old["recent_reroofs"] == 1
    assert old["recommendation"] == "EDDM"                   # 67% >= 0.25/0.45
    assert areas[1]["recommendation"] == "Low priority" and areas[1]["new_builds"] == 2

    leads = filter_leads(list(homes.values()), min_age=params.old_roof_years)
    assert {h["address"] for h in leads} == {"100 Oak Street", "102 Oak Street", "900 ELM ST, DEMO, TX 75001"}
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
    assert conn.execute("SELECT COUNT(*) FROM properties").fetchone()[0] == 6


def test_permit_only_mode(conn):
    import_permits(conn, PERMITS, source="test")
    analyze(conn, settings())
    homes = load_homes(conn, Params.from_settings(settings()))
    assert {h["address"] for h in homes} == {
        "104 OAK ST, DEMO, TX 75001", "900 ELM ST, DEMO, TX 75001"}


def test_carrier_route_grouping(conn):
    import_properties(conn, [dict(p, CRRT="C001") for p in PARCELS])
    analyze(conn, settings())
    params = Params.from_settings(settings())
    areas = rank_areas(load_homes(conn, params), params, "carrier_route")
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
    areas = rank_areas(load_homes(conn, params), params, "neighborhood")
    order = [a["id"] for a in areas]
    assert order[-1] == "CEDAR PARK ESTATES"          # new construction ranks last
    assert set(order[:2]) == {"MAPLE RIDGE", "OAK HOLLOW"}
