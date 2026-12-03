"""SQLite storage."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (
    id              INTEGER PRIMARY KEY,
    address_key     TEXT NOT NULL,
    zip             TEXT NOT NULL DEFAULT '',
    address         TEXT,
    city            TEXT,
    state           TEXT,
    lat             REAL,
    lon             REAL,
    year_built      INTEGER,
    neighborhood    TEXT,
    carrier_route   TEXT,
    owner_name      TEXT,
    owner_address   TEXT,
    land_use        TEXT,
    from_permits    INTEGER NOT NULL DEFAULT 0,
    parcel_id       TEXT,
    county          TEXT NOT NULL DEFAULT '',
    roof_material   TEXT,
    homestead       INTEGER,  -- 1: owner lives here (homestead exemption), 0: doesn't
    owner_type      TEXT,     -- person / company
    owner_city      TEXT,
    owner_state     TEXT,
    owner_zip       TEXT,
    owner_homes     INTEGER,  -- homes with this owner name, set by analyze
    lot_sqft        REAL,
    attached        INTEGER,  -- likely townhome / villa
    UNIQUE (address_key, zip)
);
CREATE INDEX IF NOT EXISTS idx_properties_key ON properties(address_key);

CREATE TABLE IF NOT EXISTS permits (
    id              INTEGER PRIMARY KEY,
    source          TEXT NOT NULL DEFAULT '',
    permit_number   TEXT NOT NULL,
    address         TEXT,
    address_key     TEXT,
    zip             TEXT NOT NULL DEFAULT '',
    city            TEXT,
    state           TEXT,
    issue_date      TEXT,
    permit_type     TEXT,
    description     TEXT,
    valuation       REAL,
    lat             REAL,
    lon             REAL,
    category        TEXT,
    property_id     INTEGER REFERENCES properties(id),
    parcel_id       TEXT,
    county          TEXT NOT NULL DEFAULT '',
    status          TEXT,
    UNIQUE (source, permit_number)
);
CREATE INDEX IF NOT EXISTS idx_permits_key ON permits(address_key);
CREATE INDEX IF NOT EXISTS idx_permits_category ON permits(category);

CREATE TABLE IF NOT EXISTS roof_estimates (
    property_id     INTEGER PRIMARY KEY REFERENCES properties(id),
    last_roof_date  TEXT,
    roof_year       INTEGER,
    roof_age        REAL,
    age_is_minimum  INTEGER NOT NULL DEFAULT 0,
    confidence      TEXT,
    basis           TEXT,
    roof_permits    INTEGER NOT NULL DEFAULT 0,
    grid_cell       TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


# Columns added after the first release: (table, column, definition).
MIGRATIONS = [
    ("properties", "parcel_id", "TEXT"),
    ("properties", "county", "TEXT NOT NULL DEFAULT ''"),
    ("properties", "roof_material", "TEXT"),
    ("properties", "homestead", "INTEGER"),
    ("properties", "owner_type", "TEXT"),
    ("properties", "owner_city", "TEXT"),
    ("properties", "owner_state", "TEXT"),
    ("properties", "owner_zip", "TEXT"),
    ("properties", "owner_homes", "INTEGER"),
    ("properties", "lot_sqft", "REAL"),
    ("properties", "attached", "INTEGER"),
    ("permits", "parcel_id", "TEXT"),
    ("permits", "county", "TEXT NOT NULL DEFAULT ''"),
    ("permits", "status", "TEXT"),
    ("roof_estimates", "grid_cell", "TEXT"),
]

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_properties_parcel ON properties(county, parcel_id);
CREATE INDEX IF NOT EXISTS idx_properties_county ON properties(county);
CREATE INDEX IF NOT EXISTS idx_properties_zip ON properties(zip);
CREATE INDEX IF NOT EXISTS idx_properties_owner ON properties(owner_name);
CREATE INDEX IF NOT EXISTS idx_permits_parcel ON permits(county, parcel_id);
CREATE INDEX IF NOT EXISTS idx_permits_property ON permits(property_id);
CREATE INDEX IF NOT EXISTS idx_estimates_grid ON roof_estimates(grid_cell);
"""


def connect(db_path: str) -> sqlite3.Connection:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    for table, column, definition in MIGRATIONS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.executescript(INDEXES)
    return conn


def set_meta(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def reset(conn: sqlite3.Connection) -> None:
    conn.executescript(
        "DELETE FROM roof_estimates; DELETE FROM permits; DELETE FROM properties; DELETE FROM meta;"
    )
    conn.commit()
