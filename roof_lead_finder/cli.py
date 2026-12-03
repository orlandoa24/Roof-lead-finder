"""Command line interface: ``python -m roof_lead_finder <command>``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import db
from .analyze import analyze
from .config import PROJECT_ROOT, load_settings
from .export import areas_csv, leads_csv
from .ingest import import_permits, import_properties, read_csv
from .leads import GROUP_BYS, Filters, Params, query_homes, rank_areas


def _overrides(pairs: list[str] | None) -> dict:
    out = {}
    for pair in pairs or []:
        field, _, column = pair.partition("=")
        if not column:
            sys.exit(f"--map expects field=Column, got {pair!r}")
        out[field.strip()] = column.strip()
    return out


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def load_demo(conn, settings) -> dict:
    from .demo import generate

    db.reset(conn)
    parcels, permits = generate(PROJECT_ROOT / "data" / "demo", today=settings.today)
    result = {
        "properties": import_properties(conn, read_csv(parcels))["stats"],
        "permits": import_permits(conn, read_csv(permits), source="demo")["stats"],
    }
    result["analysis"] = analyze(conn, settings)
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="roof_lead_finder", description=__doc__)
    parser.add_argument("--config", help="path to config.json")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo", help="load a fictional demo city (replaces all data)")

    p = sub.add_parser("florida", help="download and load Florida counties from state and county "
                                       "property appraiser data (e.g. sarasota,manatee,charlotte,desoto)")
    p.add_argument("--counties", default="sarasota,manatee,charlotte,desoto")
    p.add_argument("--include-mobile-homes", action="store_true",
                   help="also load mobile homes (single-family homes only by default)")
    p.add_argument("--raw-dir", help="where downloads are kept (default: data/raw)")
    p.add_argument("--no-download", action="store_true", help="only use files already downloaded")

    p = sub.add_parser("import-permits", help="import a building-permit CSV")
    p.add_argument("csv")
    p.add_argument("--county", default="", help="county these permits cover, e.g. sarasota")
    p.add_argument("--source", default=None, help="label for this dataset (default: file name)")
    p.add_argument("--map", action="append", metavar="FIELD=COLUMN",
                   help="force a column, e.g. --map issue_date='Issued Date'. "
                        "Use type_columns=ColA,ColB for the permit type columns.")

    p = sub.add_parser("import-properties", help="import an assessor / parcel CSV")
    p.add_argument("csv")
    p.add_argument("--county", default="", help="county these homes are in, e.g. sarasota")
    p.add_argument("--map", action="append", metavar="FIELD=COLUMN")

    p = sub.add_parser("fetch-socrata", help="download permits or parcels from a Socrata portal")
    p.add_argument("domain", help="e.g. data.austintexas.gov")
    p.add_argument("dataset", help="dataset id, e.g. abcd-1234")
    p.add_argument("--kind", choices=["permits", "properties"], default="permits")
    p.add_argument("--where", help="SoQL filter")
    p.add_argument("--limit", type=int)
    p.add_argument("--map", action="append", metavar="FIELD=COLUMN")

    p = sub.add_parser("fetch-arcgis", help="download permits or parcels from an ArcGIS layer")
    p.add_argument("layer_url", help=".../FeatureServer/0")
    p.add_argument("--kind", choices=["permits", "properties"], default="permits")
    p.add_argument("--where", default="1=1")
    p.add_argument("--limit", type=int)
    p.add_argument("--map", action="append", metavar="FIELD=COLUMN")

    p = sub.add_parser("geocode", help="add coordinates to homes missing them (US Census geocoder)")
    p.add_argument("--city")
    p.add_argument("--state")
    p.add_argument("--limit", type=int)

    sub.add_parser("analyze", help="match permits to homes and estimate roof ages")

    p = sub.add_parser("areas", help="rank neighborhoods / areas for mailing")
    p.add_argument("--group-by", choices=GROUP_BYS, default="grid")
    p.add_argument("--min-homes", type=int, default=25)
    p.add_argument("--old-years", type=int)
    p.add_argument("--county")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--csv", help="write the full ranking to this CSV file")

    p = sub.add_parser("leads", help="export an addressed mailing list of old-roof homes")
    p.add_argument("--out", default="leads.csv")
    p.add_argument("--old-years", type=int)
    p.add_argument("--min-age", type=float, help="default: homes in the hot and old-roof tiers")
    p.add_argument("--group-by", choices=GROUP_BYS)
    p.add_argument("--area", help="area id from the 'areas' command")
    p.add_argument("--county")
    p.add_argument("--include-new-builds", action="store_true")
    p.add_argument("--owners", default="owner,absentee",
                   help="owner kinds to include: owner (lives there), absentee (lives elsewhere), "
                        "company, or 'all' (default: owner,absentee)")
    p.add_argument("--include-townhomes", action="store_true",
                   help="also include townhomes / villas, whose roofs are often the HOA's")

    p = sub.add_parser("serve", help="start the web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)

    sub.add_parser("reset", help="delete all imported data")

    args = parser.parse_args(argv)
    settings = load_settings(args.config)

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return

    conn = db.connect(settings.db_path)

    if args.cmd == "demo":
        _print(load_demo(conn, settings))
    elif args.cmd == "reset":
        db.reset(conn)
        print("All data deleted.")
    elif args.cmd == "import-permits":
        result = import_permits(conn, read_csv(args.csv), source=args.source or Path(args.csv).stem,
                                overrides=_overrides(args.map), county=args.county.lower())
        _print(result)
        _print({"analysis": analyze(conn, settings)})
    elif args.cmd == "import-properties":
        result = import_properties(conn, read_csv(args.csv), overrides=_overrides(args.map),
                                   county=args.county.lower())
        _print(result)
        _print({"analysis": analyze(conn, settings)})
    elif args.cmd in ("fetch-socrata", "fetch-arcgis"):
        if args.cmd == "fetch-socrata":
            from .sources import socrata
            rows = socrata.fetch(args.domain, args.dataset, where=args.where, limit=args.limit)
            source = f"{args.domain}/{args.dataset}"
        else:
            from .sources import arcgis
            rows = arcgis.fetch(args.layer_url, where=args.where, limit=args.limit)
            source = args.layer_url
        if args.kind == "permits":
            result = import_permits(conn, rows, source=source, overrides=_overrides(args.map))
        else:
            result = import_properties(conn, rows, overrides=_overrides(args.map))
        _print(result)
        _print({"analysis": analyze(conn, settings)})
    elif args.cmd == "geocode":
        from .sources.census_geocoder import geocode_missing
        _print(geocode_missing(conn, args.city, args.state, args.limit))
    elif args.cmd == "florida":
        from .sources import florida
        cfg = Path(args.config) if args.config else PROJECT_ROOT / "config.json"
        if not cfg.exists():
            cfg.write_text(json.dumps(florida.FLORIDA_SETTINGS, indent=2) + "\n")
            print(f"Wrote Florida defaults to {cfg} (old roof: 15 yrs shingle, 25 tile, 30 metal).")
            settings = load_settings(cfg)
        raw = Path(args.raw_dir) if args.raw_dir else PROJECT_ROOT / "data" / "raw"
        counties = [c.strip().lower() for c in args.counties.split(",") if c.strip()]
        print("Downloading and loading county data. This takes 5-15 minutes the first time.",
              file=sys.stderr, flush=True)
        _print(florida.load_counties(conn, counties, raw, download=not args.no_download,
                                     include_mobile_homes=args.include_mobile_homes))
        print("Estimating roof ages...", file=sys.stderr, flush=True)
        _print({"analysis": analyze(conn, settings)})
        print("Done. Start the portal with: python3 -m roof_lead_finder serve", file=sys.stderr)
    elif args.cmd == "analyze":
        _print(analyze(conn, settings))
    elif args.cmd == "areas":
        params = Params.from_settings(settings, old_roof_years=args.old_years)
        areas = rank_areas(conn, params, args.group_by, args.min_homes, args.county)
        if args.csv:
            Path(args.csv).write_text(areas_csv(areas))
            print(f"Wrote {len(areas)} areas to {args.csv}")
        print(f"{'#':>3}  {'Area':<34} {'Homes':>6} {'Old':>5} {'To mail':>7} {'Owner-occ':>9}  Recommendation")
        for a in areas[: args.top]:
            occ = f"{a['owner_occupied_share']:.0%}" if a["owner_occupied_share"] is not None else "-"
            print(f"{a['rank']:>3}  {str(a['label'])[:34]:<34} {a['homes']:>6} {a['old_roofs']:>5} "
                  f"{a['mail_list']:>7} {occ:>9}  {a['recommendation']}")
    elif args.cmd == "leads":
        params = Params.from_settings(settings, old_roof_years=args.old_years)
        tiers = None if args.min_age is not None else ["hot", "warm"]
        _, leads = query_homes(conn, params, Filters(
            county=args.county, group_by=args.group_by, area=args.area, min_age=args.min_age,
            tiers=tiers, exclude_new_builds=not args.include_new_builds,
            occupancy=None if args.owners == "all" else [o for o in args.owners.split(",") if o],
            skip_attached=not args.include_townhomes))
        Path(args.out).write_text(leads_csv(leads))
        print(f"Wrote {len(leads)} leads to {args.out}")


if __name__ == "__main__":
    main()
