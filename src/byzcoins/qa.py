"""Corpus data quality & reconciliation QA audit reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db


@dataclass
class QAReport:
    total_coins: int = 0
    by_source: list[dict[str, Any]] = field(default_factory=list)
    by_metal: list[dict[str, Any]] = field(default_factory=list)
    top_mints: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, float] = field(default_factory=dict)
    unmapped_mints: list[tuple[str, int]] = field(default_factory=list)
    unmapped_rulers: list[tuple[str, int]] = field(default_factory=list)
    out_of_period_anomalies: list[dict[str, Any]] = field(default_factory=list)
    watermarks: list[dict[str, Any]] = field(default_factory=list)


def build_qa_report(
    paths: ProjectPaths, *, source_id: str | None = None
) -> QAReport:
    """Compute attribution coverage, unmapped strings, and chronological anomalies."""
    report = QAReport()
    where_plain = "WHERE source_id = ?" if source_id else ""
    where_c = "WHERE c.source_id = ?" if source_id else ""
    params: tuple[Any, ...] = (source_id,) if source_id else ()

    with open_db(paths.coins_db) as conn:
        report.total_coins = int(
            conn.execute(f"SELECT COUNT(*) FROM coin_records {where_plain}", params).fetchone()[0]
        )

        # Breakdown by source
        src_rows = conn.execute(
            f"""
            SELECT c.source_id, s.source_type, COUNT(*) AS cnt,
                   SUM(CASE WHEN c.mint_id IS NOT NULL THEN 1 ELSE 0 END) AS mint_mapped,
                   SUM(CASE WHEN c.ruler_id IS NOT NULL THEN 1 ELSE 0 END) AS ruler_mapped
            FROM coin_records c
            JOIN sources s ON s.source_id = c.source_id
            {where_c}
            GROUP BY c.source_id
            ORDER BY cnt DESC
            """,
            params,
        ).fetchall()
        report.by_source = [dict(r) for r in src_rows]

        # Breakdown by metal
        mat_rows = conn.execute(
            f"""
            SELECT COALESCE(metal, 'NULL') AS metal, COUNT(*) AS cnt
            FROM coin_records
            {where_plain}
            GROUP BY COALESCE(metal, 'NULL')
            ORDER BY cnt DESC
            """,
            params,
        ).fetchall()
        report.by_metal = [dict(r) for r in mat_rows]

        # Top attributed mints
        mint_rows = conn.execute(
            f"""
            SELECT COALESCE(m.name, '(Unattributed)') AS mint_name,
                   COALESCE(c.mint_id, 'unattributed') AS mint_id,
                   COUNT(*) AS cnt
            FROM coin_records c
            LEFT JOIN mints m ON m.mint_id = c.mint_id
            {where_c}
            GROUP BY COALESCE(c.mint_id, 'unattributed')
            ORDER BY cnt DESC
            LIMIT 15
            """,
            params,
        ).fetchall()
        report.top_mints = [dict(r) for r in mint_rows]

        # Field coverage rates
        if report.total_coins > 0:
            cov = conn.execute(
                f"""
                SELECT
                    SUM(CASE WHEN mint_id IS NOT NULL THEN 1 ELSE 0 END) AS has_mint,
                    SUM(CASE WHEN ruler_id IS NOT NULL THEN 1 ELSE 0 END) AS has_ruler,
                    SUM(CASE WHEN date_from IS NOT NULL AND date_to IS NOT NULL THEN 1 ELSE 0 END) AS has_dates,
                    SUM(CASE WHEN metal IS NOT NULL AND metal != 'UNKNOWN' THEN 1 ELSE 0 END) AS has_metal,
                    SUM(CASE WHEN weight_g IS NOT NULL THEN 1 ELSE 0 END) AS has_weight,
                    SUM(CASE WHEN diameter_mm IS NOT NULL THEN 1 ELSE 0 END) AS has_diameter,
                    SUM(CASE WHEN EXISTS (SELECT 1 FROM coin_catalog_refs r WHERE r.coin_id = coin_records.coin_id) THEN 1 ELSE 0 END) AS has_refs,
                    SUM(CASE WHEN EXISTS (SELECT 1 FROM coin_images i WHERE i.coin_id = coin_records.coin_id) THEN 1 ELSE 0 END) AS has_images
                FROM coin_records
                {where_plain}
                """,
                params,
            ).fetchone()
            n = float(report.total_coins)
            report.coverage = {
                "mint_mapped_pct": round(100.0 * (cov["has_mint"] or 0) / n, 1),
                "ruler_mapped_pct": round(100.0 * (cov["has_ruler"] or 0) / n, 1),
                "dates_pct": round(100.0 * (cov["has_dates"] or 0) / n, 1),
                "metal_pct": round(100.0 * (cov["has_metal"] or 0) / n, 1),
                "weight_pct": round(100.0 * (cov["has_weight"] or 0) / n, 1),
                "diameter_pct": round(100.0 * (cov["has_diameter"] or 0) / n, 1),
                "catalog_refs_pct": round(100.0 * (cov["has_refs"] or 0) / n, 1),
                "images_pct": round(100.0 * (cov["has_images"] or 0) / n, 1),
            }

        # Top unmapped raw mints & rulers
        and_src = "AND source_id = ?" if source_id else ""
        unmapped_m = conn.execute(
            f"""
            SELECT mint_raw, COUNT(*) AS cnt
            FROM coin_records
            WHERE mint_id IS NULL AND mint_raw IS NOT NULL AND trim(mint_raw) != '' {and_src}
            GROUP BY mint_raw
            ORDER BY cnt DESC
            LIMIT 15
            """,
            params,
        ).fetchall()
        report.unmapped_mints = [(str(r["mint_raw"]), int(r["cnt"])) for r in unmapped_m]

        unmapped_r = conn.execute(
            f"""
            SELECT ruler_raw, COUNT(*) AS cnt
            FROM coin_records
            WHERE ruler_id IS NULL AND ruler_raw IS NOT NULL AND trim(ruler_raw) != '' {and_src}
            GROUP BY ruler_raw
            ORDER BY cnt DESC
            LIMIT 15
            """,
            params,
        ).fetchall()
        report.unmapped_rulers = [(str(r["ruler_raw"]), int(r["cnt"])) for r in unmapped_r]

        # Chronological anomalies: coin dates outside mint's documented operating periods (±5y grace)
        anom = conn.execute(
            f"""
            SELECT c.coin_id, c.source_id, c.source_record_id, c.mint_id, m.name AS mint_name,
                   c.date_from, c.date_to, c.ruler_raw
            FROM coin_records c
            JOIN mints m ON m.mint_id = c.mint_id
            WHERE c.mint_id IS NOT NULL
              AND c.date_from IS NOT NULL
              AND c.date_to IS NOT NULL
              {and_src.replace('source_id', 'c.source_id')}
              AND NOT EXISTS (
                  SELECT 1 FROM mint_periods p
                  WHERE p.mint_id = c.mint_id
                    AND p.start_year <= c.date_to + 5
                    AND p.end_year >= c.date_from - 5
              )
            ORDER BY c.date_from ASC
            LIMIT 25
            """,
            params,
        ).fetchall()
        report.out_of_period_anomalies = [dict(r) for r in anom]

        # Watermarks
        wm_rows = conn.execute(
            """
            SELECT w.source_id, w.cursor_value, w.updated_at, r.status, r.records_inserted, r.records_updated
            FROM source_watermarks w
            LEFT JOIN ingestion_runs r ON r.run_id = w.last_successful_run_id
            ORDER BY w.updated_at DESC
            """
        ).fetchall()
        report.watermarks = [dict(r) for r in wm_rows]

    return report
