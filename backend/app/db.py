"""SQLite connection and schema.

One connection shared by the whole process, guarded by a lock. The workload is tiny
(one dashboard, one robot), so this is simpler than a connection pool.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS maps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    resolution REAL NOT NULL,
    origin_x REAL NOT NULL,
    origin_y REAL NOT NULL,
    origin_yaw REAL NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    negate INTEGER NOT NULL DEFAULT 0,
    occupied_thresh REAL NOT NULL DEFAULT 0.65,
    free_thresh REAL NOT NULL DEFAULT 0.25,
    mode TEXT NOT NULL DEFAULT 'trinary',
    source_image TEXT NOT NULL,
    png_path TEXT NOT NULL,
    dock_x REAL,
    dock_y REAL,
    dock_yaw REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS safe_areas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL REFERENCES maps(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    polygon TEXT NOT NULL,
    margin REAL NOT NULL DEFAULT 0.12,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL REFERENCES maps(id) ON DELETE CASCADE,
    area_id INTEGER NOT NULL UNIQUE REFERENCES safe_areas(id) ON DELETE CASCADE,
    x REAL,
    y REAL,
    yaw REAL,
    ord INTEGER NOT NULL DEFAULT 0,
    manual INTEGER NOT NULL DEFAULT 0,
    diagnostics TEXT,
    reference_photo TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL REFERENCES maps(id) ON DELETE CASCADE,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    checkpoint_id INTEGER,
    idx INTEGER,
    total INTEGER,
    message TEXT NOT NULL DEFAULT '',
    docked INTEGER,
    dock_check TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    checkpoint_id INTEGER,
    area_id INTEGER,
    area_name TEXT,
    result TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    ground_truth TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    map_id INTEGER,
    checkpoint_id INTEGER,
    area_id INTEGER,
    area_name TEXT,
    x REAL,
    y REAL,
    detected_by TEXT,
    lidar_points INTEGER,
    depth_voxels INTEGER,
    duration_s REAL,
    photo TEXT,
    acknowledged INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS floorplans (
    map_id INTEGER PRIMARY KEY REFERENCES maps(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    kind TEXT NOT NULL,
    media_type TEXT NOT NULL,
    path TEXT NOT NULL,
    transform TEXT,
    opacity REAL NOT NULL DEFAULT 0.7,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- The camera photo the robot took at a checkpoint during a run (any result, not only
-- obstructions), keyed by run and checkpoint so it can arrive before the result itself.
CREATE TABLE IF NOT EXISTS observation_photos (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    checkpoint_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, checkpoint_id)
);

CREATE INDEX IF NOT EXISTS idx_results_run ON results(run_id);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Add columns that databases created by older versions don't have yet."""
        added = {"runs": {"dock_check": "TEXT"}}
        for table, columns in added.items():
            have = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run several statements atomically."""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def execute(self, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def query(self, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
