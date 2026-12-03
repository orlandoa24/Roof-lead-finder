"""Lead scoring and neighborhood (area) ranking for direct mail."""

from __future__ import annotations

import math
import sqlite3
import statistics
from dataclasses import dataclass, replace
from datetime import date

from .config import Settings

GROUP_BYS = ("grid", "zip", "neighborhood", "carrier_route")
TIERS = ("hot", "warm", "watch", "newer", "unknown")
CONFIDENCE_WEIGHT = {"high": 1.0, "medium": 0.9, "low": 0.75}


@dataclass(frozen=True)
class Params:
    old_roof_years: int
    new_construction_years: int
    recent_reroof_years: int
    grid_size_deg: float
    eddm_cost_per_piece: float
    addressed_cost_per_piece: float
    targeted_min_old_share: float
    today: date

    @classmethod
    def from_settings(cls, s: Settings, **overrides) -> "Params":
        params = cls(s.old_roof_years, s.new_construction_years, s.recent_reroof_years,
                     s.grid_size_deg, s.eddm_cost_per_piece, s.addressed_cost_per_piece,
                     s.targeted_min_old_share, s.today)
        return replace(params, **{k: v for k, v in overrides.items() if v is not None})


def tier_for(age: float | None, old_years: int) -> str:
    if age is None:
        return "unknown"
    if age >= old_years + 5:
        return "hot"
    if age >= old_years:
        return "warm"
    if age >= old_years - 3:
        return "watch"
    return "newer"


def score_for(age: float | None, confidence: str | None, old_years: int) -> int:
    """0-100. 100 = roof 10+ years past the old-roof threshold, high confidence."""
    if age is None:
        return 0
    base = min(age / (old_years + 10), 1.0)
    return round(100 * base * CONFIDENCE_WEIGHT.get(confidence or "low", 0.75))


def grid_cell(lat: float, lon: float, size: float) -> tuple[str, list[list[float]]]:
    """Roughly square grid cell id and its [[south, west], [north, east]] bounds."""
    lat_i = math.floor(lat / size)
    lon_size = size / max(math.cos(math.radians((lat_i + 0.5) * size)), 0.1)
    lon_i = math.floor(lon / lon_size)
    south, west = lat_i * size, lon_i * lon_size
    bounds = [[round(south, 6), round(west, 6)], [round(south + size, 6), round(west + lon_size, 6)]]
    return f"{lat_i}:{lon_i}", bounds


def load_homes(conn: sqlite3.Connection, params: Params) -> list[dict]:
    rows = conn.execute(
        """SELECT p.id, p.address, p.city, p.state, p.zip, p.lat, p.lon, p.year_built,
                  p.neighborhood, p.carrier_route, p.owner_name, p.owner_address, p.land_use,
                  p.from_permits, e.last_roof_date, e.roof_year, e.roof_age, e.age_is_minimum,
                  e.confidence, e.basis, e.roof_permits
           FROM properties p LEFT JOIN roof_estimates e ON e.property_id = p.id"""
    ).fetchall()
    homes = []
    old, today = params.old_roof_years, params.today
    for r in rows:
        h = dict(r)
        h["tier"] = tier_for(h["roof_age"], old)
        h["score"] = score_for(h["roof_age"], h["confidence"], old)
        h["is_old"] = h["roof_age"] is not None and h["roof_age"] >= old
        h["is_new_build"] = bool(h["year_built"] and h["year_built"] >= today.year - params.new_construction_years)
        h["recent_reroof"] = bool(
            h["last_roof_date"]
            and (today - date.fromisoformat(h["last_roof_date"])).days <= params.recent_reroof_years * 365.25
        )
        if h["lat"] is not None and h["lon"] is not None:
            h["grid"], h["grid_bounds"] = grid_cell(h["lat"], h["lon"], params.grid_size_deg)
        else:
            h["grid"], h["grid_bounds"] = None, None
        homes.append(h)
    return homes


def area_id(home: dict, group_by: str) -> str | None:
    if group_by == "grid":
        return home["grid"]
    if group_by == "zip":
        return home["zip"] or None
    if group_by == "neighborhood":
        return (home["neighborhood"] or "").strip().upper() or None
    if group_by == "carrier_route":
        route = (home["carrier_route"] or "").strip().upper()
        return f"{home['zip']}-{route}" if route and home["zip"] else (route or None)
    raise ValueError(f"group_by must be one of {GROUP_BYS}")


