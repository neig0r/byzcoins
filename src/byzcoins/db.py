"""SQLite connection management, migration runner, and raw payload archive utilities."""

from __future__ import annotations

import hashlib
import sqlite3
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from byzcoins.config import ProjectPaths


def connect_sqlite(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def open_db(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect_sqlite(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _apply_sql_migration(conn: sqlite3.Connection, version: str, sql_path: Path) -> bool:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        """
    )
    existing = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = ?", (version,)
    ).fetchone()
    if existing:
        return False

    sql_text = sql_path.read_text(encoding="utf-8")
    conn.executescript(sql_text)
    conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
    return True


def init_databases(paths: ProjectPaths) -> dict[str, bool]:
    """Initialize both coins.sqlite and raw_archive.sqlite idempotently."""
    results: dict[str, bool] = {}

    with open_db(paths.coins_db) as conn:
        results["coins_db_migrated"] = _apply_sql_migration(
            conn, "001_initial_schema", paths.sql_dir / "001_initial_schema.sql"
        )

    with open_db(paths.raw_archive_db) as conn:
        results["raw_archive_migrated"] = _apply_sql_migration(
            conn, "001_raw_archive_schema", paths.sql_dir / "001_raw_archive_schema.sql"
        )

    return results


def store_raw_payload(
    raw_conn: sqlite3.Connection,
    *,
    source_id: str,
    source_record_id: str,
    payload_bytes: bytes,
    content_type: str = "application/json",
    source_url: str | None = None,
    http_status: int | None = 200,
    http_etag: str | None = None,
    http_last_modified: str | None = None,
) -> tuple[str, bool]:
    """Store a zlib-compressed raw payload idempotently; returns (sha256, is_new_capture)."""
    digest = hashlib.sha256(payload_bytes).hexdigest()
    compressed = zlib.compress(payload_bytes, level=6)

    raw_conn.execute(
        """
        INSERT OR IGNORE INTO raw_payloads (
            payload_sha256, content_type, compression, uncompressed_bytes, payload_blob
        ) VALUES (?, ?, 'zlib', ?, ?)
        """,
        (digest, content_type, len(payload_bytes), compressed),
    )

    cur = raw_conn.execute(
        """
        INSERT OR IGNORE INTO raw_captures (
            source_id, source_record_id, source_url, http_status,
            http_etag, http_last_modified, payload_sha256
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_id,
            source_record_id,
            source_url,
            http_status,
            http_etag,
            http_last_modified,
            digest,
        ),
    )
    return digest, cur.rowcount > 0


def load_raw_payload(raw_conn: sqlite3.Connection, payload_sha256: str) -> bytes | None:
    row = raw_conn.execute(
        "SELECT compression, payload_blob FROM raw_payloads WHERE payload_sha256 = ?",
        (payload_sha256,),
    ).fetchone()
    if row is None:
        return None
    blob: bytes = row["payload_blob"]
    if row["compression"] == "zlib":
        return zlib.decompress(blob)
    return blob
