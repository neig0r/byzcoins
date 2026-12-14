"""Bibliothèque nationale de France (BnF) SRU 1.2 connector for Byzantine coins.

Uses the official BnF Catalogue Général SRU API (`https://catalogue.bnf.fr/api/SRU`,
`recordSchema=dublincore`) and Gallica SRU API (`https://gallica.bnf.fr/SRU`) for the
Département des Monnaies, médailles et antiques, plus offline import of saved SRU XML files.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Callable

from lxml import etree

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
    record_exists_with_source,
    start_ingestion_run,
)
from byzcoins.parsing import (
    extract_catalog_refs,
    normalize_metal,
    parse_die_axis_deg,
    parse_year_int,
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "bnf"
CATALOGUE_SRU_URL = "https://catalogue.bnf.fr/api/SRU"
GALLICA_SRU_URL = "https://gallica.bnf.fr/SRU"
DEFAULT_QUERY = '(bib.doctype all "r") and (bib.anywhere all "byzantin")'

NS = {
    "srw": "http://www.loc.gov/zing/srw/",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
    "dc": "http://purl.org/dc/elements/1.1/",
}

_ARK_RE = re.compile(r"(ark:/12148/[a-z0-9]+)", re.IGNORECASE)
_WEIGHT_FR_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*g(?:r)?\b", re.IGNORECASE)
_DIAM_FR_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*mm\b", re.IGNORECASE)
_YEAR_RANGE_RE = re.compile(r"\b(\d{3,4})\s*[-–/]\s*(\d{3,4})\b")
_AXIS_FR_RE = re.compile(r"\b(\d{1,2})\s*h\b", re.IGNORECASE)

_FR_METAL_HINTS: tuple[tuple[str, str], ...] = (
    ("électrum", "EL"),
    ("electrum", "EL"),
    ("billon", "BI"),
    ("argent", "AR"),
    ("bronze", "AE"),
    ("cuivre", "AE"),
    ("plomb", "PB"),
    (" or", "AV"),
    ("or,", "AV"),
    ("or ;", "AV"),
)

_FR_DENOM_HINTS: tuple[tuple[str, str], ...] = (
    ("hyperpère", "Hyperpyron"),
    ("hyperpyron", "Hyperpyron"),
    ("histaménon", "Histamenon"),
    ("histamenon", "Histamenon"),
    ("solidus", "Solidus"),
    ("sou d'or", "Solidus"),
    ("semissis", "Semissis"),
    ("tremissis", "Tremissis"),
    ("trémissis", "Tremissis"),
    ("miliarésion", "Miliaresion"),
    ("miliaresion", "Miliaresion"),
    ("hexagramme", "Hexagram"),
    ("stavraton", "Stavraton"),
    ("trachy", "Trachy"),
    ("tétartèron", "Tetarteron"),
    ("tetarteron", "Tetarteron"),
    ("demi-follis", "Half Follis"),
    ("follis", "Follis"),
    ("décanummium", "Decanummium"),
    ("pentanummium", "Pentanummium"),
)


def parse_bnf_sru_page(xml_bytes: bytes) -> tuple[int, list[bytes]]:
    """Parse an SRU 1.2 searchRetrieveResponse into (total_records, list of <oai_dc:dc> bytes)."""
    parser = etree.XMLParser(recover=True)
    root = etree.fromstring(xml_bytes, parser=parser)
    tot_text = root.findtext(".//srw:numberOfRecords", namespaces=NS)
    total = int(tot_text.strip()) if tot_text and tot_text.strip().isdigit() else 0

    dc_blocks: list[bytes] = []
    for rec in root.findall(".//srw:record", namespaces=NS):
        dc_el = rec.find(".//oai_dc:dc", namespaces=NS)
        if dc_el is None:
            # Fallback if dc elements sit directly under recordData
            dc_el = rec.find(".//srw:recordData", namespaces=NS)
        if dc_el is not None:
            dc_blocks.append(etree.tostring(dc_el, xml_declaration=True, encoding="UTF-8"))
    return total, dc_blocks


def _parse_fr_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def parse_bnf_dc_record(conn: sqlite3.Connection, dc_bytes: bytes) -> NormalizedCoin:
    """Parse a single BnF SRU Dublin Core XML coin record into a NormalizedCoin."""
    parser = etree.XMLParser(recover=True)
    root = etree.fromstring(dc_bytes, parser=parser)

    def _all(tag: str) -> list[str]:
        return [
            " ".join("".join(el.itertext()).split()).strip()
            for el in root.findall(f".//dc:{tag}", namespaces=NS)
            if "".join(el.itertext()).strip()
        ]

    titles = _all("title")
    creators = _all("creator")
    subjects = _all("subject")
    descriptions = _all("description")
    dates = _all("date")
    formats = _all("format")
    identifiers = _all("identifier")
    coverages = _all("coverage")

    title = titles[0] if titles else ""
    prose = " | ".join(titles + creators + subjects + descriptions + formats + coverages)

    # Extract canonical ARK record ID and URL
    ark = None
    source_url = None
    for ident in identifiers:
        if m := _ARK_RE.search(ident):
            ark = m.group(1)
            source_url = ident if ident.startswith("http") else f"https://catalogue.bnf.fr/{ark}"
            break
    record_id = ark or (identifiers[0] if identifiers else "")
    if not record_id:
        raise ValueError("BnF Dublin Core record missing dc:identifier / ARK")

    # Dates
    date_from: int | None = None
    date_to: int | None = None
    for d_str in dates + titles + descriptions:
        if m := _YEAR_RANGE_RE.search(d_str):
            a, b = int(m.group(1)), int(m.group(2))
            if 300 <= a <= 1500 and 300 <= b <= 1500 and a <= b:
                date_from, date_to = a, b
                break
        y = parse_year_int(d_str)
        if y is not None and 300 <= y <= 1500:
            date_from, date_to = y, y
            break
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    # Metal (French + English)
    metal = None
    format_blob = " ".join(formats + titles + descriptions).lower()
    for needle, code in _FR_METAL_HINTS:
        if needle in format_blob:
            metal = code
            break
    if metal is None:
        m_norm = normalize_metal(format_blob)
        if m_norm and m_norm != "UNKNOWN":
            metal = m_norm

    # Denomination
    denomination = None
    low_td = " ".join(titles + descriptions).lower()
    for needle, canon in _FR_DENOM_HINTS:
        if needle in low_td:
            denomination = canon
            break

    # Metrology from dc:format / dc:description (e.g. "4,42 g ; 21 mm ; 6 h")
    weight_g: float | None = None
    diameter_mm: float | None = None
    die_axis_deg: int | None = None
    metro_blob = " ; ".join(formats + descriptions)
    if mw := _WEIGHT_FR_RE.search(metro_blob):
        w = _parse_fr_float(mw.group(1))
        if w is not None and 0.1 <= w <= 100.0:
            weight_g = round(w, 2)
    if md := _DIAM_FR_RE.search(metro_blob):
        dm = _parse_fr_float(md.group(1))
        if dm is not None and 5.0 <= dm <= 60.0:
            diameter_mm = round(dm, 2)
    if ma := _AXIS_FR_RE.search(metro_blob):
        die_axis_deg = parse_die_axis_deg(f"{ma.group(1)}h")

    # Mint & ruler reconciliation
    mint_id = None
    mint_raw = coverages[0] if coverages else None
    mint_certainty = "unattributed"
    for cand in coverages + subjects + titles + descriptions:
        mm = resolve_mint(conn, cand, year=mid_year)
        if mm is not None:
            mint_id = mm.mint_id
            mint_raw = mint_raw or cand[:120]
            mint_certainty = "confirmed" if cand in coverages and mm.confidence >= 0.95 else "probable"
            break

    ruler_id = None
    ruler_raw = creators[0] if creators else None
    for cand in creators + subjects + titles + descriptions:
        rm = resolve_ruler(conn, cand, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id
            ruler_raw = ruler_raw or rm.ruler_name
            break

    catalog_refs = extract_catalog_refs(descriptions + titles)
    images: list[NormalizedImage] = []
    if ark and "gallica.bnf.fr" in (source_url or ""):
        images.append(
            NormalizedImage(side="both", image_url=f"https://gallica.bnf.fr/{ark}.highres")
        )

    extra = {
        "title": title or None,
        "creators": creators or None,
        "subjects": subjects[:8] or None,
        "formats": formats or None,
        "descriptions": descriptions[:6] or None,
        "ark": ark,
    }
    extra = {k: v for k, v in extra.items() if v}

    return NormalizedCoin(
        source_id=SOURCE_ID,
        source_record_id=record_id,
        source_url=source_url,
        institution_or_dealer="Bibliothèque nationale de France (Département des Monnaies, médailles et antiques)",
        accession_or_lot_no=ark or record_id,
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
        die_axis_deg=die_axis_deg,
        catalog_refs=catalog_refs,
        images=images,
        extra=extra,
    )


def _is_byzantine_coin(coin: NormalizedCoin) -> bool:
    if coin.date_to is not None and coin.date_to < 491:
        return False
    if coin.date_from is not None and coin.date_from > 1465:
        return False
    if coin.metal == "PB":
        return False
    return True


def _ensure_bnf_source(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
        VALUES (
            'bnf',
            'Bibliothèque nationale de France (Cabinet des Médailles)',
            'museum',
            'https://catalogue.bnf.fr/api/SRU',
            'Open License / Licence Ouverte Etalab',
            'Byzantine coins from the BnF Département des Monnaies, médailles et antiques via SRU 1.2.'
        )
        """
    )


