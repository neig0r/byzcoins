"""Nomisma.org Linked Open Data SPARQL connector for Byzantine specimens."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Callable

from byzcoins.config import ProjectPaths
from byzcoins.connectors import fetch_url, make_http_client
from byzcoins.db import open_db
from byzcoins.ingest import (
    NormalizedCoin,
    NormalizedImage,
    SyncStats,
    archive_and_upsert,
    finish_ingestion_run,
    get_source_watermark,
    start_ingestion_run,
)
from byzcoins.parsing import (
    normalize_metal,
    parse_die_axis_deg,
    parse_float_measure,
    parse_year_int,
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "nomisma_lod"
SPARQL_ENDPOINT = "https://nomisma.org/query"

_BY_AUTHORITY_QUERY = """
PREFIX nmo: <http://nomisma.org/ontology#>
PREFIX dcterms: <http://purl.org/dc/terms/>
PREFIX void: <http://rdfs.org/ns/void#>
PREFIX foaf: <http://xmlns.com/foaf/0.1/>

SELECT DISTINCT ?coin ?title ?mint ?mat ?denom ?start ?end ?weight ?diam ?axis ?ds ?obvImg ?revImg
WHERE {{
  ?coin nmo:hasAuthority <{authority_uri}> .
  OPTIONAL {{ ?coin dcterms:title ?title }}
  OPTIONAL {{ ?coin nmo:hasMint ?mint }}
  OPTIONAL {{ ?coin nmo:hasMaterial ?mat }}
  OPTIONAL {{ ?coin nmo:hasDenomination ?denom }}
  OPTIONAL {{ ?coin nmo:hasStartDate ?start }}
  OPTIONAL {{ ?coin nmo:hasEndDate ?end }}
  OPTIONAL {{ ?coin nmo:hasWeight ?weight }}
  OPTIONAL {{ ?coin nmo:hasDiameter ?diam }}
  OPTIONAL {{ ?coin nmo:hasAxis ?axis }}
  OPTIONAL {{ ?coin void:inDataset ?ds }}
  OPTIONAL {{ ?coin nmo:hasObverse/foaf:depiction ?obvImg }}
  OPTIONAL {{ ?coin nmo:hasReverse/foaf:depiction ?revImg }}
}}
LIMIT {page_limit}
"""


def _val(binding: dict[str, Any], key: str) -> str | None:
    cell = binding.get(key)
    if not isinstance(cell, dict):
        return None
    v = str(cell.get("value") or "").strip()
    return v or None


def parse_sparql_binding(
    conn: sqlite3.Connection,
    binding: dict[str, Any],
    *,
    authority_uri: str,
) -> NormalizedCoin:
    coin_uri = _val(binding, "coin")
    if not coin_uri:
        raise ValueError("SPARQL binding missing ?coin URI")

    date_from = parse_year_int(_val(binding, "start"))
    date_to = parse_year_int(_val(binding, "end"))
    if date_from is not None and date_to is None:
        date_to = date_from
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    mint_uri = _val(binding, "mint")
    mint_id = None
    mint_certainty = "unattributed"
    if mint_uri:
        mm = resolve_mint(conn, mint_uri, year=mid_year)
        if mm is not None:
            mint_id = mm.mint_id
            mint_certainty = "confirmed"

    rm = resolve_ruler(conn, "", nomisma_uri=authority_uri, year=mid_year)
    ruler_id = rm.ruler_id if rm else None
    ruler_raw = rm.ruler_name if rm else authority_uri.rsplit("/", 1)[-1]

    mat_uri = _val(binding, "mat")
    metal = normalize_metal(None, mat_uri) if mat_uri else None

    denom_uri = _val(binding, "denom")
    denomination = denom_uri.rsplit("/", 1)[-1].replace("_", " ").title() if denom_uri else None

    images: list[NormalizedImage] = []
    if obv := _val(binding, "obvImg"):
        images.append(NormalizedImage(side="obv", image_url=obv))
    if rev := _val(binding, "revImg"):
        images.append(NormalizedImage(side="rev", image_url=rev))

    ds = _val(binding, "ds")
    return NormalizedCoin(
        source_id=SOURCE_ID,
        source_record_id=coin_uri,
        source_url=coin_uri,
        institution_or_dealer=ds or "Nomisma.org LOD Cloud",
        accession_or_lot_no=coin_uri.rsplit("/", 1)[-1],
        mint_id=mint_id,
        mint_raw=mint_uri,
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
        weight_g=parse_float_measure(_val(binding, "weight")),
        diameter_mm=parse_float_measure(_val(binding, "diam")),
        die_axis_deg=parse_die_axis_deg(_val(binding, "axis")),
        extra={
            "title": _val(binding, "title"),
            "authority_uri": authority_uri,
            "void_dataset": ds,
        },
        images=images,
    )


def sync_nomisma_sparql(
    paths: ProjectPaths,
    *,
    limit: int = 100,
    delay_s: float = 0.3,
    resume: bool = True,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Query Nomisma.org SPARQL across curated Byzantine emperor URIs."""
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        # Ensure nomisma_lod exists in sources table
        coins_conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
            VALUES (
                'nomisma_lod',
                'Nomisma.org Linked Open Data Cloud (SPARQL)',
                'museum',
                'https://nomisma.org/query',
                'CC0 / ODbL (per contributing dataset)',
                'Aggregated museum & archaeological LOD specimens queried by Byzantine ruler URIs.'
            )
            """
        )
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)

        uri_rows = coins_conn.execute(
            "SELECT DISTINCT nomisma_uri FROM emperors WHERE nomisma_uri IS NOT NULL ORDER BY nomisma_uri"
        ).fetchall()
        uris = [str(r["nomisma_uri"]) for r in uri_rows]

        start_idx = 0
        if resume:
            wm = get_source_watermark(coins_conn, SOURCE_ID)
            if wm and wm.isdigit():
                start_idx = min(int(wm), len(uris))
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None

        try:
            with make_http_client(timeout_s=20.0) as client:
                for idx in range(start_idx, len(uris)):
                    if stats.records_fetched >= limit:
                        break
                    auth_uri = uris[idx]
                    remaining = max(1, limit - stats.records_fetched)
                    sparql = _BY_AUTHORITY_QUERY.format(
                        authority_uri=auth_uri, page_limit=remaining
                    )
                    try:
                        resp = fetch_url(
                            client,
                            SPARQL_ENDPOINT,
                            params={"query": sparql, "output": "json"},
                        )
                        payload = resp.json()
                    except Exception:
                        stats.errors += 1
                        continue

                    bindings = payload.get("results", {}).get("bindings", [])
                    for b in bindings:
                        if stats.records_fetched >= limit:
                            break
                        raw_bytes = json.dumps(
                            {"authority_uri": auth_uri, "binding": b},
                            sort_keys=True,
                            ensure_ascii=False,
                        ).encode("utf-8")
                        coin = parse_sparql_binding(
                            coins_conn, b, authority_uri=auth_uri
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
                        if on_progress:
                            on_progress(
                                stats.records_fetched,
                                limit,
                                f"{outcome} {coin.accession_or_lot_no}",
                            )

                    stats.cursor_end = str(idx + 1)
                    coins_conn.commit()
                    raw_conn.commit()
                    if delay_s > 0:
                        time.sleep(delay_s)
        except Exception as exc:
            status = "partial" if stats.records_fetched > 0 else "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats
