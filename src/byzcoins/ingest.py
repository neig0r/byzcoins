"""Incremental ingestion engine: watermarks, run tracking, raw archiving, and coin upserts."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db, store_raw_payload
from byzcoins.parsing import ParsedCatalogRef


@dataclass
class NormalizedImage:
    side: str = "both"  # obv | rev | both | edge | detail
    image_url: str | None = None
    local_thumb_path: str | None = None
    image_sha256: str | None = None
    phash: str | None = None
    width_px: int | None = None
    height_px: int | None = None


@dataclass
class NormalizedCoin:
    source_id: str
    source_record_id: str
    source_url: str | None = None
    raw_payload_sha256: str | None = None

    institution_or_dealer: str | None = None
    accession_or_lot_no: str | None = None
    sale_date: str | None = None
    price_amount: float | None = None
    price_currency: str | None = None
    price_usd: float | None = None
    listing_status: str | None = None

    mint_id: str | None = None
    mint_raw: str | None = None
    mint_certainty: str = "unknown"
    officina: str | None = None
    ruler_id: str | None = None
    ruler_raw: str | None = None
    co_rulers: list[str] = field(default_factory=list)
    authority_group: str = "imperial"
    denomination: str | None = None
    metal: str | None = None

    date_from: int | None = None
    date_to: int | None = None
    regnal_year: int | None = None
    indiction_year: int | None = None
    date_certainty: str = "unknown"

    weight_g: float | None = None
    diameter_mm: float | None = None
    die_axis_deg: int | None = None
    obverse_legend: str | None = None
    obverse_desc: str | None = None
    reverse_legend: str | None = None
    reverse_desc: str | None = None
    mintmark_raw: str | None = None
    overstrike_notes: str | None = None
    countermarks: str | None = None
    grade: str | None = None

    findspot_name: str | None = None
    findspot_lat: float | None = None
    findspot_lon: float | None = None
    hoard_id: str | None = None

    extra: dict[str, Any] = field(default_factory=dict)
    catalog_refs: list[ParsedCatalogRef] = field(default_factory=list)
    images: list[NormalizedImage] = field(default_factory=list)


@dataclass
class SyncStats:
    run_id: int
    source_id: str
    records_fetched: int = 0
    records_inserted: int = 0
    records_updated: int = 0
    records_unchanged: int = 0
    errors: int = 0
    cursor_end: str | None = None


def start_ingestion_run(conn: sqlite3.Connection, source_id: str) -> int:
    cur = conn.execute(
        "INSERT INTO ingestion_runs (source_id, status) VALUES (?, 'running')",
        (source_id,),
    )
    assert cur.lastrowid is not None
    return int(cur.lastrowid)


def finish_ingestion_run(
    conn: sqlite3.Connection,
    stats: SyncStats,
    *,
    status: str = "completed",
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE ingestion_runs
        SET finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            status = ?,
            records_fetched = ?,
            records_inserted = ?,
            records_updated = ?,
            records_unchanged = ?,
            error_message = ?
        WHERE run_id = ?
        """,
        (
            status,
            stats.records_fetched,
            stats.records_inserted,
            stats.records_updated,
            stats.records_unchanged,
            error_message,
            stats.run_id,
        ),
    )
    if status in ("completed", "partial") and stats.cursor_end is not None:
        conn.execute(
            """
            INSERT INTO source_watermarks (
                source_id, cursor_value, last_successful_run_id, updated_at
            ) VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            ON CONFLICT(source_id) DO UPDATE SET
                cursor_value = excluded.cursor_value,
                last_successful_run_id = excluded.last_successful_run_id,
                updated_at = excluded.updated_at
            """,
            (stats.source_id, stats.cursor_end, stats.run_id),
        )


def get_source_watermark(conn: sqlite3.Connection, source_id: str) -> str | None:
    row = conn.execute(
        "SELECT cursor_value FROM source_watermarks WHERE source_id = ?", (source_id,)
    ).fetchone()
    return str(row["cursor_value"]) if row and row["cursor_value"] is not None else None


