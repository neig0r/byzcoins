"""Metropolitan Museum of Art (Met) Open Access CC0 CSV connector for Byzantine coins.

Filters the official Met Open Access `MetObjects.csv` (from `github.com/metmuseum/openaccess`)
for Byzantine-era coins (491–1461 CE), reconciles mints, rulers, metals, denominations, and
metric diameters, and archives each matched row into `coins.sqlite` and `raw_archive.sqlite`.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.ingest import (
    NormalizedCoin,
    SyncStats,
    archive_and_upsert,
    finish_ingestion_run,
    start_ingestion_run,
)
from byzcoins.parsing import extract_catalog_refs, normalize_metal, parse_year_int
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "met_museum"

_COIN_KEYWORDS = (
    "coin",
    "solidus",
    "solidi",
    "tremissis",
    "semissis",
    "follis",
    "folles",
    "nummi",
    "nummus",
    "histamenon",
    "hyperpyron",
    "miliaresion",
    "hexagram",
    "nomisma",
    "tetarteron",
    "trachy",
    "stavraton",
    "aspron",
)

_BYZ_RULER_HINTS = (
    "anastasius",
    "justin",
    "justinian",
    "tiberius ii",
    "maurice",
    "mauricius",
    "phocas",
    "heraclius",
    "constans ii",
    "constantine iv",
    "constantine v",
    "constantine vii",
    "constantine viii",
    "constantine ix",
    "constantine x",
    "theophilos",
    "theophilus",
    "basil i",
    "basil ii",
    "romanus",
    "romanos",
    "nikephoros",
    "nicephorus",
    "michael vii",
    "alexius",
    "alexios",
    "john i",
    "john ii",
    "manuel i",
    "isaac ii",
    "andronikos",
    "andronicus",
)

_DENOM_MAP: tuple[tuple[str, str], ...] = (
    ("hyperpyron", "Hyperpyron"),
    ("histamenon", "Histamenon"),
    ("solidus", "Solidus"),
    ("semissis", "Semissis"),
    ("tremissis", "Tremissis"),
    ("miliaresion", "Miliaresion"),
    ("hexagram", "Hexagram"),
    ("stavraton", "Stavraton"),
    ("nomisma", "Nomisma"),
    ("trachy", "Trachy"),
    ("tetarteron", "Tetarteron"),
    ("follis", "Follis"),
    ("40 nummi", "Follis"),
    ("20 nummi", "Half Follis"),
    ("10 nummi", "Decanummium"),
    ("5 nummi", "Pentanummium"),
)

_DIM_MM_RE = re.compile(r"\((\d+(?:\.\d+)?)\s*(?:x|×)?[^)]*?mm\)", re.IGNORECASE)
_DIM_CM_RE = re.compile(r"\((\d+(?:\.\d+)?)\s*(?:x|×)?[^)]*?cm\)", re.IGNORECASE)
_WEIGHT_G_RE = re.compile(r"(\d+(?:\.\d+)?)\s*g\b", re.IGNORECASE)


def is_met_byzantine_coin(row: dict[str, Any], *, byzantine_era_only: bool = True) -> bool:
    """Return True if a MetObjects.csv row represents a Byzantine-era coin."""
    cls = str(row.get("Classification") or "").lower()
    oname = str(row.get("Object Name") or "").lower()
    title = str(row.get("Title") or "").lower()
    cult = str(row.get("Culture") or "").lower()
    period = str(row.get("Period") or "").lower()

    is_coin = (
        "coin" in cls
        or "coin" in oname
        or any(w in oname for w in _COIN_KEYWORDS)
    )
    if not is_coin:
        return False
    # Exclude non-coin numismatic objects like coin weights or jewelry pendants mounted with coins
    if any(skip in oname for skip in ("weight", "pendant", "ring", "bracelet", "necklace", "earring", "medallion", "brooch")):
        return False

    date_from = parse_year_int(row.get("Object Begin Date"))
    date_to = parse_year_int(row.get("Object End Date"))
    if byzantine_era_only:
        if date_to is not None and date_to < 491:
            return False
        if date_from is not None and date_from > 1465:
            return False
        if date_from is None and date_to is None:
            return False

    is_byz = (
        "byzantin" in cult
        or "byzantin" in title
        or "byzantin" in period
        or any(h in title for h in _BYZ_RULER_HINTS)
    )
    return is_byz


def parse_met_row(conn: sqlite3.Connection, row: dict[str, Any]) -> NormalizedCoin:
    """Convert a matched MetObjects.csv row into a NormalizedCoin."""
    obj_id = str(row.get("Object ID") or "").strip()
    if not obj_id:
        raise ValueError("Met CSV row missing Object ID")

    obj_no = str(row.get("Object Number") or obj_id).strip()
    title = str(row.get("Title") or row.get("Object Name") or "").strip()
    oname = str(row.get("Object Name") or "").strip()
    medium = str(row.get("Medium") or "").strip()
    dims = str(row.get("Dimensions") or "").strip()
    city = str(row.get("City") or "").strip()
    region = str(row.get("Region") or "").strip()
    reign_col = str(row.get("Reign") or "").strip()

    date_from = parse_year_int(row.get("Object Begin Date"))
    date_to = parse_year_int(row.get("Object End Date"))
    if date_from is not None and date_to is None:
        date_to = date_from
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    # Fix common Met OCR typo 'Justin Il' -> 'Justin II'
    title_clean = re.sub(r"\bJustin\s+Il\b", "Justin II", title)

    # Metal & denomination
    metal = normalize_metal(medium)
    if metal is None or metal == "UNKNOWN":
        metal = normalize_metal(title_clean)
        if metal == "UNKNOWN":
            metal = None

    denomination = None
    low_blob = f"{oname} {title_clean}".lower()
    for needle, canon in _DENOM_MAP:
        if needle in low_blob:
            denomination = canon
            break
    if denomination is None and oname and oname.lower() not in ("coin", "coins"):
        denomination = oname

    # Mint reconciliation
    mint_id = None
    mint_raw = city or region or None
    mint_certainty = "unattributed"
    for cand in (city, region, title_clean):
        if not cand:
            continue
        mm = resolve_mint(conn, cand, year=mid_year)
        if mm is not None:
            mint_id = mm.mint_id
            mint_certainty = "confirmed" if cand == city and mm.confidence >= 0.95 else "probable"
            break

    # Ruler reconciliation
    ruler_id = None
    ruler_raw = reign_col or None
    for cand in (reign_col, title_clean):
        if not cand:
            continue
        rm = resolve_ruler(conn, cand, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id
            if ruler_raw is None:
                ruler_raw = rm.ruler_name
            break

    # Diameter (mm) & weight (g) from Dimensions prose
    diameter_mm: float | None = None
    if m_mm := _DIM_MM_RE.search(dims):
        val = float(m_mm.group(1))
        if 5.0 <= val <= 60.0:
            diameter_mm = round(val, 2)
    elif m_cm := _DIM_CM_RE.search(dims):
        val = float(m_cm.group(1)) * 10.0
        if 5.0 <= val <= 60.0:
            diameter_mm = round(val, 2)

    weight_g: float | None = None
    if m_wt := _WEIGHT_G_RE.search(dims):
        val = float(m_wt.group(1))
        if 0.1 <= val <= 100.0:
            weight_g = round(val, 2)

    source_url = (
        str(row.get("Link Resource") or "").strip()
        or f"https://www.metmuseum.org/art/collection/search/{obj_id}"
    )
    catalog_refs = extract_catalog_refs([title_clean, str(row.get("Credit Line") or "")])

    extra = {
        "title": title,
        "object_name": oname or None,
        "culture": row.get("Culture") or None,
        "department": row.get("Department") or None,
        "object_date": row.get("Object Date") or None,
        "medium": medium or None,
        "dimensions": dims or None,
        "credit_line": row.get("Credit Line") or None,
        "is_public_domain": row.get("Is Public Domain") or None,
        "wikidata_url": row.get("Object Wikidata URL") or None,
    }
    extra = {k: v for k, v in extra.items() if v}

    return NormalizedCoin(
        source_id=SOURCE_ID,
        source_record_id=obj_id,
        source_url=source_url,
        institution_or_dealer="The Metropolitan Museum of Art",
        accession_or_lot_no=obj_no,
        mint_id=mint_id,
        mint_raw=mint_raw,
        mint_certainty=mint_certainty,
        ruler_id=ruler_id,
        ruler_raw=ruler_raw,
        authority_group="imperial",
        denomination=denomination,
        metal=metal,
        date_from=date_from,
        date_to=date_to,
        date_certainty="exact_year"
        if date_from is not None and date_from == date_to
        else "reign"
        if date_from is not None
        else "unknown",
        weight_g=weight_g,
        diameter_mm=diameter_mm,
        catalog_refs=catalog_refs,
        extra=extra,
    )


def import_met_csv(
    paths: ProjectPaths,
    *,
    csv_path: Path,
    byzantine_era_only: bool = True,
) -> SyncStats:
    """Stream-filter MetObjects.csv and incrementally import Byzantine coins."""
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        coins_conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
            VALUES (
                'met_museum',
                'The Metropolitan Museum of Art (Open Access CSV)',
                'museum',
                'https://github.com/metmuseum/openaccess',
                'CC0 1.0 Public Domain',
                'Filtered Byzantine-era coins from the official Met Open Access MetObjects.csv.'
            )
            """
        )
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None
        try:
            with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    if not is_met_byzantine_coin(row, byzantine_era_only=byzantine_era_only):
                        continue
                    try:
                        coin = parse_met_row(coins_conn, row)
                        raw_bytes = json.dumps(
                            {k: v for k, v in row.items() if v},
                            sort_keys=True,
                            ensure_ascii=False,
                        ).encode("utf-8")
                        outcome = archive_and_upsert(
                            coins_conn,
                            raw_conn,
                            coin=coin,
                            raw_bytes=raw_bytes,
                            content_type="application/json",
                        )
                        stats.records_fetched += 1
                        if outcome == "inserted":
                            stats.records_inserted += 1
                        elif outcome == "updated":
                            stats.records_updated += 1
                        else:
                            stats.records_unchanged += 1
                    except Exception:
                        stats.errors += 1

            stats.cursor_end = csv_path.name
            coins_conn.commit()
            raw_conn.commit()
        except Exception as exc:
            status = "partial" if stats.records_fetched > 0 else "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats
