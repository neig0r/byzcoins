"""Generic archaeological excavation & published site-catalog CSV importer.

Designed to ingest post-750 CE (and full-span) Byzantine archaeological ground truth
from published excavation summary tables (e.g., Corinth, Athenian Agora, Sardis,
Amorium, Pergamon, Cherson) as well as structured findspot CSV exports (e.g.,
NOMISMATA or UK Portable Antiquities Scheme).

Supports both specimen-level rows (`quantity = 1`) and published summary-table rows
(`quantity > 1`, stored in `extra_json['group_coin_count']` so Phase 4 physical-coin
aoristic analytics weight them identically to FLAME coin groups).

Includes a configurable `--min-year` guard (default `750`) to prevent double-counting
Early Byzantine (`498–750 CE`) excavation finds already present in Princeton FLAME.
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.enrich import SearCatalogIndex
from byzcoins.ingest import (
    NormalizedCoin,
    SyncStats,
    archive_and_upsert,
    finish_ingestion_run,
    start_ingestion_run,
)
from byzcoins.parsing import (
    extract_catalog_refs,
    extract_officina,
    normalize_metal,
    parse_float_measure,
    parse_year_int,
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "excavation_csv"


def _ci_get(row: dict[str, str], *keys: str) -> str | None:
    lowered = {
        k.strip().lower(): (v.strip() if v is not None else "")
        for k, v in row.items()
        if k is not None
    }
    for k in keys:
        val = lowered.get(k.lower())
        if val:
            return val
    return None


def _ensure_excavation_source(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    source_name: str | None = None,
    base_url: str | None = None,
    notes: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
        VALUES (?, ?, 'excavation', ?, ?, ?)
        """,
        (
            source_id,
            source_name or f"Published Archaeological Excavation Finds ({source_id})",
            base_url,
            "Factual summary counts & scholarly citations from published excavation catalogs",
            notes or "Post-750 CE Byzantine archaeological excavation coin finds.",
        ),
    )


def _lookup_emperor_dates(conn: sqlite3.Connection, ruler_id: str) -> tuple[int | None, int | None]:
    row = conn.execute(
        "SELECT reign_start, reign_end FROM emperors WHERE ruler_id = ?",
        (ruler_id,),
    ).fetchone()
    if row is None:
        return None, None
    return (
        int(row["reign_start"]) if row["reign_start"] is not None else None,
        int(row["reign_end"]) if row["reign_end"] is not None else None,
    )


def _infer_authority_group(ruler_id: str | None, mint_id: str | None, raw_auth: str | None) -> str:
    if raw_auth and raw_auth.strip().lower() in {
        "imperial",
        "successor_state",
        "usurper_autonomous",
        "latin_imitative",
    }:
        return raw_auth.strip().lower()
    if ruler_id == "latin_rulers":
        return "latin_imitative"
    if ruler_id and (
        ruler_id.endswith("_trebizond")
        or ruler_id.endswith("_epiros")
        or ruler_id
        in {
            "theodore_i_laskaris",
            "john_iii_vatatzes",
            "theodore_ii_laskaris",
            "john_iv_laskaris",
            "theodore_komnenos_doukas",
            "manuel_komnenos_doukas",
            "john_komnenos_doukas",
        }
    ):
        return "successor_state"
    if mint_id in {"trebizond", "nicaea", "magnesia", "arta"}:
        return "successor_state"
    return "imperial"