def upsert_coin_record(
    conn: sqlite3.Connection, coin: NormalizedCoin
) -> str:
    """Upsert a normalized coin, its catalog refs, images, and singleton cluster.

    Returns 'inserted', 'updated', or 'unchanged'.
    """
    existing = conn.execute(
        "SELECT coin_id, raw_payload_sha256, cluster_id FROM coin_records WHERE source_id = ? AND source_record_id = ?",
        (coin.source_id, coin.source_record_id),
    ).fetchone()

    # Guard inverted dates cleanly before hitting CHECK constraint
    date_from, date_to = coin.date_from, coin.date_to
    if date_from is not None and date_to is not None and date_from > date_to:
        date_from, date_to = date_to, date_from

    if existing is not None:
        coin_id = int(existing["coin_id"])
        if (
            coin.raw_payload_sha256 is not None
            and existing["raw_payload_sha256"] == coin.raw_payload_sha256
        ):
            # Touch last_seen_at only if unchanged
            conn.execute(
                "UPDATE coin_records SET last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE coin_id = ?",
                (coin_id,),
            )
            return "unchanged"

        conn.execute(
            """
            UPDATE coin_records SET
                source_url = ?, raw_payload_sha256 = ?,
                institution_or_dealer = ?, accession_or_lot_no = ?, sale_date = ?,
                price_amount = ?, price_currency = ?, price_usd = ?, listing_status = ?,
                last_seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                mint_id = ?, mint_raw = ?, mint_certainty = ?, officina = ?,
                ruler_id = ?, ruler_raw = ?, co_rulers_json = ?, authority_group = ?,
                denomination = ?, metal = ?,
                date_from = ?, date_to = ?, regnal_year = ?, indiction_year = ?, date_certainty = ?,
                weight_g = ?, diameter_mm = ?, die_axis_deg = ?,
                obverse_legend = ?, obverse_desc = ?, reverse_legend = ?, reverse_desc = ?,
                mintmark_raw = ?, overstrike_notes = ?, countermarks = ?, grade = ?,
                findspot_name = ?, findspot_lat = ?, findspot_lon = ?, hoard_id = ?,
                extra_json = ?
            WHERE coin_id = ?
            """,
            (
                coin.source_url, coin.raw_payload_sha256,
                coin.institution_or_dealer, coin.accession_or_lot_no, coin.sale_date,
                coin.price_amount, coin.price_currency, coin.price_usd, coin.listing_status,
                coin.mint_id, coin.mint_raw, coin.mint_certainty, coin.officina,
                coin.ruler_id, coin.ruler_raw, json.dumps(coin.co_rulers, ensure_ascii=False),
                coin.authority_group, coin.denomination, coin.metal,
                date_from, date_to, coin.regnal_year, coin.indiction_year, coin.date_certainty,
                coin.weight_g, coin.diameter_mm, coin.die_axis_deg,
                coin.obverse_legend, coin.obverse_desc, coin.reverse_legend, coin.reverse_desc,
                coin.mintmark_raw, coin.overstrike_notes, coin.countermarks, coin.grade,
                coin.findspot_name, coin.findspot_lat, coin.findspot_lon, coin.hoard_id,
                json.dumps(coin.extra, ensure_ascii=False),
                coin_id,
            ),
        )
        _replace_children(conn, coin_id, coin)
        return "updated"

    # Insert new singleton cluster + coin record
    cluster_id = f"cl:{coin.source_id}:{coin.source_record_id}"
    conn.execute(
        """
        INSERT OR IGNORE INTO specimen_clusters (cluster_id, match_method, confidence)
        VALUES (?, 'singleton', 1.0)
        """,
        (cluster_id,),
    )
    cur = conn.execute(
        """
        INSERT INTO coin_records (
            source_id, source_record_id, source_url, raw_payload_sha256, cluster_id,
            institution_or_dealer, accession_or_lot_no, sale_date,
            price_amount, price_currency, price_usd, listing_status,
            mint_id, mint_raw, mint_certainty, officina,
            ruler_id, ruler_raw, co_rulers_json, authority_group,
            denomination, metal,
            date_from, date_to, regnal_year, indiction_year, date_certainty,
            weight_g, diameter_mm, die_axis_deg,
            obverse_legend, obverse_desc, reverse_legend, reverse_desc,
            mintmark_raw, overstrike_notes, countermarks, grade,
            findspot_name, findspot_lat, findspot_lon, hoard_id,
            extra_json
        ) VALUES (
            ?, ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?
        )
        """,
        (
            coin.source_id, coin.source_record_id, coin.source_url, coin.raw_payload_sha256, cluster_id,
            coin.institution_or_dealer, coin.accession_or_lot_no, coin.sale_date,
            coin.price_amount, coin.price_currency, coin.price_usd, coin.listing_status,
            coin.mint_id, coin.mint_raw, coin.mint_certainty, coin.officina,
            coin.ruler_id, coin.ruler_raw, json.dumps(coin.co_rulers, ensure_ascii=False),
            coin.authority_group, coin.denomination, coin.metal,
            date_from, date_to, coin.regnal_year, coin.indiction_year, coin.date_certainty,
            coin.weight_g, coin.diameter_mm, coin.die_axis_deg,
            coin.obverse_legend, coin.obverse_desc, coin.reverse_legend, coin.reverse_desc,
            coin.mintmark_raw, coin.overstrike_notes, coin.countermarks, coin.grade,
            coin.findspot_name, coin.findspot_lat, coin.findspot_lon, coin.hoard_id,
            json.dumps(coin.extra, ensure_ascii=False),
        ),
    )
    assert cur.lastrowid is not None
    coin_id = int(cur.lastrowid)
    conn.execute(
        "UPDATE specimen_clusters SET canonical_coin_id = ? WHERE cluster_id = ?",
        (coin_id, cluster_id),
    )
    _replace_children(conn, coin_id, coin)
    return "inserted"


