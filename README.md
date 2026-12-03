# Roof Lead Finder

Find homes with old roofs using public building-permit and property records, then
pick the neighborhoods worth sending direct mail to, so you don't spend mailers on
new construction or streets that were just reroofed.

![Dashboard](docs/dashboard.png)

**What it does**

- **Imports public data:** county assessor/parcel records (every home, plus year built) and
  city building permits (reroofs, new construction). It reads CSV exports, or pulls
  straight from Socrata and ArcGIS open-data portals, which most US cities and counties use.
- **Classifies permits:** reroof vs. roof repair vs. new home vs. other. Rooftop solar
  and HVAC permits mention "roof" but don't count as a reroof.
- **Estimates each roof's age** and says how it got the number (see below).
- **Ranks areas for mailing** by map grid, ZIP, subdivision, or USPS carrier route:
  share of homes with old roofs, new builds, recent reroofs, and cost per old-roof
  home reached. Each area gets a recommendation: **EDDM** (saturate the route),
  **Addressed list** (mail only the old-roof homes), or **Low priority**.
- **Exports** a mailing list CSV (owner name or "Current Resident", address, roof age,
  tier) and an area-ranking CSV for planning EDDM routes.

## Quick start

Requires Python 3.10+.

```bash
pip install -r requirements.txt
```

```bash
python -m roof_lead_finder demo
```

```bash
python -m roof_lead_finder serve
```

Open http://127.0.0.1:8000. The demo is a fictional city with six neighborhoods
from different building eras, including a 1970s subdivision, a hail-damaged area
that was mostly reroofed in 2021, and a brand-new subdivision.

## Getting real data

You need two kinds of records for your market. Both are usually free.

### 1. Property records (every home + year built), the most important

Your **county appraisal district / assessor** publishes parcel data with year built.
Search "*[county] appraisal district data download*" or "*[county] parcel data open data*".
Look for columns like situs address, year built, subdivision, owner name.

Filter the file to residential (single-family) parcels before importing if it
includes commercial property.

Without property records the tool only knows about homes that *have* a permit on
file, so it can't see the homes that never reroofed. Those are often your best leads.

### 2. Building permits (who reroofed, and when)

Search "*[city] building permits open data*". Many cities publish on Socrata
(`data.<city>.gov`) or ArcGIS Hub. Download as CSV, or fetch with the API (below).
The further back the records go, the better: a home with no reroof permit since
2000 has a roof at least 26 years old.

Most metros have several cities, each with its own permit portal. Import each one;
use `--source` to label them.

### Importing

In the dashboard, use **Import data**. Or from the command line:

```bash
python -m roof_lead_finder import-properties county_parcels.csv
```

```bash
python -m roof_lead_finder import-permits city_permits.csv --source "City of Example"
```

Columns are detected automatically from common names (`Issued Date`, `SITUS_ADDRESS`,
`YEAR_BUILT`, ...). The import prints which columns it used. If it guesses wrong, force one:

```bash
python -m roof_lead_finder import-permits permits.csv --map issue_date="Final Date" --map type_columns="Permit Type,Work Class"
```

Fields you can map — permits: `permit_number, address, street_number, street_name,
zip, city, state, issue_date, description, valuation, lat, lon, type_columns`.
Properties: `address, zip, city, state, year_built, neighborhood, carrier_route,
owner_name, owner_address, land_use, lat, lon`.

Re-importing updates existing records instead of duplicating them, so you can import
a later file that only adds carrier routes or owner names.

### Fetching from an open-data API

```bash
python -m roof_lead_finder fetch-socrata data.example.gov abcd-1234 --where "issue_date >= '2000-01-01'"
```

```bash
python -m roof_lead_finder fetch-arcgis "https://services.arcgis.com/XXXX/arcgis/rest/services/Parcels/FeatureServer/0" --kind properties
```

Set `SOCRATA_APP_TOKEN` for higher Socrata rate limits. Check each dataset's column
names on its portal page; a `--where` filter keeps large permit datasets manageable.

### Map coordinates