def parse_excavation_row(
    conn: sqlite3.Connection,
    row: dict[str, str],
    *,
    row_index: int,
    source_id: str = SOURCE_ID,
    file_stem: str = "excavation",
    sear_index: SearCatalogIndex | None = None,
) -> NormalizedCoin:
    """Parse a standardized excavation summary/specimen CSV row into a reconciled NormalizedCoin."""
    site_name = (
        _ci_get(row, "site_name", "site", "findspot_name", "findspot name", "findspot", "findspot location", "location")
        or file_stem
    )
    region = _ci_get(row, "region", "area", "macroarea", "province")
    lat = parse_float_measure(_ci_get(row, "lat", "latitude", "y"))
    lon = parse_float_measure(_ci_get(row, "lon", "lng", "longitude", "x"))
    bibliography = _ci_get(row, "bibliography", "source (author/date)", "source", "citation", "publication")
    context_type = _ci_get(row, "context_type", "context", "kind_of_findspot", "kind of findspot", "find_type") or "excavation_summary"
    hoard_id = _ci_get(row, "hoard_id", "hoard", "deposit", "locus")

    date_from = parse_year_int(
        _ci_get(row, "date_from", "date start", "start_year", "year_from", "from_year", "after")
    )
    date_to = parse_year_int(
        _ci_get(row, "date_to", "date end", "end_year", "year_to", "to_year", "before")
    )
    if date_from is not None and date_to is None:
        date_to = date_from
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    ruler_raw = _ci_get(row, "ruler", "emperor", "issuer", "issuing authority", "authority")
    ruler_id = None
    if ruler_raw:
        rm = resolve_ruler(conn, ruler_raw, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id

    # If dates were not provided in the CSV, inherit canonical reign span from emperors registry
    if date_from is None and ruler_id is not None:
        r_start, r_end = _lookup_emperor_dates(conn, ruler_id)
        if r_start is not None:
            date_from = r_start
            date_to = r_end if r_end is not None else r_start
            mid_year = (date_from + date_to) // 2

    mint_raw = _ci_get(row, "mint", "mint_name", "mint_raw")
    mint_id = None
    mint_certainty = "unattributed"
    if mint_raw and mint_raw.lower() not in {"uncertain", "unknown", "?", "unattributed", "n/a", "unknown mint()"}:
        mm = resolve_mint(conn, mint_raw, year=mid_year)
        if mm is not None:
            mint_id = mm.mint_id
            mint_certainty = "confirmed" if mm.confidence >= 0.95 else "probable"

    metal = normalize_metal(_ci_get(row, "metal", "material"))
    denomination = _ci_get(
        row,
        "denomination",
        "nominal",
        "source denomination",
        "source_denomination",
        "alternative denomin.",
        "alternative_denomination",
        "type",
    )
    if metal is None and denomination:
        dl = denomination.lower()
        if any(k in dl for k in ("follis", "folles", "numm", "tetarteron", "pentanumm", "decanumm", "copper", "bronze")):
            metal = "AE"
        elif any(k in dl for k in ("solidus", "hyperpyron", "histamenon", "tremissis", "semissis")):
            metal = "AV"
        elif any(k in dl for k in ("miliaresion", "hexagram", "stavraton", "basilikon", "asper")):
            metal = "AR"
        elif "trachy" in dl or "aspron" in dl or "stamenon" in dl:
            metal = "BI"

    ref_raw = _ci_get(row, "catalog_ref", "reference", "ref", "sear", "doc", "mib")
    catalog_refs = extract_catalog_refs([ref_raw]) if ref_raw else []

    # Optional Sear SB catalog enrichment when mint/ruler/metal/dates are missing
    if sear_index is not None and catalog_refs:
        for ref in catalog_refs:
            if ref.catalog == "SB":
                sb = sear_index.lookup(ref.reference_no)
                if sb is not None:
                    if mint_id is None and sb.mint_id:
                        mint_id = sb.mint_id
                        mint_certainty = "inferred_from_ref"
                    if ruler_id is None and sb.ruler_id:
                        ruler_id = sb.ruler_id
                    if metal is None and sb.metal:
                        metal = sb.metal
                    if denomination is None and sb.denomination:
                        denomination = sb.denomination
                    if date_from is None and sb.date_from is not None:
                        date_from = sb.date_from
                        date_to = sb.date_to or sb.date_from
                break

    # Anonymous Folles (Classes A–N, c. 970–1092 CE) are standardly attributed to Constantinople (DOC III.2)
    if mint_id is None and ruler_id == "anonymous_folles":
        mint_id = "constantinople"
        mint_certainty = "probable"

    quantity_raw = _ci_get(row, "quantity", "count", "number_of_coins", "num_coins", "qty")
    quantity = parse_year_int(quantity_raw) if quantity_raw else 1
    if quantity is None or quantity < 1:
        quantity = 1

    officina_raw = _ci_get(row, "officina")
    notes = _ci_get(row, "notes", "comments", "description")
    officina = extract_officina(mintmark_raw=officina_raw, prose=notes) if (officina_raw or notes) else None

    explicit_id = _ci_get(row, "record_id", "id", "inv_no", "inventory_no", "catalog_no")
    if explicit_id:
        record_id = f"{file_stem}:{explicit_id}"
    else:
        sig = f"{file_stem}|{site_name}|{ruler_raw}|{mint_raw}|{denomination}|{date_from}|{date_to}|{bibliography}|{row_index}"
        record_id = f"{file_stem}:{row_index}:{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:8]}"

    authority_group = _infer_authority_group(
        ruler_id, mint_id, _ci_get(row, "authority_group", "polity")
    )

    extra: dict[str, Any] = {
        "group_coin_count": quantity,
        "excavation_site": site_name,
        "region": region,
        "context_type": context_type,
        "bibliography": bibliography,
        "notes": notes,
    }
    if officina:
        extra["officina"] = officina
    extra = {k: v for k, v in extra.items() if v is not None and v != ""}

    return NormalizedCoin(
        source_id=source_id,
        source_record_id=record_id,
        source_url=_ci_get(row, "url", "source_url"),
        institution_or_dealer=bibliography or f"{site_name} Excavations",
        accession_or_lot_no=explicit_id or record_id,
        mint_id=mint_id,
        mint_raw=mint_raw,
        mint_certainty=mint_certainty,
        officina=officina,
        ruler_id=ruler_id,
        ruler_raw=ruler_raw,
        authority_group=authority_group,
        denomination=denomination,
        metal=metal,
        date_from=date_from,
        date_to=date_to,
        date_certainty="exact_year"
        if date_from is not None and date_from == date_to
        else "reign"
        if date_from is not None
        else "unknown",
        weight_g=parse_float_measure(_ci_get(row, "weight_g", "weight")),
        diameter_mm=parse_float_measure(_ci_get(row, "diameter_mm", "diameter")),
        findspot_name=site_name,
        findspot_lat=lat,
        findspot_lon=lon,
        hoard_id=hoard_id,
        extra=extra,
        catalog_refs=catalog_refs,
    )


def import_excavation_csv(
    paths: ProjectPaths,
    *,
    csv_path: Path,
    source_id: str = SOURCE_ID,
    source_name: str | None = None,
    min_year: int = 750,
    max_year: int = 1465,
) -> SyncStats:
    """Import a single excavation summary/specimen CSV file incrementally.

    By default `min_year=750` filters out pre-750 CE rows to prevent double-counting
    Early Byzantine finds already ingested from Princeton FLAME. Pass `min_year=491`
    to ingest an entire Byzantine excavation catalog.
    """
    sear_index = SearCatalogIndex(paths.curated_dir) if paths.curated_dir.exists() else None
    file_stem = csv_path.stem

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        _ensure_excavation_source(coins_conn, source_id=source_id, source_name=source_name)
        run_id = start_ingestion_run(coins_conn, source_id)
        stats = SyncStats(run_id=run_id, source_id=source_id)
        err_msgs: list[str] = []

        try:
            with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for idx, row in enumerate(reader, start=1):
                    # Skip blank or comment rows
                    if not any((v or "").strip() for v in row.values()):
                        continue
                    first_val = next(iter(row.values()), "") or ""
                    if first_val.strip().startswith("#"):
                        continue

                    stats.records_fetched += 1
                    try:
                        coin = parse_excavation_row(
                            coins_conn,
                            row,
                            row_index=idx,
                            source_id=source_id,
                            file_stem=file_stem,
                            sear_index=sear_index,
                        )
                        # Chronological & FLAME overlap filter
                        if coin.date_to is not None and coin.date_to < min_year:
                            stats.records_unchanged += 1
                            continue
                        if coin.date_from is not None and coin.date_from > max_year:
                            stats.records_unchanged += 1
                            continue

                        clean_row = {str(k): v for k, v in row.items() if k is not None}
                        raw_bytes = json.dumps(clean_row, ensure_ascii=False, sort_keys=True).encode("utf-8")
                        outcome = archive_and_upsert(
                            coins_conn,
                            raw_conn,
                            coin=coin,
                            raw_bytes=raw_bytes,
                            content_type="application/json",
                        )
                        if outcome == "inserted":
                            stats.records_inserted += 1
                        elif outcome == "updated":
                            stats.records_updated += 1
                        else:
                            stats.records_unchanged += 1
                    except Exception as exc:
                        stats.errors += 1
                        if len(err_msgs) < 20:
                            err_msgs.append(f"{csv_path.name}#row{idx}: {exc}")

            coins_conn.commit()
            raw_conn.commit()
            finish_ingestion_run(
                coins_conn,
                stats,
                status="completed",
                error_message="; ".join(err_msgs) if err_msgs else None,
            )
            coins_conn.commit()
        except Exception as exc:
            stats.errors += 1
            finish_ingestion_run(coins_conn, stats, status="failed", error_message=str(exc))
            coins_conn.commit()
            raise

    return stats


def import_excavation_path(
    paths: ProjectPaths,
    *,
    input_path: Path,
    source_id: str = SOURCE_ID,
    source_name: str | None = None,
    min_year: int = 750,
    max_year: int = 1465,
) -> list[tuple[Path, SyncStats]]:
    """Import either a single excavation CSV file or every `*.csv` file inside a directory."""
    if input_path.is_dir():
        files = sorted(p for p in input_path.glob("*.csv") if p.is_file())
    else:
        files = [input_path]

    results: list[tuple[Path, SyncStats]] = []
    for fpath in files:
        st = import_excavation_csv(
            paths,
            csv_path=fpath,
            source_id=source_id,
            source_name=source_name,
            min_year=min_year,
            max_year=max_year,
        )
        results.append((fpath, st))
    return results
