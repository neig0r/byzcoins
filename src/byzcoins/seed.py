"""Idempotent loader from curated YAML files into coins.sqlite."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

import yaml

from byzcoins.config import ProjectPaths
from byzcoins.db import init_databases, open_db
from byzcoins.models import (
    CuratedEmperorsFile,
    CuratedEventsFile,
    CuratedMintsFile,
    CuratedPeriodsFile,
    Emperor,
    HistoricalEvent,
    Mint,
    MintPeriod,
)

# Registry of planned Phase 2–3 upstream sources (metadata only in Phase 1).
DEFAULT_SOURCES: list[dict[str, Any]] = [
    {
        "source_id": "ans_mantis",
        "name": "American Numismatic Society (MANTIS)",
        "source_type": "museum",
        "base_url": "https://numismatics.org/search/",
        "license": "CC0 / Public Domain (metadata)",
        "notes": "~14,000 Byzantine coins & seals; NUDS XML, JSON-LD, RDF, CSV exports.",
    },
    {
        "source_id": "ikmk",
        "name": "IKMK Network (Münzkabinett Berlin & Partners)",
        "source_type": "museum",
        "base_url": "https://ikmk.net/",
        "license": "Open Access / CC BY-SA (varies by cabinet)",
        "notes": "35+ European museum coin cabinets; JSON, LIDO, XML exports with Nomisma URIs.",
    },
    {
        "source_id": "doaks",
        "name": "Dumbarton Oaks Online Catalogue",
        "source_type": "museum",
        "base_url": "https://www.doaks.org/",
        "license": "Research / Educational",
        "notes": "~12,000 Byzantine coins (Dumbarton Oaks & Whittemore collections).",
    },
    {
        "source_id": "nomismata",
        "name": "NOMISMATA Byzantine Coin Finds Database (UniTS)",
        "source_type": "excavation",
        "base_url": "https://byzantine.units.it/",
        "license": "Academic Open Consultation",
        "notes": "Geo- and chrono-referenced archaeological Byzantine coin finds (498–1453).",
    },
    {
        "source_id": "flame",
        "name": "FLAME (Framing the Late Antique & Early Medieval Economy)",
        "source_type": "hoard",
        "base_url": "https://coinage.princeton.edu/",
        "license": "Open Research Dataset",
        "notes": "Princeton geolocated coin groups & hoards (4th–8th centuries).",
    },
    {
        "source_id": "wildwinds",
        "name": "Wildwinds Byzantine Reference Archive",
        "source_type": "reference",
        "base_url": "https://www.wildwinds.com/",
        "license": "Educational Reference",
        "notes": "Auction/dealer specimen archive indexed by Sear (SB) numbers.",
    },
    {
        "source_id": "commercial_import",
        "name": "Commercial Shops & Auction Exports (Local Import)",
        "source_type": "auction",
        "base_url": None,
        "license": "User-imported personal research exports",
        "notes": "Manual or API-authorized CSV/JSON imports from VCoins, MA-Shops, CNG, NumisBids, etc.",
    },
]


def normalize_token(text: str) -> str:
    """Lowercase, strip accents/diacritics, and collapse whitespace for alias lookup."""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_marks.split())


def load_curated_yaml(curated_dir: Path) -> tuple[
    list[Mint], list[MintPeriod], list[Emperor], list[HistoricalEvent]
]:
    mints_raw = yaml.safe_load((curated_dir / "mints.yaml").read_text(encoding="utf-8"))
    periods_raw = yaml.safe_load(
        (curated_dir / "mint_periods.yaml").read_text(encoding="utf-8")
    )
    emperors_raw = yaml.safe_load(
        (curated_dir / "emperors.yaml").read_text(encoding="utf-8")
    )
    events_raw = yaml.safe_load(
        (curated_dir / "historical_events.yaml").read_text(encoding="utf-8")
    )

    mints = CuratedMintsFile.model_validate(mints_raw).mints
    periods = CuratedPeriodsFile.model_validate(periods_raw).mint_periods
    emperors = CuratedEmperorsFile.model_validate(emperors_raw).emperors
    events = CuratedEventsFile.model_validate(events_raw).historical_events
    return mints, periods, emperors, events


def _upsert_curated_data(
    conn: sqlite3.Connection,
    mints: list[Mint],
    periods: list[MintPeriod],
    emperors: list[Emperor],
    events: list[HistoricalEvent],
) -> dict[str, int]:
    # 1. Upsert mints
    for m in mints:
        conn.execute(
            """
            INSERT INTO mints (
                mint_id, name, ancient_names_json, region, modern_country,
                latitude, longitude, principal, nomisma_uri, pleiades_uri,
                wikidata_qid, mintmarks_json, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(mint_id) DO UPDATE SET
                name = excluded.name,
                ancient_names_json = excluded.ancient_names_json,
                region = excluded.region,
                modern_country = excluded.modern_country,
                latitude = excluded.latitude,
                longitude = excluded.longitude,
                principal = excluded.principal,
                nomisma_uri = excluded.nomisma_uri,
                pleiades_uri = excluded.pleiades_uri,
                wikidata_qid = excluded.wikidata_qid,
                mintmarks_json = excluded.mintmarks_json,
                notes = excluded.notes
            """,
            (
                m.mint_id,
                m.name,
                json.dumps(m.ancient_names, ensure_ascii=False),
                m.region,
                m.modern_country,
                m.latitude,
                m.longitude,
                1 if m.principal else 0,
                m.nomisma_uri,
                m.pleiades_uri,
                m.wikidata_qid,
                json.dumps(m.mintmarks, ensure_ascii=False),
                m.notes,
            ),
        )

    # 2. Rebuild mint_aliases cleanly from curated YAML (principal mints take priority on shared marks)
    conn.execute("DELETE FROM mint_aliases")
    # Identify dismissed-only mints so they never hijack an active mint's alias/mark.
    dismissed_mints = {
        m.mint_id
        for m in mints
        if all(p.status == "dismissed" for p in periods if p.mint_id == m.mint_id)
        and any(p.mint_id == m.mint_id for p in periods)
    }

    ordered_mints = sorted(
        mints,
        key=lambda m: (
            0 if m.principal else 1,
            1 if m.mint_id in dismissed_mints else 0,
            m.mint_id,
        ),
    )

    alias_count = 0
    seen_aliases: set[str] = set()
    for m in ordered_mints:
        candidates: list[tuple[str, str]] = [
            (m.name, "name"),
            (m.mint_id.replace("_", " "), "name"),
        ]
        candidates.extend((an, "historical") for an in m.ancient_names)
        candidates.extend((al, "dealer_variant") for al in m.aliases)
        candidates.extend((mk, "mintmark") for mk in m.mintmarks)

        for raw_alias, alias_type in candidates:
            norm = normalize_token(raw_alias)
            if not norm or norm in seen_aliases:
                continue
            # Single-letter mintmarks (like 'C', 'P', 'S', 'T', 'X') are too ambiguous for global alias lookup;
            # they remain stored in mints.mintmarks_json for contextual matching.
            if alias_type == "mintmark" and len(norm) < 2:
                continue
            seen_aliases.add(norm)
            conn.execute(
                "INSERT INTO mint_aliases (alias, mint_id, alias_type) VALUES (?, ?, ?)",
                (norm, m.mint_id, alias_type),
            )
            alias_count += 1

    # 3. Upsert mint_periods
    for p in periods:
        conn.execute(
            """
            INSERT INTO mint_periods (
                period_id, mint_id, start_year, end_year, date_precision,
                authority_group, authority_label, metals_json, officina_count,
                status, citations_json, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(period_id) DO UPDATE SET
                mint_id = excluded.mint_id,
                start_year = excluded.start_year,
                end_year = excluded.end_year,
                date_precision = excluded.date_precision,
                authority_group = excluded.authority_group,
                authority_label = excluded.authority_label,
                metals_json = excluded.metals_json,
                officina_count = excluded.officina_count,
                status = excluded.status,
                citations_json = excluded.citations_json,
                notes = excluded.notes
            """,
            (
                p.period_id,
                p.mint_id,
                p.start_year,
                p.end_year,
                p.date_precision,
                p.authority_group,
                p.authority_label,
                json.dumps(p.metals),
                p.officina_count,
                p.status,
                json.dumps(p.citations, ensure_ascii=False),
                p.notes,
            ),
        )

    # 4. Upsert emperors
    for e in emperors:
        conn.execute(
            """
            INSERT INTO emperors (
                ruler_id, name, dynasty, reign_start, reign_end,
                authority_group, nomisma_uri, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ruler_id) DO UPDATE SET
                name = excluded.name,
                dynasty = excluded.dynasty,
                reign_start = excluded.reign_start,
                reign_end = excluded.reign_end,
                authority_group = excluded.authority_group,
                nomisma_uri = excluded.nomisma_uri,
                notes = excluded.notes
            """,
            (
                e.ruler_id,
                e.name,
                e.dynasty,
                e.reign_start,
                e.reign_end,
                e.authority_group,
                e.nomisma_uri,
                e.notes,
            ),
        )

    # 5. Upsert historical_events
    for ev in events:
        conn.execute(
            """
            INSERT INTO historical_events (
                event_id, year, end_year, label, category, description
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET
                year = excluded.year,
                end_year = excluded.end_year,
                label = excluded.label,
                category = excluded.category,
                description = excluded.description
            """,
            (
                ev.event_id,
                ev.year,
                ev.end_year,
                ev.label,
                ev.category,
                ev.description,
            ),
        )

    # 6. Upsert default source catalog metadata
    for src in DEFAULT_SOURCES:
        conn.execute(
            """
            INSERT INTO sources (source_id, name, source_type, base_url, license, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                name = excluded.name,
                source_type = excluded.source_type,
                base_url = excluded.base_url,
                license = excluded.license,
                notes = excluded.notes
            """,
            (
                src["source_id"],
                src["name"],
                src["source_type"],
                src["base_url"],
                src["license"],
                src["notes"],
            ),
        )

    return {
        "mints": len(mints),
        "mint_aliases": alias_count,
        "mint_periods": len(periods),
        "emperors": len(emperors),
        "historical_events": len(events),
        "sources": len(DEFAULT_SOURCES),
    }


def seed_curated_database(paths: ProjectPaths) -> dict[str, int]:
    """Ensure schemas exist and idempotently seed all curated YAML reference data."""
    init_databases(paths)
    mints, periods, emperors, events = load_curated_yaml(paths.curated_dir)
    with open_db(paths.coins_db) as conn:
        return _upsert_curated_data(conn, mints, periods, emperors, events)