Homes need latitude/longitude for the map and the grid grouping (tables, ZIP and
subdivision grouping work without them). Most exports include coordinates. If yours
don't, this uses the free US Census Bureau geocoder:

```bash
python -m roof_lead_finder geocode --city "Example City" --state TX
```

## How roof age is estimated

Best evidence first:

| Situation | Estimated roof age | Confidence |
|---|---|---|
| Reroof permit on file | Years since the latest reroof permit | High |
| Built after permit records begin, no reroof permit | Years since built (original roof) | High |
| Built before records begin, no reroof permit | **At least** years since records begin, shown as "≥ 26" | Medium |
| Year built unknown, no reroof permit | At least years since records begin | Low |
| No permit data imported at all | Years since built (assumes original roof) | Low |

"Records begin" is detected from the permit data, ignoring a few mis-keyed ancient
dates. If you know the real start date, set `permit_coverage_start` in `config.json`.

Tiers, relative to your **old roof** threshold (default 18 years, adjustable in the dashboard):
**Hot** = 5+ years past it, **Old roof** = past it, **Getting close** = within 3 years,
**Newer roof**, **Unknown**. Homes built in the last 10 years are left out of mailing lists.

Unpermitted reroofs happen, so treat ages as estimates and confirm on site.

## Planning the mailing

- **EDDM (Every Door Direct Mail)** delivers to every address on a USPS carrier route,
  with no mailing list, at a low per-piece rate. It works where most homes on the route
  have old roofs.
- **Addressed mail** costs more per piece, but every piece goes to an old-roof home.

The dashboard compares the two for each area: EDDM wins when the share of old roofs
is above `EDDM cost ÷ addressed cost` (56% at the default $0.25 / $0.45). **Set both
costs to your real postage plus printing**: the defaults are placeholders and USPS
changes rates often.

Workflow:

1. Group by **Map grid** or **Neighborhood** to see where the old roofs are.
2. For **EDDM** areas, note the ZIPs and center coordinates from the ranking CSV and
   pick the matching carrier routes in the USPS EDDM online tool.
3. For **Addressed list** areas, click the area, choose the tiers to include, and download
   the mailing list. Give it to your printer or mail house; have them run it through
   CASS/NCOA address checks.
4. Optional: have your mail house add **carrier routes** to the full property list (most
   do this as part of CASS processing), re-import it, and group by **USPS carrier route**
   to rank the exact routes EDDM sells.

## Command reference

```text
python -m roof_lead_finder demo                 # load the fictional demo city (replaces data)
python -m roof_lead_finder import-properties F  # import assessor / parcel CSV
python -m roof_lead_finder import-permits F     # import building-permit CSV
python -m roof_lead_finder fetch-socrata DOMAIN DATASET [--kind properties] [--where SOQL]
python -m roof_lead_finder fetch-arcgis LAYER_URL [--kind properties] [--where SQL]
python -m roof_lead_finder geocode [--city C --state S]
python -m roof_lead_finder analyze              # rebuild roof estimates (imports do this)
python -m roof_lead_finder areas --group-by neighborhood --min-homes 25 [--csv out.csv]
python -m roof_lead_finder leads --out leads.csv [--group-by zip --area 75001] [--old-years 20]
python -m roof_lead_finder serve [--port 8000]
python -m roof_lead_finder reset                # delete all data
```

Settings live in `config.json` (copy `config.example.json`). Data is stored in
`data/roofleads.db` (SQLite); set `ROOF_DB` to put it elsewhere.

## Notes

- Check each data portal's terms of use. Some counties restrict commercial use of
  owner names from assessor data; if so, mail to "Current Resident" (the default when
  no owner name is imported).
- The map uses OpenStreetMap tiles, which need an internet connection.

## Development

```bash
python -m pytest
```

Code layout: `roof_lead_finder/` has `normalize.py` (address matching), `classify.py`
(permit types), `ingest.py` (CSV/API import), `analyze.py` (roof age),
`leads.py` (scoring and area ranking), `export.py`, `api.py` (web server), and
`sources/` (Socrata, ArcGIS, Census geocoder). The dashboard is in `web/`.