def rank_areas(homes: list[dict], params: Params, group_by: str = "grid",
               min_homes: int = 1) -> list[dict]:
    """Summarise each area and rank by share of homes with old roofs."""
    groups: dict[str, list[dict]] = {}
    for h in homes:
        key = area_id(h, group_by)
        if key is not None:
            groups.setdefault(key, []).append(h)

    eddm_break_even = params.eddm_cost_per_piece / params.addressed_cost_per_piece
    areas = []
    for key, members in groups.items():
        n = len(members)
        if n < min_homes:
            continue
        ages = [m["roof_age"] for m in members if m["roof_age"] is not None]
        old = sum(m["is_old"] for m in members)
        hot = sum(m["tier"] == "hot" for m in members)
        share = old / n
        coords = [(m["lat"], m["lon"]) for m in members if m["lat"] is not None]
        if group_by == "grid":
            bounds = members[0]["grid_bounds"]
        elif coords:
            lats, lons = zip(*coords)
            bounds = [[min(lats), min(lons)], [max(lats), max(lons)]]
        else:
            bounds = None
        eddm_cost = n * params.eddm_cost_per_piece
        addressed_cost = old * params.addressed_cost_per_piece
        if old and share >= eddm_break_even:
            recommendation = "EDDM"
        elif old and share >= params.targeted_min_old_share:
            recommendation = "Addressed list"
        else:
            recommendation = "Low priority"
        label = key
        if group_by == "grid" and coords:
            label = f"Grid near {bounds[0][0] + params.grid_size_deg / 2:.4f}, {(bounds[0][1] + bounds[1][1]) / 2:.4f}"
        areas.append({
            "id": key,
            "label": label,
            "homes": n,
            "old_roofs": old,
            "hot": hot,
            "old_share": round(share, 3),
            "new_builds": sum(m["is_new_build"] for m in members),
            "recent_reroofs": sum(m["recent_reroof"] for m in members),
            "unknown_age": n - len(ages),
            "median_roof_age": round(statistics.median(ages), 1) if ages else None,
            "avg_score": round(sum(m["score"] for m in members) / n),
            "eddm_cost": round(eddm_cost, 2),
            "eddm_cost_per_old_roof": round(eddm_cost / old, 2) if old else None,
            "addressed_cost": round(addressed_cost, 2),
            "recommendation": recommendation,
            "zips": sorted({m["zip"] for m in members if m["zip"]}),
            "carrier_routes": sorted({m["carrier_route"] for m in members if m["carrier_route"]}),
            "neighborhoods": sorted({m["neighborhood"] for m in members if m["neighborhood"]})[:5],
            "bounds": bounds,
            "center": [sum(c[0] for c in coords) / len(coords), sum(c[1] for c in coords) / len(coords)]
            if coords else None,
        })
    areas.sort(key=lambda a: (-a["old_share"], -a["old_roofs"], -(a["median_roof_age"] or 0), a["id"]))
    for rank, a in enumerate(areas, 1):
        a["rank"] = rank
    return areas


def filter_leads(homes: list[dict], group_by: str | None = None, area: str | None = None,
                 min_age: float | None = None, tiers: list[str] | None = None,
                 exclude_new_builds: bool = True) -> list[dict]:
    out = []
    for h in homes:
        if area and group_by and area_id(h, group_by) != area:
            continue
        if min_age is not None and (h["roof_age"] is None or h["roof_age"] < min_age):
            continue
        if tiers and h["tier"] not in tiers:
            continue
        if exclude_new_builds and h["is_new_build"]:
            continue
        out.append(h)
    out.sort(key=lambda h: (-h["score"], h["address"] or ""))
    return out


def summary(conn: sqlite3.Connection, homes: list[dict], params: Params) -> dict:
    from . import db

    permit_counts = dict(conn.execute("SELECT category, COUNT(*) FROM permits GROUP BY category").fetchall())
    tiers = {t: 0 for t in TIERS}
    for h in homes:
        tiers[h["tier"]] += 1
    old = sum(h["is_old"] for h in homes)
    return {
        "homes": len(homes),
        "homes_from_assessor": sum(not h["from_permits"] for h in homes),
        "homes_with_coords": sum(h["lat"] is not None for h in homes),
        "old_roofs": old,
        "old_share": round(old / len(homes), 3) if homes else 0,
        "new_builds": sum(h["is_new_build"] for h in homes),
        "tiers": tiers,
        "permits": sum(permit_counts.values()),
        "permit_categories": permit_counts,
        "coverage_start": db.get_meta(conn, "coverage_start"),
        "analyzed_at": db.get_meta(conn, "analyzed_at"),
        "params": {
            "old_roof_years": params.old_roof_years,
            "eddm_cost_per_piece": params.eddm_cost_per_piece,
            "addressed_cost_per_piece": params.addressed_cost_per_piece,
            "eddm_break_even_share": round(params.eddm_cost_per_piece / params.addressed_cost_per_piece, 3),
            "today": params.today.isoformat(),
        },
    }
