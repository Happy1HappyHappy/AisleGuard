"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    # Where the SQLite database, maps and photos are stored.
    data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("AISLE_GUARD_DATA_DIR", BACKEND_DIR / "data"))
    )
    # rosbridge_server websocket on the robot / ROS machine.
    rosbridge_url: str = field(
        default_factory=lambda: os.environ.get("AISLE_GUARD_ROSBRIDGE_URL", "ws://localhost:9090")
    )
    rosbridge_enabled: bool = field(
        default_factory=lambda: _env_bool("AISLE_GUARD_ROSBRIDGE_ENABLED", True)
    )
    # URL the robot should use to reach this backend (sent in the start command).
    # Leave unset to let the robot use its own `backend_url` parameter.
    public_url: str | None = field(
        default_factory=lambda: os.environ.get("AISLE_GUARD_PUBLIC_URL") or None
    )
    # A run that gets no status from the robot within this many seconds is marked failed.
    pending_timeout_s: float = field(
        default_factory=lambda: float(os.environ.get("AISLE_GUARD_PENDING_TIMEOUT", "30"))
    )
    # Resend the start command this often while the run is pending: a freshly started
    # patrol_node or rosbridge can take a while to discover each other (through the
    # TurtleBot's discovery server), and a command published before that is lost.
    command_resend_s: float = field(
        default_factory=lambda: float(os.environ.get("AISLE_GUARD_COMMAND_RESEND", "2"))
    )
    # Built dashboard to serve at "/" (optional).
    frontend_dist: Path = field(default_factory=lambda: PROJECT_DIR / "frontend" / "dist")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "aisle_guard.sqlite3"

    @property
    def maps_dir(self) -> Path:
        return self.data_dir / "maps"

    @property
    def photos_dir(self) -> Path:
        return self.data_dir / "photos"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.maps_dir, self.photos_dir):
            path.mkdir(parents=True, exist_ok=True)