def _replace_children(
    conn: sqlite3.Connection, coin_id: int, coin: NormalizedCoin
) -> None:
    conn.execute("DELETE FROM coin_catalog_refs WHERE coin_id = ?", (coin_id,))
    for ref in coin.catalog_refs:
        conn.execute(
            """
            INSERT OR IGNORE INTO coin_catalog_refs (coin_id, catalog, reference_no, raw_citation)
            VALUES (?, ?, ?, ?)
            """,
            (coin_id, ref.catalog, ref.reference_no, ref.raw_citation),
        )

    conn.execute("DELETE FROM coin_images WHERE coin_id = ?", (coin_id,))
    for img in coin.images:
        conn.execute(
            """
            INSERT INTO coin_images (
                coin_id, side, image_url, local_thumb_path,
                image_sha256, phash, width_px, height_px
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                coin_id,
                img.side,
                img.image_url,
                img.local_thumb_path,
                img.image_sha256,
                img.phash,
                img.width_px,
                img.height_px,
            ),
        )


def archive_and_upsert(
    coins_conn: sqlite3.Connection,
    raw_conn: sqlite3.Connection,
    *,
    coin: NormalizedCoin,
    raw_bytes: bytes,
    content_type: str,
    http_status: int | None = 200,
    http_etag: str | None = None,
    http_last_modified: str | None = None,
    force_reparse: bool = False,
) -> str:
    """Archive raw payload in raw_archive.sqlite and upsert parsed record into coins.sqlite."""
    digest, _ = store_raw_payload(
        raw_conn,
        source_id=coin.source_id,
        source_record_id=coin.source_record_id,
        payload_bytes=raw_bytes,
        content_type=content_type,
        source_url=coin.source_url,
        http_status=http_status,
        http_etag=http_etag,
        http_last_modified=http_last_modified,
    )
    coin.raw_payload_sha256 = digest
    if force_reparse:
        # Temporarily clear stored sha so upsert_coin_record performs a full field update
        coins_conn.execute(
            "UPDATE coin_records SET raw_payload_sha256 = NULL WHERE source_id = ? AND source_record_id = ?",
            (coin.source_id, coin.source_record_id),
        )
    return upsert_coin_record(coins_conn, coin)


def record_exists_with_source(
    conn: sqlite3.Connection, source_id: str, source_record_id: str
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM coin_records WHERE source_id = ? AND source_record_id = ?",
        (source_id, source_record_id),
    ).fetchone()
    return row is not None
