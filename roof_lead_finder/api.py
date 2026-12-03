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
from .leads import GROUP_BYS, Params, filter_leads, load_homes, rank_areas, summary

WEB_DIR = PROJECT_ROOT / "web"
MAX_MAP_POINTS = 20_000
LEAD_FIELDS = ("id", "address", "city", "state", "zip", "lat", "lon", "year_built", "neighborhood",
               "carrier_route", "owner_name", "last_roof_date", "roof_age", "age_is_minimum",
               "confidence", "basis", "tier", "score", "is_new_build", "roof_permits")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    conn = db.connect(settings.db_path)
    lock = threading.Lock()
    app = FastAPI(title="Roof Lead Finder")

    def params(old_years: int | None, eddm_cost: float | None = None,
               addressed_cost: float | None = None) -> Params:
        return Params.from_settings(settings, old_roof_years=old_years, eddm_cost_per_piece=eddm_cost,
                                    addressed_cost_per_piece=addressed_cost)

    def check_group(group_by: str) -> None:
        if group_by not in GROUP_BYS:
            raise HTTPException(400, f"group_by must be one of {', '.join(GROUP_BYS)}")

    def homes_for(p: Params) -> list[dict]:
        with lock:
            return load_homes(conn, p)

    @app.get("/api/summary")
    def get_summary(old_years: int | None = None):
        p = params(old_years)
        homes = homes_for(p)
        with lock:
            return summary(conn, homes, p)

    @app.get("/api/areas")
    def get_areas(group_by: str = "grid", min_homes: int = 25, old_years: int | None = None,
                  eddm_cost: float | None = None, addressed_cost: float | None = None):
        check_group(group_by)
        p = params(old_years, eddm_cost, addressed_cost)
        return rank_areas(homes_for(p), p, group_by, min_homes)

    @app.get("/api/homes")
    def get_homes(group_by: str | None = None, area: str | None = None, old_years: int | None = None,
                  min_age: float | None = None, tiers: str | None = None,
                  include_new_builds: bool = True, limit: int = MAX_MAP_POINTS):
        if group_by:
            check_group(group_by)
        p = params(old_years)
        tier_list = [t for t in (tiers or "").split(",") if t]
        rows = filter_leads(homes_for(p), group_by, area, min_age, tier_list,
                            exclude_new_builds=not include_new_builds)
        return {"total": len(rows), "homes": [{k: h[k] for k in LEAD_FIELDS} for h in rows[:limit]]}

    @app.get("/api/export/leads.csv")
    def export_leads(group_by: str | None = None, area: str | None = None, old_years: int | None = None,
                     min_age: float | None = None, tiers: str | None = None,
                     include_new_builds: bool = False):
        if group_by:
            check_group(group_by)
        p = params(old_years)
        tier_list = [t for t in (tiers or "").split(",") if t]
        if min_age is None and not tier_list:
            min_age = p.old_roof_years
        rows = filter_leads(homes_for(p), group_by, area, min_age, tier_list,
                            exclude_new_builds=not include_new_builds)
        return Response(leads_csv(rows), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="roof_leads.csv"'})

    @app.get("/api/export/areas.csv")
    def export_areas(group_by: str = "grid", min_homes: int = 25, old_years: int | None = None,
                     eddm_cost: float | None = None, addressed_cost: float | None = None):
        check_group(group_by)
        p = params(old_years, eddm_cost, addressed_cost)
        areas = rank_areas(homes_for(p), p, group_by, min_homes)
        return Response(areas_csv(areas), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="areas_by_{group_by}.csv"'})

    @app.post("/api/import")
    async def upload(kind: str = Form(...), file: UploadFile = File(...), source: str | None = Form(None)):
        if kind not in ("permits", "properties"):
            raise HTTPException(400, "kind must be 'permits' or 'properties'")
        raw = await file.read()
        rows = read_csv_bytes(raw)
        with lock:
            if kind == "permits":
                result = import_permits(conn, rows, source=source or Path(file.filename or "upload").stem)
            else:
                result = import_properties(conn, rows)
            result["analysis"] = analyze(conn, settings)
        return result

    @app.post("/api/demo")
    def demo():
        from .cli import load_demo

        with lock:
            return load_demo(conn, settings)

    @app.post("/api/reset")
    def reset(confirm: bool = Query(False)):
        if not confirm:
            raise HTTPException(400, "pass confirm=true to delete all data")
        with lock:
            db.reset(conn)
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
