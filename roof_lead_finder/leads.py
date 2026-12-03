"""Lead scoring and neighborhood (area) ranking for direct mail.

Tiers and scores depend on settings the dashboard changes live (old-roof
threshold, costs), so they are computed in SQL at query time rather than
stored. That keeps hundreds of thousands of homes fast.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from .config import Settings

GROUP_BYS = ("grid", "zip", "neighborhood", "carrier_route", "county")
TIERS = ("hot", "warm", "watch", "newer", "unknown")
# Who owns the home: the owner lives there (Florida homestead exemption), lives
# elsewhere (a rental or second home; mail goes to the owner's own address), or
# a company / large landlord. "unknown" when the records don't say.
OCCUPANCY = ("owner", "absentee", "company", "unknown")
MAIL_OWNERS = ("owner", "absentee")      # default mailing list: people who own the roof
BIG_LANDLORD_HOMES = 10                  # an owner name on this many homes is a rental company
# An area where most homes are townhomes / villas usually has an HOA roof
# program, and one mostly owned by companies is a commercial account.
HOA_AREA_SHARE = 0.5
COMPANY_AREA_SHARE = 0.5
CONFIDENCE_WEIGHT = {"high": 1.0, "medium": 0.9, "low": 0.75}

AREA_EXPR = {
    "grid": "e.grid_cell",
    "zip": "NULLIF(p.zip, '')",
    "neighborhood": "NULLIF(UPPER(TRIM(p.neighborhood)), '')",
    "carrier_route": "CASE WHEN COALESCE(TRIM(p.carrier_route), '') = '' THEN NULL "
                     "ELSE p.zip || '-' || UPPER(TRIM(p.carrier_route)) END",
    "county": "NULLIF(p.county, '')",
}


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
    material_extra_years: dict = field(default_factory=dict, hash=False, compare=False)

    @classmethod
    def from_settings(cls, s: Settings, **overrides) -> "Params":
        params = cls(s.old_roof_years, s.new_construction_years, s.recent_reroof_years,
                     s.grid_size_deg, s.eddm_cost_per_piece, s.addressed_cost_per_piece,
                     s.targeted_min_old_share, s.today, dict(s.material_extra_years or {}))
        return replace(params, **{k: v for k, v in overrides.items() if v is not None})

    def threshold(self, material: str | None) -> float:
        return self.old_roof_years + self.material_extra_years.get(material or "", 0)


def tier_for(age: float | None, old_years: float) -> str:
    if age is None:
        return "unknown"
    if age >= old_years + 5:
        return "hot"
    if age >= old_years:
        return "warm"
    if age >= old_years - 3:
        return "watch"
    return "newer"


def score_for(age: float | None, confidence: str | None, old_years: float) -> int:
    """0-100. 100 = roof 10+ years past its old-roof threshold, high confidence."""
    if age is None:
        return 0
    base = min(age / (old_years + 10), 1.0)
    return round(100 * base * CONFIDENCE_WEIGHT.get(confidence or "low", 0.75))


def grid_cell(lat: float, lon: float, size: float) -> tuple[str, list[list[float]]]:
    """Roughly square grid cell id and its [[south, west], [north, east]] bounds."""
    lat_i = math.floor(lat / size)
    lon_size = size / max(math.cos(math.radians((lat_i + 0.5) * size)), 0.1)
    lon_i = math.floor(lon / lon_size)
    return f"{lat_i}:{lon_i}", cell_bounds(f"{lat_i}:{lon_i}", size)


def cell_bounds(cell: str, size: float) -> list[list[float]]:
    lat_i, lon_i = (int(v) for v in cell.split(":"))
    lon_size = size / max(math.cos(math.radians((lat_i + 0.5) * size)), 0.1)
    south, west = lat_i * size, lon_i * lon_size
    return [[round(south, 6), round(west, 6)], [round(south + size, 6), round(west + lon_size, 6)]]


@dataclass
class Filters:
    county: str | None = None
    group_by: str | None = None
    area: str | None = None
    min_age: float | None = None
    tiers: list[str] | None = None
    exclude_new_builds: bool = False
    bbox: tuple[float, float, float, float] | None = None  # south, west, north, east
    # For homes in counties without permit data: minimum chance the roof is old.
    min_likelihood: float | None = None
    # Owner kinds to include (see OCCUPANCY); homes with unknown occupancy are always kept.
    occupancy: list[str] | None = None
    skip_attached: bool = False


_CALIBRATION_CACHE: dict = {}


def calibration(conn: sqlite3.Connection, params: Params) -> dict:
    """Chance a roof is old, by build period, learned from counties with permit data.

    In a county with no permit records every home looks like it still has its
    original roof. Counties that do have permits show how often homes of each
    build period have really been reroofed (in Manatee, over 90% of pre-2000
    homes). For homes without permit coverage, ``p_old`` is the share of
    permit-covered homes from the same 5-year build period whose roof is old,
    at the home's own threshold (tile and metal last longer).
    """
    import json

    from . import db

    covered = sorted(json.loads(db.get_meta(conn, "coverage") or "{}"))
    key = (id(conn), db.get_meta(conn, "analysis_id"), tuple(covered), params.old_roof_years,
           tuple(sorted(params.material_extra_years.items())))
    if key in _CALIBRATION_CACHE:
        return _CALIBRATION_CACHE[key]
    result = {"covered": covered, "rows": [], "default": None}
    uncovered = conn.execute(
        f"SELECT COUNT(*) FROM properties WHERE county NOT IN ({','.join('?' * len(covered))})",
        covered).fetchone()[0] if covered else 0
    if covered and uncovered:
        marks = ",".join("?" * len(covered))
        extras = sorted({0.0, *(float(v) for v in params.material_extra_years.values())})
        for extra in extras:
            threshold = params.old_roof_years + extra
            for b, p, n in conn.execute(
                f"""SELECT (p.year_built / 5) * 5, AVG(e.roof_age >= ?), COUNT(*)
                    FROM properties p JOIN roof_estimates e ON e.property_id = p.id
                    WHERE p.county IN ({marks}) AND e.confidence IN ('high', 'medium')
                      AND p.year_built IS NOT NULL
                    GROUP BY 1 HAVING COUNT(*) >= 30""", (threshold, *covered)):
                result["rows"].append((int(b), extra, round(p, 4)))
        overall = conn.execute(
            f"""SELECT AVG(e.roof_age >= ?) FROM properties p JOIN roof_estimates e ON e.property_id = p.id
                WHERE p.county IN ({marks}) AND e.confidence IN ('high', 'medium')""",
            (params.old_roof_years, *covered)).fetchone()[0]
        result["default"] = round(overall or 0, 4)
    if len(_CALIBRATION_CACHE) > 50:
        _CALIBRATION_CACHE.clear()
    _CALIBRATION_CACHE[key] = result
    return result


def _homes_sql(params: Params, filters: Filters, area_expr: str | None = None,
               calib: dict | None = None) -> tuple[str, dict]:
    """A query of homes with tier, score and flags computed for the given settings."""
    args: dict = {
        "old": params.old_roof_years,
        "new_year": params.today.year - params.new_construction_years,
        "recent": (params.today - timedelta(days=round(params.recent_reroof_years * 365.25))).isoformat(),
        "big": BIG_LANDLORD_HOMES,
    }
    cases = []
    for i, (material, extra) in enumerate(sorted(params.material_extra_years.items())):
        args[f"mat{i}"], args[f"extra{i}"] = material, float(extra)
        cases.append(f"WHEN :mat{i} THEN :extra{i}")
    extra_sql = f"CASE p.roof_material {' '.join(cases)} ELSE 0 END" if cases else "0"
    where = ["1 = 1"]
    if filters.county:
        where.append("p.county = :county")
        args["county"] = filters.county
    if filters.group_by and filters.area:
        where.append(f"{AREA_EXPR[filters.group_by]} = :area")
        args["area"] = filters.area
    if filters.bbox:
        where.append("p.lat BETWEEN :s AND :n AND p.lon BETWEEN :w AND :e")
        args.update(zip(("s", "w", "n", "e"), filters.bbox))
    area_col = f", {area_expr} AS area" if area_expr else ""
    with_sql, join_sql, p_old_sql = "", "", "NULL"
    if calib and calib["rows"]:
        values = ",".join(f"({b},{float(x)},{float(p)})" for b, x, p in calib["rows"])
        with_sql = f"WITH calib(b, extra, p) AS (VALUES {values}) "
        join_sql = f"LEFT JOIN calib c ON c.b = (p.year_built / 5) * 5 AND c.extra = {extra_sql}"
        marks = []
        for i, county in enumerate(calib["covered"]):
            args[f"cov{i}"] = county
            marks.append(f":cov{i}")
        args["p_default"] = calib["default"]
        p_old_sql = (f"CASE WHEN p.county IN ({','.join(marks)}) THEN NULL "
                     f"ELSE COALESCE(c.p, :p_default) END")
    inner = f"""
        SELECT p.id, p.address, p.city, p.state, p.zip, p.lat, p.lon, p.year_built, p.neighborhood,
               p.carrier_route, p.owner_name, p.owner_address, p.county, p.parcel_id, p.roof_material,
               p.from_permits, p.owner_city, p.owner_state, p.owner_zip, p.owner_homes,
               COALESCE(p.attached, 0) AS attached,
               CASE WHEN p.homestead = 1 THEN 'owner'
                    WHEN p.owner_type = 'company' OR COALESCE(p.owner_homes, 0) >= :big THEN 'company'
                    WHEN p.homestead = 0 THEN 'absentee'
                    ELSE 'unknown' END AS occupancy,
               e.last_roof_date, e.roof_year, e.roof_age, e.age_is_minimum,
               e.confidence, e.basis, e.roof_permits, e.grid_cell,
               :old + {extra_sql} AS threshold, {p_old_sql} AS p_old{area_col}
        FROM properties p JOIN roof_estimates e ON e.property_id = p.id {join_sql}
        WHERE {' AND '.join(where)}"""
    sql = f"""{with_sql}
        SELECT h.*,
            CASE WHEN roof_age IS NULL THEN 'unknown'
                 WHEN roof_age >= threshold + 5 THEN 'hot'
                 WHEN roof_age >= threshold THEN 'warm'
                 WHEN roof_age >= threshold - 3 THEN 'watch'
                 ELSE 'newer' END AS tier,
            CASE WHEN roof_age IS NULL THEN 0 ELSE CAST(ROUND(100 * MIN(roof_age / (threshold + 10.0), 1.0)
                 * CASE confidence WHEN 'high' THEN 1.0 WHEN 'medium' THEN 0.9 ELSE 0.75 END
                 * COALESCE(p_old, 1.0)) AS INTEGER)
                 END AS score,
            (roof_age IS NOT NULL AND roof_age >= threshold) AS is_old,
            COALESCE(p_old, roof_age IS NOT NULL AND roof_age >= threshold) AS expected_old,
            (year_built IS NOT NULL AND year_built >= :new_year) AS is_new_build,
            (last_roof_date IS NOT NULL AND last_roof_date >= :recent) AS recent_reroof,
            -- Someone who decides about this roof gets the letter: the owner (at
            -- their own mailing address), not a tenant, company or HOA.
            (occupancy IN ('owner', 'absentee', 'unknown') AND NOT attached) AS mailable,
            -- An EDDM piece reaches whoever lives there: useful only if that's the owner.
            (occupancy IN ('owner', 'unknown') AND NOT attached) AS eddm_useful
        FROM ({inner}) h"""
    return sql, args


def query_homes(conn: sqlite3.Connection, params: Params, filters: Filters | None = None,
                limit: int | None = None, order: str = "score") -> tuple[int, list[dict]]:
    """Homes matching the filters, best leads first. Returns (total, rows)."""
    filters = filters or Filters()
    sql, args = _homes_sql(params, filters, calib=calibration(conn, params))
    outer = ["1 = 1"]
    if filters.min_age is not None:
        outer.append("roof_age >= :min_age")
        args["min_age"] = filters.min_age
    if filters.tiers:
        names = [t for t in filters.tiers if t in TIERS]
        outer.append("tier IN (%s)" % ",".join(f"'{t}'" for t in names) if names else "0")
    if filters.exclude_new_builds:
        outer.append("NOT is_new_build")
    if filters.min_likelihood:
        outer.append("(p_old IS NULL OR p_old >= :min_p)")
        args["min_p"] = filters.min_likelihood
    if filters.occupancy:
        kinds = [k for k in filters.occupancy if k in OCCUPANCY] + ["unknown"]
        outer.append("occupancy IN (%s)" % ",".join(f"'{k}'" for k in kinds))
    if filters.skip_attached:
        outer.append("NOT attached")
    base = f"SELECT * FROM ({sql}) WHERE {' AND '.join(outer)}"
    total = conn.execute(f"SELECT COUNT(*) FROM ({base})", args).fetchone()[0]
    order_sql = "score DESC, address" if order == "score" else "score ASC, address"
    rows = conn.execute(f"{base} ORDER BY {order_sql}" + (f" LIMIT {int(limit)}" if limit else ""), args)
    homes = []
    for r in rows:
        h = dict(r)
        for flag in ("is_old", "is_new_build", "recent_reroof", "attached", "mailable", "eddm_useful"):
            h[flag] = bool(h[flag])
        homes.append(h)
    return total, homes


def recommend(eddm_old: float, mail_old: float, homes: int, params: Params,
              attached: int = 0, company: int = 0) -> str:
    """How to mail an area.

    ``eddm_old``: old roofs whose owner lives in the home (what an EDDM piece,
    delivered to whoever lives there, can turn into a job). ``mail_old``: old
    roofs an addressed letter can reach at the owner's own address.
    """
    if not homes:
        return "Low priority"
    if attached / homes >= HOA_AREA_SHARE:
        return "HOA"
    if company / homes >= COMPANY_AREA_SHARE:
        return "Landlord-owned"
    if eddm_old >= 1 and eddm_old / homes >= params.eddm_cost_per_piece / params.addressed_cost_per_piece:
        return "EDDM"
    if mail_old >= 1 and mail_old / homes >= params.targeted_min_old_share:
        return "Addressed list"
    return "Low priority"


def rank_areas(conn: sqlite3.Connection, params: Params, group_by: str = "grid",
               min_homes: int = 1, county: str | None = None) -> list[dict]:
    """Summarise each area and rank by share of homes with old roofs."""
    if group_by not in AREA_EXPR:
        raise ValueError(f"group_by must be one of {GROUP_BYS}")
    sql, args = _homes_sql(params, Filters(county=county), AREA_EXPR[group_by],
                           calib=calibration(conn, params))
    args["min_homes"] = min_homes
    rows = conn.execute(f"""
        SELECT area, COUNT(*) AS homes, SUM(expected_old) AS old_roofs, SUM(p_old IS NOT NULL) AS estimated,
               SUM(expected_old * eddm_useful) AS eddm_old, SUM(expected_old * mailable) AS mail_old,
               SUM(occupancy = 'owner') AS owner_occ, SUM(occupancy = 'absentee') AS absentee,
               SUM(occupancy = 'company') AS company, SUM(occupancy = 'unknown') AS occ_unknown,
               SUM(attached) AS attached,
               SUM(tier = 'hot' AND p_old IS NULL) AS hot,
               SUM(is_new_build) AS new_builds, SUM(recent_reroof) AS recent_reroofs,
               SUM(roof_age IS NULL) AS unknown_age, AVG(roof_age) AS avg_age, AVG(score) AS avg_score,
               SUM(age_is_minimum) AS min_ages, SUM(confidence = 'low') AS low_conf,
               MIN(lat) AS s, MIN(lon) AS w, MAX(lat) AS n, MAX(lon) AS e,
               AVG(lat) AS clat, AVG(lon) AS clon,
               GROUP_CONCAT(DISTINCT zip) AS zips, GROUP_CONCAT(DISTINCT carrier_route) AS routes,
               GROUP_CONCAT(DISTINCT county) AS counties, GROUP_CONCAT(DISTINCT city) AS cities
        FROM ({sql}) WHERE area IS NOT NULL
        GROUP BY area HAVING COUNT(*) >= :min_homes""", args).fetchall()

    # Most common neighborhood / city per area, for readable labels.
    top_names: dict[str, str] = {}
    if group_by in ("grid", "zip", "carrier_route"):
        for r in conn.execute(f"""
                SELECT area, COALESCE(NULLIF(neighborhood, ''), city) AS name, COUNT(*) AS n
                FROM ({sql}) WHERE area IS NOT NULL AND COALESCE(NULLIF(neighborhood, ''), city) IS NOT NULL
                GROUP BY area, name ORDER BY area, n DESC""", args):
            top_names.setdefault(r["area"], r["name"])

    areas = []
    for r in rows:
        n, old = r["homes"], round(r["old_roofs"] or 0)
        eddm_old, mail_old = round(r["eddm_old"] or 0), round(r["mail_old"] or 0)
        known = n - (r["occ_unknown"] or 0)
        split = lambda v: sorted(x for x in (v or "").split(",") if x)  # noqa: E731
        if group_by == "grid":
            bounds = cell_bounds(r["area"], params.grid_size_deg)
            label = top_names.get(r["area"]) or f"Grid near {r['clat']:.4f}, {r['clon']:.4f}" \
                if r["clat"] is not None else r["area"]
        else:
            bounds = [[r["s"], r["w"]], [r["n"], r["e"]]] if r["s"] is not None else None
            label = r["area"]
            if group_by in ("zip", "carrier_route") and top_names.get(r["area"]):
                label = f"{r['area']} · {top_names[r['area']].title()}"
            elif group_by == "county":
                label = r["area"].title()
        eddm_cost = n * params.eddm_cost_per_piece
        rec = recommend(r["eddm_old"] or 0, r["mail_old"] or 0, n, params, r["attached"] or 0, r["company"] or 0)
        areas.append({
            "id": r["area"],
            "label": label,
            "homes": n,
            "old_roofs": old,
            "hot": r["hot"] or 0,
            "old_share": round(old / n, 3),
            # Old roofs whose owner lives there: what an EDDM drop can reach.
            "old_owner_occupied": eddm_old,
            "old_owner_occupied_share": round(eddm_old / n, 3),
            # Old roofs reachable by a letter to the owner's own address.
            "mail_list": mail_old,
            "owner_occupied_share": round((r["owner_occ"] or 0) / known, 3) if known else None,
            "absentee_owned": r["absentee"] or 0,
            "company_owned": r["company"] or 0,
            "townhomes": r["attached"] or 0,
            "new_builds": r["new_builds"] or 0,
            "recent_reroofs": r["recent_reroofs"] or 0,
            "unknown_age": r["unknown_age"] or 0,
            # Homes in counties without permit data: their old-roof count is an estimate.
            "estimated_homes": r["estimated"] or 0,
            "low_confidence": r["low_conf"] or 0,
            "avg_roof_age": round(r["avg_age"], 1) if r["avg_age"] is not None else None,
            "avg_score": round(r["avg_score"] or 0),
            "eddm_cost": round(eddm_cost, 2),
            "eddm_cost_per_old_roof": round(eddm_cost / eddm_old, 2) if eddm_old else None,
            "addressed_cost": round(mail_old * params.addressed_cost_per_piece, 2),
            "recommendation": rec,
            "zips": split(r["zips"]),
            "carrier_routes": split(r["routes"]),
            "counties": split(r["counties"]),
            "cities": split(r["cities"])[:5],
            "bounds": bounds,
            "center": [r["clat"], r["clon"]] if r["clat"] is not None else None,
        })
    # Best first: areas where an old roof most often belongs to someone the mail reaches.
    # HOA and landlord-owned areas go last: individual mail rarely sells those roofs.
    areas.sort(key=lambda a: (a["recommendation"] in ("HOA", "Landlord-owned"),
                              -(a["mail_list"] / a["homes"]), -a["mail_list"],
                              -(a["avg_roof_age"] or 0), a["id"]))
    for rank, a in enumerate(areas, 1):
        a["rank"] = rank
    return areas


def summary(conn: sqlite3.Connection, params: Params, county: str | None = None) -> dict:
    import json

    from . import db

    calib = calibration(conn, params)
    sql, args = _homes_sql(params, Filters(county=county), calib=calib)
    r = conn.execute(f"""
        SELECT COUNT(*) AS homes, SUM(NOT from_permits) AS from_records, SUM(lat IS NOT NULL) AS coords,
               SUM(expected_old) AS old, SUM(is_new_build) AS new_builds, SUM(p_old IS NOT NULL) AS estimated,
               SUM(tier = 'hot' AND p_old IS NULL) AS hot_verified,
               SUM(tier = 'hot') AS hot, SUM(tier = 'warm') AS warm, SUM(tier = 'watch') AS watch,
               SUM(tier = 'newer') AS newer, SUM(tier = 'unknown') AS unknown,
               SUM(confidence = 'low') AS low_conf,
               SUM(occupancy = 'owner') AS owner_occ, SUM(occupancy = 'absentee') AS absentee,
               SUM(occupancy = 'company') AS company, SUM(attached) AS attached,
               SUM(expected_old * mailable) AS mail_old
        FROM ({sql})""", args).fetchone()
    homes = r["homes"] or 0
    pwhere, pargs = ("WHERE county = ?", (county,)) if county else ("", ())
    permit_counts = dict(conn.execute(
        f"SELECT category, COUNT(*) FROM permits {pwhere} GROUP BY category", pargs).fetchall())
    counties = [
        {"id": c["county"], "homes": c["n"]}
        for c in conn.execute("SELECT county, COUNT(*) AS n FROM properties GROUP BY county ORDER BY county")
        if c["county"]
    ]
    coverage = json.loads(db.get_meta(conn, "coverage") or "{}")
    for c in counties:
        c["permits_since"] = coverage.get(c["id"])
    return {
        "homes": homes,
        "homes_from_assessor": r["from_records"] or 0,
        "homes_with_coords": r["coords"] or 0,
        "old_roofs": round(r["old"] or 0),
        "old_share": round((r["old"] or 0) / homes, 3) if homes else 0,
        "estimated_homes": r["estimated"] or 0,
        "hot_verified": r["hot_verified"] or 0,
        "calibration": {"from_counties": calib["covered"], "default": calib["default"],
                        "by_build_period": [{"built": b, "extra_years": x, "p_old": p}
                                            for b, x, p in calib["rows"] if x == 0]},
        "new_builds": r["new_builds"] or 0,
        "low_confidence": r["low_conf"] or 0,
        "owner_occupied": r["owner_occ"] or 0,
        "absentee_owned": r["absentee"] or 0,
        "company_owned": r["company"] or 0,
        "townhomes": r["attached"] or 0,
        "old_mailable": round(r["mail_old"] or 0),
        "tiers": {t: r[t] or 0 for t in TIERS},
        "permits": sum(permit_counts.values()),
        "permit_categories": permit_counts,
        "coverage": coverage,
        "coverage_start": coverage.get(county) if county else db.get_meta(conn, "coverage_start"),
        "counties": counties,
        "analyzed_at": db.get_meta(conn, "analyzed_at"),
        "params": {
            "old_roof_years": params.old_roof_years,
            "material_extra_years": params.material_extra_years,
            "eddm_cost_per_piece": params.eddm_cost_per_piece,
            "addressed_cost_per_piece": params.addressed_cost_per_piece,
            "eddm_break_even_share": round(params.eddm_cost_per_piece / params.addressed_cost_per_piece, 3),
            "new_construction_years": params.new_construction_years,
            "today": params.today.isoformat(),
        },
    }