def sync_bnf(
    paths: ProjectPaths,
    *,
    limit: int = 200,
    page_size: int = 50,
    delay_s: float = 0.5,
    resume: bool = True,
    refresh_existing: bool = False,
    query: str = DEFAULT_QUERY,
    sru_url: str = CATALOGUE_SRU_URL,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Incrementally harvest Byzantine coins from BnF Catalogue Général / Gallica SRU API."""
    page_size = max(10, min(page_size, 100))
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        _ensure_bnf_source(coins_conn)
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)

        start_record = 1
        if resume:
            wm = get_source_watermark(coins_conn, SOURCE_ID)
            if wm and wm.isdigit():
                start_record = max(1, int(wm))
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None
        try:
            with make_http_client(timeout_s=25.0) as client:
                while stats.records_fetched < limit:
                    params = {
                        "version": "1.2",
                        "operation": "searchRetrieve",
                        "query": query,
                        "recordSchema": "dublincore",
                        "maximumRecords": str(page_size),
                        "startRecord": str(start_record),
                    }
                    resp = fetch_url(client, sru_url, params=params)
                    total, dc_blocks = parse_bnf_sru_page(resp.content)
                    if not dc_blocks:
                        break

                    for dc_bytes in dc_blocks:
                        if stats.records_fetched >= limit:
                            break
                        try:
                            coin = parse_bnf_dc_record(coins_conn, dc_bytes)
                            if not _is_byzantine_coin(coin):
                                continue
                            if not refresh_existing and record_exists_with_source(
                                coins_conn, SOURCE_ID, coin.source_record_id
                            ):
                                stats.records_fetched += 1
                                stats.records_unchanged += 1
                                continue
                            outcome = archive_and_upsert(
                                coins_conn,
                                raw_conn,
                                coin=coin,
                                raw_bytes=dc_bytes,
                                content_type="application/xml",
                                http_status=resp.status_code,
                            )
                            stats.records_fetched += 1
                            if outcome == "inserted":
                                stats.records_inserted += 1
                            elif outcome == "updated":
                                stats.records_updated += 1
                            else:
                                stats.records_unchanged += 1
                            if on_progress:
                                on_progress(stats.records_fetched, limit, f"{outcome} {coin.source_record_id}")
                        except Exception:
                            stats.errors += 1

                    start_record += len(dc_blocks)
                    stats.cursor_end = str(start_record)
                    coins_conn.commit()
                    raw_conn.commit()
                    if start_record > total:
                        break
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


def import_bnf_sru_xml(paths: ProjectPaths, *, xml_path: Path) -> SyncStats:
    """Import a locally saved BnF SRU XML response file offline."""
    raw = xml_path.read_bytes()
    _total, dc_blocks = parse_bnf_sru_page(raw)
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        _ensure_bnf_source(coins_conn)
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        status = "completed"
        error_msg: str | None = None
        try:
            for dc_bytes in dc_blocks:
                try:
                    coin = parse_bnf_dc_record(coins_conn, dc_bytes)
                    if not _is_byzantine_coin(coin):
                        continue
                    outcome = archive_and_upsert(
                        coins_conn,
                        raw_conn,
                        coin=coin,
                        raw_bytes=dc_bytes,
                        content_type="application/xml",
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
            stats.cursor_end = xml_path.name
            coins_conn.commit()
            raw_conn.commit()
        except Exception as exc:
            status = "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()
    return stats
