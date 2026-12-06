"""SQLite access layer (aiosqlite) and schema."""
import json
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_roles (
    guild_id INTEGER NOT NULL,
    role_id  INTEGER NOT NULL,
    level    INTEGER NOT NULL,              -- 1 member, 2 officer, 3 admin
    PRIMARY KEY (guild_id, role_id)
);

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    default_max_ships INTEGER NOT NULL DEFAULT 10
);

CREATE TABLE IF NOT EXISTS ship_types (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    manufacturer TEXT,
    role         TEXT,
    size         TEXT,
    crew_min     INTEGER NOT NULL DEFAULT 1,
    crew_max     INTEGER NOT NULL DEFAULT 1,  -- total seats INCLUDING the captain
    cargo_scu    INTEGER NOT NULL DEFAULT 0,
    scm_speed    INTEGER NOT NULL DEFAULT 0,
    notes        TEXT
);

CREATE TABLE IF NOT EXISTS user_ships (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    ship_type_id INTEGER NOT NULL REFERENCES ship_types(id) ON DELETE RESTRICT,
    nickname     TEXT,
    created_at   TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_user_ships_owner ON user_ships(guild_id, user_id);

CREATE TABLE IF NOT EXISTS operations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    name        TEXT NOT NULL,
    description TEXT,
    starts_at   INTEGER,                      -- unix timestamp (UTC)
    max_ships   INTEGER NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open', -- open | closed
    channel_id  INTEGER,
    message_id  INTEGER,
    created_by  INTEGER
);

CREATE TABLE IF NOT EXISTS op_registrations (
    op_id   INTEGER NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (op_id, user_id)
);

CREATE TABLE IF NOT EXISTS op_ships (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    op_id        INTEGER NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
    user_ship_id INTEGER NOT NULL REFERENCES user_ships(id) ON DELETE CASCADE,
    captain_id   INTEGER,
    UNIQUE (op_id, user_ship_id)
);

CREATE TABLE IF NOT EXISTS op_crew (
    op_ship_id INTEGER NOT NULL REFERENCES op_ships(id) ON DELETE CASCADE,
    op_id      INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    PRIMARY KEY (op_id, user_id)              -- one seat per person per operation
);

CREATE TABLE IF NOT EXISTS wishes (
    guild_id     INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    ship_type_id INTEGER NOT NULL REFERENCES ship_types(id) ON DELETE CASCADE,
    PRIMARY KEY (guild_id, user_id)           -- max ONE wish per person
);

CREATE TABLE IF NOT EXISTS buy_queue (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    position INTEGER NOT NULL,                -- lowest position = current recipient
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS buy_history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    ship_type_id INTEGER,
    completed_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fleet_messages (
    guild_id   INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, message_id)
);
"""

SHIP_DEFAULTS = {
    "manufacturer": None, "role": None, "size": None,
    "crew_min": 1, "crew_max": 1, "cargo_scu": 0, "scm_speed": 0, "notes": None,
}


class Database:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None

    async def connect(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA foreign_keys = ON")
        await self.conn.execute("PRAGMA journal_mode = WAL")
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self):
        if self.conn:
            await self.conn.close()

    async def fetchall(self, sql, params=()):
        async with self.conn.execute(sql, params) as cur:
            return await cur.fetchall()

    async def fetchone(self, sql, params=()):
        async with self.conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def execute(self, sql, params=()):
        """Run a write; returns the cursor (use .lastrowid / .rowcount)."""
        cur = await self.conn.execute(sql, params)
        await self.conn.commit()
        return cur

    async def seed_ship_types(self, json_path, overwrite: bool = False):
        """Load ships from JSON.

        overwrite=False (default): only inserts ships that don't exist yet, so edits made with
        /shiptype upsert are never lost. overwrite=True: also refreshes stats of existing ships
        from the file (use once after regenerating ships.json, via SHIPS_OVERWRITE=1).
        """
        data = json.loads(Path(json_path).read_text(encoding="utf-8"))
        cols = "name, manufacturer, role, size, crew_min, crew_max, cargo_scu, scm_speed, notes"
        vals = ":name, :manufacturer, :role, :size, :crew_min, :crew_max, :cargo_scu, :scm_speed, :notes"
        if overwrite:
            sql = (f"INSERT INTO ship_types({cols}) VALUES ({vals}) ON CONFLICT(name) DO UPDATE SET "
                   "manufacturer=excluded.manufacturer, role=excluded.role, size=excluded.size, "
                   "crew_min=excluded.crew_min, crew_max=excluded.crew_max, "
                   "cargo_scu=excluded.cargo_scu, scm_speed=excluded.scm_speed, notes=excluded.notes")
        else:
            sql = f"INSERT OR IGNORE INTO ship_types({cols}) VALUES ({vals})"
        for ship in data:
            await self.conn.execute(sql, {**SHIP_DEFAULTS, **ship})
        await self.conn.commit()
