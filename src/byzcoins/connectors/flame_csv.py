"""FLAME (Princeton Late Antique & Early Medieval Economy) & structured CSV dataset importer.

Supports FLAME's standard 3-table release (`CoinGroups.csv`, optional `Hoards.csv`, optional `Mints.csv`)
as well as general archaeological / museum CSV exports (e.g., NOMISMATA or Dumbarton Oaks tables).
"""

from __future__ import annotations

import csv
import json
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
from byzcoins.parsing import (
    extract_catalog_refs,
    normalize_metal,
    parse_float_measure,
    parse_year_int,
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "flame"


def _ci_get(row: dict[str, str], *keys: str) -> str | None:
    lowered = {k.strip().lower(): (v.strip() if v is not None else "") for k, v in row.items()}
    for k in keys:
        val = lowered.get(k.lower())
        if val:
            return val
    return None


def _load_lookup_csv(path: Path | None, id_keys: tuple[str, ...]) -> dict[str, dict[str, str]]:
    if path is None or not path.exists():
        return {}
    lookup: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            rid = _ci_get(row, *id_keys)
            if rid:
                lookup[rid] = row
    return lookup


def parse_flame_row(
    conn: sqlite3.Connection,
    row: dict[str, str],
    *,
    row_index: int,
    hoards: dict[str, dict[str, str]] | None = None,
    mints_lookup: dict[str, dict[str, str]] | None = None,
    source_id: str = SOURCE_ID,
) -> NormalizedCoin:
    """Parse a single FLAME CoinGroup CSV row into a reconciled NormalizedCoin."""
    hoards = hoards or {}
    mints_lookup = mints_lookup or {}

    group_id = (
        _ci_get(row, "CoinGroupID", "GroupID", "ID", "RecordID") or f"row_{row_index}"
    )
    hoard_id = _ci_get(row, "CoinFindingID", "HoardID", "FindID")
    hoard = hoards.get(hoard_id, {}) if hoard_id else {}

    mint_raw = _ci_get(row, "Mint", "MintName", "Mint_Name")
    mint_fk = _ci_get(row, "MintID", "Mint_ID")
    if not mint_raw and mint_fk and mint_fk in mints_lookup:
        mint_raw = _ci_get(mints_lookup[mint_fk], "MintName", "Name", "Mint")

    date_from = parse_year_int(
        _ci_get(row, "MintYearFrom", "StartDate", "YearStart", "DateFrom", "FromDate")
    )
    date_to = parse_year_int(
        _ci_get(row, "MintYearTo", "EndDate", "YearEnd", "DateTo", "ToDate")
    )
    if date_from is not None and date_to is None:
        date_to = date_from
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    mint_id = None
    mint_certainty = "unattributed"
    if mint_raw:
        mm = resolve_mint(conn, mint_raw, year=mid_year)
        if mm is not None:
            mint_id = mm.mint_id
            mint_certainty = "confirmed" if mm.confidence >= 0.95 else "probable"

    ruler_raw = _ci_get(row, "Ruler", "Emperor", "Authority", "Issuer")
    ruler_id = None
    if ruler_raw:
        rm = resolve_ruler(conn, ruler_raw, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id

    metal = normalize_metal(_ci_get(row, "Metal", "Material"))
    denomination = _ci_get(row, "Denomination", "Nominal", "Type")
    quantity = parse_year_int(_ci_get(row, "NumberOfCoins", "Quantity", "Count", "NumCoins")) or 1

    findspot_name = _ci_get(row, "Findspot", "Site") or _ci_get(
        hoard, "Findspot", "SiteName", "Name", "Location", "ModernName"
    )
    findspot_lat = parse_float_measure(
        _ci_get(row, "Latitude", "Lat") or _ci_get(hoard, "Latitude", "Lat", "Y")
    )
    findspot_lon = parse_float_measure(
        _ci_get(row, "Longitude", "Lon", "Lng") or _ci_get(hoard, "Longitude", "Lon", "Lng", "X")
    )

    ref_raw = _ci_get(row, "Reference", "CatalogRef", "Citation", "DOC", "MIB", "Sear")
    catalog_refs = extract_catalog_refs([ref_raw]) if ref_raw else []

    extra: dict[str, Any] = {
        "group_coin_count": quantity,
        "polity": _ci_get(row, "Polity", "AuthorityGroup", "Empire"),
        "hoard_name": _ci_get(hoard, "Name", "HoardName", "Title"),
        "hoard_tpq": _ci_get(hoard, "TPQ", "DateClosed", "EndDate"),
    }
    extra = {k: v for k, v in extra.items() if v is not None and v != ""}

    return NormalizedCoin(
        source_id=source_id,
        source_record_id=str(group_id),
        institution_or_dealer="FLAME Project (Princeton University)" if source_id == "flame" else source_id,
        accession_or_lot_no=str(group_id),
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
        weight_g=parse_float_measure(_ci_get(row, "Weight", "Weight_g")),
        diameter_mm=parse_float_measure(_ci_get(row, "Diameter", "Diameter_mm")),
        findspot_name=findspot_name,
        findspot_lat=findspot_lat,
        findspot_lon=findspot_lon,
        hoard_id=hoard_id,
        extra=extra,
        catalog_refs=catalog_refs,
    )


def import_flame_csv(
    paths: ProjectPaths,
    *,
    coin_groups_csv: Path,
    hoards_csv: Path | None = None,
    mints_csv: Path | None = None,
    source_id: str = SOURCE_ID,
    byzantine_era_only: bool = True,
) -> SyncStats:
    """Import a local FLAME (or compatible archaeological) CSV file incrementally."""
    hoards = _load_lookup_csv(hoards_csv, ("CoinFindingID", "HoardID", "FindID", "ID"))
    mints_lookup = _load_lookup_csv(mints_csv, ("MintID", "Mint_ID", "ID"))

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        run_id = start_ingestion_run(coins_conn, source_id)
        stats = SyncStats(run_id=run_id, source_id=source_id)
        status = "completed"
        error_msg: str | None = None

        try:
            with coin_groups_csv.open("r", encoding="utf-8-sig", newline="") as fh:
                for idx, row in enumerate(csv.DictReader(fh), start=1):
                    try:
                        coin = parse_flame_row(
                            coins_conn,
                            row,
                            row_index=idx,
                            hoards=hoards,
                            mints_lookup=mints_lookup,
                            source_id=source_id,
                        )
                        if byzantine_era_only:
                            if coin.date_to is not None and coin.date_to < 491:
                                continue
                            if coin.date_from is not None and coin.date_from > 1465:
                                continue
                        raw_bytes = json.dumps(row, sort_keys=True, ensure_ascii=False).encode(
                            "utf-8"
                        )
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
            stats.cursor_end = coin_groups_csv.name
        except Exception as exc:
            status = "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats


def _sheet_to_dict(wb: Any, sheet_name: str, key_col: str) -> dict[Any, dict[str, Any]]:
    if sheet_name not in wb.sheetnames:
        return {}
    ws = wb[sheet_name]
    rows_iter = ws.iter_rows(values_only=True)
    headers = [str(h) for h in next(rows_iter)]
    out: dict[Any, dict[str, Any]] = {}
    for row in rows_iter:
        if row is None or not any(v is not None for v in row):
            continue
        rec = dict(zip(headers, row))
        k = rec.get(key_col)
        if k is not None:
            out[k] = rec
    return out


def import_flame_xlsx(
    paths: ProjectPaths,
    *,
    xlsx_path: Path,
    source_id: str = SOURCE_ID,
    byzantine_only: bool = True,
) -> SyncStats:
    """Import the official multi-sheet Princeton FLAME Excel workbook (.xlsx) incrementally."""
    import openpyxl

    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    findings = _sheet_to_dict(wb, "CoinFindings", "ID")
    mints_tbl = _sheet_to_dict(wb, "Mints", "ID")
    metals_tbl = _sheet_to_dict(wb, "Metals", "ID")
    denoms_tbl = _sheet_to_dict(wb, "Denominations", "ID")
    rulers_tbl = _sheet_to_dict(wb, "Rulers", "ID")
    dynasties_tbl = _sheet_to_dict(wb, "Dynasties", "ID")

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        run_id = start_ingestion_run(coins_conn, source_id)
        stats = SyncStats(run_id=run_id, source_id=source_id)
        status = "completed"
        error_msg: str | None = None

        try:
            ws = wb["coin_groups"]
            rows_iter = ws.iter_rows(values_only=True)
            headers = [str(h) for h in next(rows_iter)]

            for idx, raw_row in enumerate(rows_iter, start=1):
                if raw_row is None:
                    continue
                rec = dict(zip(headers, raw_row))

                dyn_obj = dynasties_tbl.get(rec.get("Dynasty_ID")) or {}
                dyn_name = str(dyn_obj.get("DynastyName") or "").strip()

                ruler_obj = rulers_tbl.get(rec.get("Ruler_ID")) or {}
                ruler_raw = str(ruler_obj.get("RulerName") or "").strip() or None
                ruler_dyn_obj = dynasties_tbl.get(ruler_obj.get("Dynasty_ID")) or {}
                effective_dyn = dyn_name or str(ruler_dyn_obj.get("DynastyName") or "").strip()

                date_from = parse_year_int(rec.get("cg_start_year"))
                date_to = parse_year_int(rec.get("cg_end_year"))
                if date_from is None:
                    date_from = parse_year_int(ruler_obj.get("RulerStartYear"))
                if date_to is None:
                    date_to = parse_year_int(ruler_obj.get("RulerEndYear")) or date_from

                if byzantine_only:
                    if effective_dyn.lower() != "eastern roman empire":
                        continue
                    if date_to is not None and date_to < 491:
                        continue
                    if date_from is not None and date_from > 1465:
                        continue

                cg_id = str(rec.get("cgID") or f"row_{idx}")
                mid_year = (
                    (date_from + date_to) // 2
                    if date_from is not None and date_to is not None
                    else date_from
                )

                mint_obj = mints_tbl.get(rec.get("Mint_ID")) or {}
                mint_candidates = [
                    str(mint_obj.get("location_modern_title") or "").strip(),
                    str(mint_obj.get("location_title") or "").strip(),
                    str(mint_obj.get("location_other_title") or "").strip(),
                ]
                mint_raw = next((c for c in mint_candidates if c), None)
                mint_id = None
                mint_certainty = "unattributed"
                for cand in mint_candidates:
                    if not cand:
                        continue
                    mm = resolve_mint(coins_conn, cand, year=mid_year)
                    if mm is not None:
                        mint_id = mm.mint_id
                        mint_certainty = "confirmed" if mm.confidence >= 0.95 else "probable"
                        break

                ruler_id = None
                if ruler_raw:
                    rm = resolve_ruler(coins_conn, ruler_raw, year=mid_year)
                    if rm is not None:
                        ruler_id = rm.ruler_id

                denom_obj = denoms_tbl.get(rec.get("Denomination_ID")) or {}
                denomination = str(denom_obj.get("DenominationName") or "").strip() or None
                metal_obj = metals_tbl.get(denom_obj.get("Metal_ID")) or {}
                metal = normalize_metal(str(metal_obj.get("MetalName") or "").strip() or None)

                cf_id = rec.get("CoinFinding_ID")
                finding = findings.get(cf_id) or {}
                findspot_name = (
                    str(
                        finding.get("cf_custom_place_name")
                        or finding.get("cf_name")
                        or ""
                    ).strip()
                    or None
                )
                # Note: in FLAME CoinFindings, cf_custom_x_coordinate is latitude and cf_custom_y_coordinate is longitude!
                findspot_lat = parse_float_measure(finding.get("cf_custom_x_coordinate"))
                findspot_lon = parse_float_measure(finding.get("cf_custom_y_coordinate"))

                quantity = parse_year_int(rec.get("cg_num_coins")) or 1
                is_hoard = bool(finding.get("cf_hoard"))
                is_single = bool(finding.get("cf_single_find"))

                extra: dict[str, Any] = {
                    "group_coin_count": quantity,
                    "dynasty": effective_dyn or None,
                    "is_hoard": is_hoard,
                    "is_single_find": is_single,
                    "excavation_name": finding.get("cf_excavation_name"),
                    "finding_start_year": finding.get("cf_start_year"),
                    "finding_end_year": finding.get("cf_end_year"),
                    "comment": rec.get("cg_comment"),
                    "vague_time": bool(rec.get("cg_vague_time")),
                }
                extra = {k: v for k, v in extra.items() if v is not None and v != ""}

                coin = NormalizedCoin(
                    source_id=source_id,
                    source_record_id=f"cg:{cg_id}",
                    institution_or_dealer="FLAME Project (Princeton University)",
                    accession_or_lot_no=f"FLAME-CG-{cg_id}",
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
                    else "circa"
                    if rec.get("cg_vague_time")
                    else "reign"
                    if date_from is not None
                    else "unknown",
                    findspot_name=findspot_name,
                    findspot_lat=findspot_lat,
                    findspot_lon=findspot_lon,
                    hoard_id=str(cf_id) if cf_id is not None else None,
                    extra=extra,
                )

                raw_payload = {
                    "coin_group": {k: v for k, v in rec.items() if v is not None},
                    "mint": mint_raw,
                    "ruler": ruler_raw,
                    "denomination": denomination,
                    "metal": metal,
                    "finding_id": cf_id,
                    "findspot": findspot_name,
                }
                raw_bytes = json.dumps(
                    raw_payload, sort_keys=True, ensure_ascii=False, default=str
                ).encode("utf-8")

                try:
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

                if stats.records_fetched % 2000 == 0 and stats.records_fetched > 0:
                    coins_conn.commit()
                    raw_conn.commit()

            stats.cursor_end = xlsx_path.name
        except Exception as exc:
            status = "failed"
            error_msg = str(exc)
        finally:
            wb.close()
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats

