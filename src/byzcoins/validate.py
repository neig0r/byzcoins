"""Data quality and referential integrity validation for curated YAML and SQLite."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.seed import load_curated_yaml


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


def validate_curated_files(paths: ProjectPaths) -> ValidationReport:
    """Validate curated YAML files for consistency, chronology, and coverage."""
    report = ValidationReport()
    mints, periods, emperors, events = load_curated_yaml(paths.curated_dir)

    mint_ids: set[str] = set()
    for m in mints:
        if m.mint_id in mint_ids:
            report.errors.append(f"Duplicate mint_id: {m.mint_id}")
        mint_ids.add(m.mint_id)
        if m.latitude is None or m.longitude is None:
            report.warnings.append(f"Mint '{m.mint_id}' is missing geographic coordinates.")
        if not m.nomisma_uri:
            report.warnings.append(f"Mint '{m.mint_id}' has no Nomisma.org URI linked.")

    period_ids: set[str] = set()
    periods_by_mint: dict[str, list] = defaultdict(list)
    for p in periods:
        if p.period_id in period_ids:
            report.errors.append(f"Duplicate period_id: {p.period_id}")
        period_ids.add(p.period_id)
        if p.mint_id not in mint_ids:
            report.errors.append(
                f"Period '{p.period_id}' references unknown mint_id '{p.mint_id}'."
            )
        if not p.metals:
            report.warnings.append(f"Period '{p.period_id}' has no metals listed.")
        if not p.citations:
            report.warnings.append(f"Period '{p.period_id}' has no citations listed.")
        periods_by_mint[p.mint_id].append(p)

    for mid in sorted(mint_ids):
        plist = periods_by_mint.get(mid, [])
        if not plist:
            report.errors.append(f"Mint '{mid}' has no operating periods defined.")
            continue
        sorted_p = sorted(plist, key=lambda x: (x.start_year, x.end_year))
        for prev, curr in zip(sorted_p, sorted_p[1:]):
            # Boundary touching (e.g., 1204 -> 1204 handoff) is valid; strict overlap is an error.
            if prev.end_year > curr.start_year:
                report.errors.append(
                    f"Overlapping periods for mint '{mid}': "
                    f"{prev.period_id} ({prev.start_year}-{prev.end_year}) overlaps "
                    f"{curr.period_id} ({curr.start_year}-{curr.end_year})."
                )

    ruler_ids: set[str] = set()
    for e in emperors:
        if e.ruler_id in ruler_ids:
            report.errors.append(f"Duplicate ruler_id: {e.ruler_id}")
        ruler_ids.add(e.ruler_id)

    event_ids: set[str] = set()
    for ev in events:
        if ev.event_id in event_ids:
            report.errors.append(f"Duplicate event_id: {ev.event_id}")
        event_ids.add(ev.event_id)

    return report


def validate_database(paths: ProjectPaths) -> ValidationReport:
    """Validate the seeded SQLite database (FK integrity + row counts + curated checks)."""
    report = validate_curated_files(paths)
    if not paths.coins_db.exists():
        report.errors.append(f"Database file does not exist: {paths.coins_db}")
        return report

    with open_db(paths.coins_db) as conn:
        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        for row in fk_violations:
            report.errors.append(f"SQLite FK violation: {dict(row)}")

        mint_count = conn.execute("SELECT COUNT(*) FROM mints").fetchone()[0]
        period_count = conn.execute("SELECT COUNT(*) FROM mint_periods").fetchone()[0]
        if mint_count == 0:
            report.errors.append("Table 'mints' is empty; run `byzcoins seed`.")
        if period_count == 0:
            report.errors.append("Table 'mint_periods' is empty; run `byzcoins seed`.")

        # Check any ingested coin records (Phase 2+) whose dates fall outside mint operating spans.
        out_of_range = conn.execute(
            """
            SELECT c.coin_id, c.mint_id, c.date_from, c.date_to
            FROM coin_records c
            WHERE c.mint_id IS NOT NULL
              AND c.date_from IS NOT NULL
              AND c.date_to IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM mint_periods p
                  WHERE p.mint_id = c.mint_id
                    AND p.start_year <= c.date_to + 5
                    AND p.end_year >= c.date_from - 5
              )
            LIMIT 25
            """
        ).fetchall()
        for row in out_of_range:
            report.warnings.append(
                f"Coin {row['coin_id']} ({row['date_from']}-{row['date_to']}) falls outside "
                f"documented operating periods for mint '{row['mint_id']}'."
            )

    return report
