"""Settings for Roof Lead Finder.

Defaults live here. Override any of them with a ``config.json`` file in the
project root (or the path in the ``ROOF_CONFIG`` environment variable), e.g.::

    {
      "old_roof_years": 20,
      "eddm_cost_per_piece": 0.27,
      "permit_coverage_start": "2001-01-01"
    }
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    # SQLite database file.
    db_path: str = str(PROJECT_ROOT / "data" / "roofleads.db")

    # A roof this many years old (or older) counts as an "old roof" lead.
    # Asphalt shingles typically last 15-25 years; hot/hail-prone climates
    # sit at the low end.
    old_roof_years: int = 18

    # Homes built within this many years are treated as new construction
    # and excluded from mail targeting.
    new_construction_years: int = 10

    # Roof replaced within this many years counts as "recently reroofed".
    recent_reroof_years: int = 5

    # Size of a map grid cell, in degrees of latitude (~0.0045 deg = 500 m).
    grid_size_deg: float = 0.0045

    # Cost per mail piece (postage + printing) used to compare mailing a whole
    # USPS carrier route with EDDM against mailing only old-roof addresses.
    # These defaults are rough placeholders: USPS changes rates often, so set
    # them to current postage plus your printer's per-piece quote.
    eddm_cost_per_piece: float = 0.25
    addressed_cost_per_piece: float = 0.45

    # Earliest date the permit data covers. If omitted, the earliest issue
    # date among imported permits is used. A home with no reroof permit has
    # a roof at least (today - this date) years old, unless it was built later.
    permit_coverage_start: str | None = None

    # Per-county override of the above, e.g. {"manatee": "1993-01-01"}.
    # Set a county to null to ignore its permits for age estimates.
    permit_coverage: dict = field(default_factory=dict)

    # Extra years of life for longer-lasting roof materials. A tile roof is
    # "old" at old_roof_years + 10, metal at + 15. Shingle, flat and unknown
    # roofs use old_roof_years as is.
    material_extra_years: dict = field(default_factory=lambda: {"tile": 10, "metal": 15})

    # "Today" for age calculations (ISO date). Leave empty to use the real date.
    as_of: str | None = None

    # When a roof or new-construction permit matches no imported property,
    # create a property for it so permit-only datasets still produce leads.
    create_properties_from_permits: bool = True

    # Areas where fewer than this share of homes have old roofs are marked
    # low priority. (EDDM is recommended wherever it costs less per old-roof
    # home than addressed mail: old share >= eddm cost / addressed cost.)
    targeted_min_old_share: float = 0.20

    extra: dict = field(default_factory=dict)

    @property
    def today(self) -> date:
        return date.fromisoformat(self.as_of) if self.as_of else date.today()


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    settings = Settings()
    env_db = os.environ.get("ROOF_DB")
    cfg_path = Path(path or os.environ.get("ROOF_CONFIG") or PROJECT_ROOT / "config.json")
    if cfg_path.exists():
        data = json.loads(cfg_path.read_text())
        known = {f.name for f in fields(Settings)}
        for key, value in data.items():
            if key in known:
                setattr(settings, key, value)
            else:
                settings.extra[key] = value
    if env_db:
        settings.db_path = env_db
    return settings
