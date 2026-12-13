-- Byzantine Coin Research Corpus — Cold Raw Payload Archive Schema (v1)
-- Stored in a separate SQLite file (raw_archive.sqlite) so the main query DB
-- stays compact and fast while preserving 100% of original upstream responses.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS raw_payloads (
    payload_sha256 TEXT PRIMARY KEY,
    content_type TEXT NOT NULL,            -- application/json, application/xml, text/html, text/csv
    compression TEXT NOT NULL DEFAULT 'zlib' CHECK (compression IN ('none', 'zlib', 'gzip')),
    uncompressed_bytes INTEGER NOT NULL,
    payload_blob BLOB NOT NULL,
    first_stored_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS raw_captures (
    capture_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    source_record_id TEXT NOT NULL,
    source_url TEXT,
    http_status INTEGER,
    http_etag TEXT,
    http_last_modified TEXT,
    fetched_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    payload_sha256 TEXT NOT NULL REFERENCES raw_payloads(payload_sha256),
    UNIQUE (source_id, source_record_id, payload_sha256)
);

CREATE INDEX IF NOT EXISTS idx_raw_captures_lookup
    ON raw_captures(source_id, source_record_id, fetched_at DESC);
