"""Configuration and canonical filesystem paths for byzcoins."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _default_project_root() -> Path:
    env_root = os.environ.get("BYZCOINS_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    # src/byzcoins/config.py -> project root is 2 parents up from src/
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    curated_dir: Path
    sql_dir: Path
    storage_dir: Path
    coins_db: Path
    raw_archive_db: Path
    exports_dir: Path

    @classmethod
    def from_root(cls, root: Path | None = None) -> "ProjectPaths":
        base = (root or _default_project_root()).resolve()
        storage_dir = base / "data" / "storage"
        return cls(
            root=base,
            curated_dir=base / "data" / "curated",
            sql_dir=base / "sql",
            storage_dir=storage_dir,
            coins_db=storage_dir / "coins.sqlite",
            raw_archive_db=storage_dir / "raw_archive.sqlite",
            exports_dir=base / "data" / "exports",
        )
