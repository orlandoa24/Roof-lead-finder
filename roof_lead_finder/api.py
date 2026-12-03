"""Web API and dashboard server (FastAPI)."""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import db
from .analyze import analyze
from .config import PROJECT_ROOT, Settings, load_settings
from .export import areas_csv, leads_csv
from .ingest import import_permits, import_properties, read_csv_bytes
from .leads import GROUP_BYS, MAIL_OWNERS, Filters, Params, query_homes, rank_areas, summary

WEB_DIR = PROJECT_ROOT / "web"
MAX_MAP_POINTS = 8_000
LEAD_FIELDS = ("id", "address", "city", "state", "zip", "lat", "lon", "year_built", "neighborhood",
               "carrier_route", "owner_name", "county", "roof_material", "last_roof_date", "roof_age",
               "age_is_minimum", "confidence", "basis", "tier", "score", "is_new_build", "roof_permits",
               "p_old", "threshold", "occupancy", "attached", "owner_address", "owner_city", "owner_state",
               "owner_homes")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    conn = db.connect(settings.db_path)
    lock = threading.Lock()
    cache: dict = {}
    app = FastAPI(title="Roof Lead Finder")

    def params(old_years: int | None, eddm_cost: float | None = None,
               addressed_cost: float | None = None) -> Params:
        return Params.from_settings(settings, old_roof_years=old_years, eddm_cost_per_piece=eddm_cost,
                                    addressed_cost_per_piece=addressed_cost)

    def check_group(group_by: str | None) -> None:
        if group_by and group_by not in GROUP_BYS:
            raise HTTPException(400, f"group_by must be one of {', '.join(GROUP_BYS)}")

    def cached(key, fn):
        with lock:
            # A CLI import in another process re-runs the analysis: start fresh.
            key = (db.get_meta(conn, "analysis_id"), *key)
            if key not in cache:
                if len(cache) > 200:
                    cache.clear()
                cache[key] = fn()
            return cache[key]

    def tiers_of(tiers: str | None) -> list[str]:
        return [t for t in (tiers or "").split(",") if t]

    def owners_of(owners: str | None) -> list[str] | None:
        """Owner kinds for a mailing list: default the owners, wherever they live; 'all' for everyone."""
        if owners == "all":
            return None
        return tiers_of(owners) or list(MAIL_OWNERS)

    @app.get("/api/summary")
    def get_summary(old_years: int | None = None, county: str | None = None):
        p = params(old_years)
        return cached(("summary", p, county), lambda: summary(conn, p, county or None))

    @app.get("/api/areas")
    def get_areas(group_by: str = "grid", min_homes: int = 25, old_years: int | None = None,
                  eddm_cost: float | None = None, addressed_cost: float | None = None,
                  county: str | None = None):
        check_group(group_by)
        p = params(old_years, eddm_cost, addressed_cost)
        return cached(("areas", p, group_by, min_homes, county),
                      lambda: rank_areas(conn, p, group_by, min_homes, county or None))

    @app.get("/api/homes")
    def get_homes(group_by: str | None = None, area: str | None = None, old_years: int | None = None,
                  min_age: float | None = None, tiers: str | None = None, county: str | None = None,
                  include_new_builds: bool = True, bbox: str | None = None, limit: int = 500,
                  min_likelihood: float | None = None, owners: str | None = "all",
                  include_townhomes: bool = True):
        """Homes for the leads table, or for the map when ``bbox`` (s,w,n,e) is given."""
        check_group(group_by)
        p = params(old_years)
        box = None
        if bbox:
            try:
                box = tuple(float(v) for v in bbox.split(","))
                assert len(box) == 4
            except (ValueError, AssertionError):
                raise HTTPException(400, "bbox must be south,west,north,east") from None
        f = Filters(county=county or None, group_by=group_by, area=area, min_age=min_age,
                    tiers=tiers_of(tiers), exclude_new_builds=not include_new_builds, bbox=box,
                    min_likelihood=min_likelihood, occupancy=owners_of(owners),
                    skip_attached=not include_townhomes)
        limit = max(1, min(limit, MAX_MAP_POINTS))
        with lock:
            total, rows = query_homes(conn, p, f, limit)
        return {"total": total, "homes": [{k: h[k] for k in LEAD_FIELDS} for h in rows]}

    @app.get("/api/export/leads.csv")
    def export_leads(group_by: str | None = None, area: str | None = None, old_years: int | None = None,
                     min_age: float | None = None, tiers: str | None = None, county: str | None = None,
                     include_new_builds: bool = False, min_likelihood: float | None = None,
                     owners: str | None = None, include_townhomes: bool = False):
        check_group(group_by)
        p = params(old_years)
        tier_list = tiers_of(tiers)
        if min_age is None and not tier_list:
            tier_list = ["hot", "warm"]
        f = Filters(county=county or None, group_by=group_by, area=area, min_age=min_age,
                    tiers=tier_list, exclude_new_builds=not include_new_builds,
                    min_likelihood=min_likelihood, occupancy=owners_of(owners),
                    skip_attached=not include_townhomes)
        with lock:
            _, rows = query_homes(conn, p, f)
        name = "_".join(x for x in ("roof_leads", county, area) if x).replace(" ", "_").replace("/", "-")
        return Response(leads_csv(rows), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    @app.get("/api/export/areas.csv")
    def export_areas(group_by: str = "grid", min_homes: int = 25, old_years: int | None = None,
                     eddm_cost: float | None = None, addressed_cost: float | None = None,
                     county: str | None = None):
        areas = get_areas(group_by, min_homes, old_years, eddm_cost, addressed_cost, county)
        return Response(areas_csv(areas), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="areas_by_{group_by}.csv"'})

    @app.post("/api/import")
    async def upload(kind: str = Form(...), file: UploadFile = File(...), source: str | None = Form(None),
                     county: str | None = Form(None)):
        if kind not in ("permits", "properties"):
            raise HTTPException(400, "kind must be 'permits' or 'properties'")
        raw = await file.read()
        rows = read_csv_bytes(raw)
        county = (county or "").strip().lower()
        with lock:
            if kind == "permits":
                result = import_permits(conn, rows, source=source or Path(file.filename or "upload").stem,
                                        county=county)
            else:
                result = import_properties(conn, rows, county=county)
            result["analysis"] = analyze(conn, settings)
            cache.clear()
        return result

    @app.post("/api/demo")
    def demo():
        from .cli import load_demo

        with lock:
            result = load_demo(conn, settings)
            cache.clear()
            return result

    @app.post("/api/reset")
    def reset(confirm: bool = Query(False)):
        if not confirm:
            raise HTTPException(400, "pass confirm=true to delete all data")
        with lock:
            db.reset(conn)
            cache.clear()
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
