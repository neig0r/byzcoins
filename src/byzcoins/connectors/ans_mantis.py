"""ANS MANTIS (American Numismatic Society) live connector & NUDS XML parser.

Uses the official OpenSearch Atom feed (`department_facet:"Byzantine" AND objectType_facet:"Coin"`)
for paginated discovery and fetches full NUDS XML records (`collection/<id>.xml`) with ODbL metadata.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Callable
from urllib.parse import quote

from lxml import etree

from byzcoins.config import ProjectPaths
from byzcoins.connectors import fetch_url, make_http_client
from byzcoins.db import load_raw_payload, open_db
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
    parse_float_measure,
    parse_year_int,
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "ans_mantis"
DEFAULT_QUERY = 'department_facet:"Byzantine" AND objectType_facet:"Coin"'
FEED_BASE = "https://numismatics.org/search/feed/"

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "os": "http://a9.com/-/spec/opensearch/1.1/",
    "nuds": "http://nomisma.org/nuds",
    "mets": "http://www.loc.gov/METS/",
    "tei": "http://www.tei-c.org/ns/1.0",
    "xlink": "http://www.w3.org/1999/xlink",
}
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
XLINK_ROLE = "{http://www.w3.org/1999/xlink}role"


def parse_atom_feed(feed_bytes: bytes) -> tuple[int, list[dict[str, str]]]:
    """Parse an ANS MANTIS Atom page into (total_results, list of entry dicts)."""
    root = etree.fromstring(feed_bytes)
    total_el = root.find("os:totalResults", namespaces=NS)
    total = int(total_el.text.strip()) if total_el is not None and total_el.text else 0

    entries: list[dict[str, str]] = []
    for entry in root.findall("atom:entry", namespaces=NS):
        rid = (entry.findtext("atom:id", namespaces=NS) or "").strip()
        if not rid:
            continue
        html_url = ""
        xml_url = ""
        for link in entry.findall("atom:link", namespaces=NS):
            rel = link.get("rel", "")
            ltype = link.get("type", "")
            href = (link.get("href") or "").replace("http://", "https://")
            if not rel and href:
                html_url = href
            elif rel == "alternate" and ltype == "application/xml" and href:
                xml_url = href
        if not xml_url:
            xml_url = f"https://numismatics.org/collection/{rid}.xml"
        if not html_url:
            html_url = f"https://numismatics.org/collection/{rid}"
        entries.append(
            {
                "record_id": rid,
                "title": (entry.findtext("atom:title", namespaces=NS) or "").strip(),
                "updated": (entry.findtext("atom:updated", namespaces=NS) or "").strip(),
                "html_url": html_url,
                "xml_url": xml_url,
            }
        )
    return total, entries


def parse_nuds_xml(
    conn: sqlite3.Connection,
    xml_bytes: bytes,
    *,
    source_url: str | None = None,
) -> NormalizedCoin:
    """Parse an ANS MANTIS NUDS XML document into a fully reconciled NormalizedCoin."""
    root = etree.fromstring(xml_bytes)

    record_id = (
        root.findtext(".//nuds:control/nuds:recordId", namespaces=NS)
        or root.findtext(".//nuds:adminDesc/nuds:identifier", namespaces=NS)
        or ""
    ).strip()
    if not record_id:
        raise ValueError("NUDS XML missing recordId")

    title = (root.findtext(".//nuds:descMeta/nuds:title", namespaces=NS) or "").strip()
    type_desc = root.find(".//nuds:descMeta/nuds:typeDesc", namespaces=NS)
    phys_desc = root.find(".//nuds:descMeta/nuds:physDesc", namespaces=NS)
    ref_desc = root.find(".//nuds:descMeta/nuds:refDesc", namespaces=NS)
    admin_desc = root.find(".//nuds:descMeta/nuds:adminDesc", namespaces=NS)

    # Dates
    date_from: int | None = None
    date_to: int | None = None
    date_certainty = "unknown"
    if type_desc is not None:
        from_el = type_desc.find(".//nuds:dateRange/nuds:fromDate", namespaces=NS)
        to_el = type_desc.find(".//nuds:dateRange/nuds:toDate", namespaces=NS)
        single_el = type_desc.find("nuds:date", namespaces=NS)
        if from_el is not None:
            date_from = parse_year_int(from_el.get("standardDate") or from_el.text)
        if to_el is not None:
            date_to = parse_year_int(to_el.get("standardDate") or to_el.text)
        if date_from is None and single_el is not None:
            single_y = parse_year_int(single_el.get("standardDate") or single_el.text)
            date_from = single_y
            date_to = single_y
        if date_from is not None and date_to is None:
            date_to = date_from
        if date_from is not None and date_to is not None:
            date_certainty = "exact_year" if date_from == date_to else "reign"

    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    # Metal & denomination
    metal: str | None = None
    denomination: str | None = None
    mintmark_raw: str | None = None
    if type_desc is not None:
        mat_el = type_desc.find("nuds:material", namespaces=NS)
        if mat_el is not None:
            metal = normalize_metal(mat_el.text, mat_el.get(XLINK_HREF))
        den_el = type_desc.find("nuds:denomination", namespaces=NS)
        if den_el is not None and den_el.text:
            denomination = den_el.text.strip()
        symbols = [
            (s.text or "").strip().lstrip(":")
            for s in type_desc.findall(".//nuds:symbol", namespaces=NS)
            if (s.text or "").strip()
        ]
        if symbols:
            mintmark_raw = "; ".join(symbols)

    # Mint reconciliation (prefer productionPlace/mint Nomisma URI, fallback to text & symbol)
    mint_id: str | None = None
    mint_raw: str | None = None
    mint_uri: str | None = None
    mint_certainty = "unattributed"
    if type_desc is not None:
        for geog in type_desc.findall(".//nuds:geographic/nuds:geogname", namespaces=NS):
            role = (geog.get(XLINK_ROLE) or "").lower()
            if role in ("mint", "productionplace", ""):
                mint_raw = (geog.text or "").strip() or None
                mint_uri = geog.get(XLINK_HREF)
                break

    for candidate in (mint_uri, mint_raw, mintmark_raw):
        if not candidate:
            continue
        match = resolve_mint(conn, candidate, year=mid_year)
        if match is not None:
            mint_id = match.mint_id
            mint_certainty = "confirmed" if match.confidence >= 0.95 else "probable"
            break

    # Authority / ruler reconciliation
    ruler_id: str | None = None
    ruler_raw: str | None = None
    co_rulers: list[str] = []
    if type_desc is not None:
        pers_list = type_desc.findall(".//nuds:authority/nuds:persname", namespaces=NS)
        for idx, pers in enumerate(pers_list):
            p_text = (pers.text or "").strip()
            p_uri = pers.get(XLINK_HREF)
            if idx == 0:
                ruler_raw = p_text or None
                rm = resolve_ruler(conn, p_text, nomisma_uri=p_uri, year=mid_year)
                if rm is not None:
                    ruler_id = rm.ruler_id
            elif p_text:
                co_rulers.append(p_text)

    # Obverse & reverse iconography
    obv_legend = _join_texts(type_desc, ".//nuds:obverse//nuds:legend")
    obv_desc = _join_texts(type_desc, ".//nuds:obverse//nuds:type/nuds:description")
    rev_legend = _join_texts(type_desc, ".//nuds:reverse//nuds:legend")
    rev_desc = _join_texts(type_desc, ".//nuds:reverse//nuds:type/nuds:description")

    # Metrology & physical attributes
    weight_g: float | None = None
    diameter_mm: float | None = None
    die_axis_deg: int | None = None
    authenticity: str | None = None
    if phys_desc is not None:
        weight_g = parse_float_measure(
            phys_desc.findtext(".//nuds:measurementsSet/nuds:weight", namespaces=NS)
        )
        diameter_mm = parse_float_measure(
            phys_desc.findtext(".//nuds:measurementsSet/nuds:diameter", namespaces=NS)
        )
        die_axis_deg = parse_die_axis_deg(
            phys_desc.findtext("nuds:axis", namespaces=NS)
        )
        authenticity = (phys_desc.findtext("nuds:authenticity", namespaces=NS) or "").strip() or None

    # Findspot (if recorded in NUDS)
    findspot_name: str | None = None
    findspot_el = root.find(".//nuds:findspotDesc//nuds:geogname", namespaces=NS)
    if findspot_el is not None and findspot_el.text:
        findspot_name = findspot_el.text.strip()

    # References & citations
    raw_ref_texts: list[str] = []
    if ref_desc is not None:
        for el in ref_desc.findall(".//nuds:reference", namespaces=NS):
            txt = " ".join("".join(el.itertext()).split())
            if txt:
                raw_ref_texts.append(txt)
        for el in ref_desc.findall(".//nuds:citation", namespaces=NS):
            txt = " ".join("".join(el.itertext()).split())
            if txt:
                raw_ref_texts.append(txt)
    catalog_refs = extract_catalog_refs(raw_ref_texts)

    # Images from METS digRep (prefer 350px reference URLs, keep archive URL in extra if needed)
    images: list[NormalizedImage] = []
    for side_use, side_code in (("obverse", "obv"), ("reverse", "rev")):
        fgrp = root.find(f".//mets:fileGrp[@USE='{side_use}']", namespaces=NS)
        if fgrp is None:
            continue
        url = None
        for preferred_use in ("reference", "archive", "thumbnail"):
            floc = fgrp.find(
                f"mets:file[@USE='{preferred_use}']/mets:FLocat", namespaces=NS
            )
            if floc is not None and floc.get(XLINK_HREF):
                url = floc.get(XLINK_HREF)
                break
        if url:
            images.append(NormalizedImage(side=side_code, image_url=url))

    # Extra metadata (never lose nuanced museum notes)
    descriptions = [
        (d.text or "").strip()
        for d in root.findall(".//nuds:descMeta/nuds:descriptionSet/nuds:description", namespaces=NS)
        if (d.text or "").strip()
    ]
    subjects = [
        (s.text or "").strip()
        for s in root.findall(".//nuds:descMeta/nuds:subjectSet/nuds:subject", namespaces=NS)
        if (s.text or "").strip()
    ]
    collection = (
        admin_desc.findtext("nuds:collection", namespaces=NS)
        if admin_desc is not None
        else "American Numismatic Society"
    )
    extra = {
        "title": title,
        "authenticity": authenticity,
        "descriptions": descriptions,
        "subjects": subjects,
        "raw_refs": raw_ref_texts,
        "mint_nomisma_uri": mint_uri,
    }
    extra = {k: v for k, v in extra.items() if v}

    authority_group = "imperial"
    if authenticity and "imitation" in authenticity.lower():
        authority_group = "latin_imitative" if (date_from and 1204 <= date_from <= 1261) else "imperial"

    return NormalizedCoin(
        source_id=SOURCE_ID,
        source_record_id=record_id,
        source_url=source_url or f"https://numismatics.org/collection/{record_id}",
        institution_or_dealer=(collection or "American Numismatic Society").strip(),
        accession_or_lot_no=record_id,
        mint_id=mint_id,
        mint_raw=mint_raw,
        mint_certainty=mint_certainty,
        ruler_id=ruler_id,
        ruler_raw=ruler_raw,
        co_rulers=co_rulers,
        authority_group=authority_group,
        denomination=denomination,
        metal=metal,
        date_from=date_from,
        date_to=date_to,
        date_certainty=date_certainty,
        weight_g=weight_g,
        diameter_mm=diameter_mm,
        die_axis_deg=die_axis_deg,
        obverse_legend=obv_legend,
        obverse_desc=obv_desc,
        reverse_legend=rev_legend,
        reverse_desc=rev_desc,
        mintmark_raw=mintmark_raw,
        findspot_name=findspot_name,
        extra=extra,
        catalog_refs=catalog_refs,
        images=images,
    )


def _join_texts(parent: etree._Element | None, xpath: str) -> str | None:
    if parent is None:
        return None
    parts = [
        " ".join("".join(el.itertext()).split())
        for el in parent.findall(xpath, namespaces=NS)
    ]
    parts = [p for p in parts if p]
    return " | ".join(parts) if parts else None


from concurrent.futures import ThreadPoolExecutor

GET_NUDS_URL = "https://numismatics.org/search/apis/getNuds"
BATCH_SIZE = 25


def parse_nuds_group(group_bytes: bytes) -> dict[str, bytes]:
    """Split an aggregated ANS getNuds <nudsGroup> XML response into {record_id: standalone_xml_bytes}."""
    parser = etree.XMLParser(recover=True)
    root = etree.fromstring(group_bytes, parser=parser)
    result: dict[str, bytes] = {}
    for nuds_el in root.findall(".//{http://nomisma.org/nuds}nuds"):
        rid = (
            nuds_el.findtext(".//nuds:control/nuds:recordId", namespaces=NS)
            or nuds_el.findtext(".//nuds:adminDesc/nuds:identifier", namespaces=NS)
            or ""
        ).strip()
        if rid:
            result[rid] = etree.tostring(nuds_el, xml_declaration=True, encoding="UTF-8")
    return result


def _fetch_one_nuds(
    client, entry: dict[str, str], delay_s: float
) -> tuple[dict[str, str], bytes, int, str | None, str | None]:
    xml_resp = fetch_url(client, entry["xml_url"])
    if delay_s > 0:
        time.sleep(delay_s)
    return (
        entry,
        xml_resp.content,
        xml_resp.status_code,
        xml_resp.headers.get("etag"),
        xml_resp.headers.get("last-modified"),
    )


def sync_ans_mantis(
    paths: ProjectPaths,
    *,
    limit: int = 50,
    delay_s: float = 0.2,
    workers: int = 1,
    resume: bool = True,
    start_offset_override: int | None = None,
    refresh_existing: bool = False,
    use_bulk_api: bool = True,
    query: str = DEFAULT_QUERY,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Incrementally fetch Byzantine coin NUDS XML records from ANS MANTIS.

    Uses the official ANS bulk `apis/getNuds?identifiers=...` REST endpoint (50 records/request)
    by default for polite, high-throughput harvesting, falling back to individual NUDS fetches
    if a batch request fails.
    """
    workers = max(1, min(workers, 6))
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        start_offset = 0
        if start_offset_override is not None:
            start_offset = max(0, start_offset_override)
        elif resume:
            wm = get_source_watermark(coins_conn, SOURCE_ID)
            if wm and wm.isdigit():
                start_offset = int(wm)
        coins_conn.commit()

        cursor = start_offset
        status = "completed"
        error_msg: str | None = None

        def _ingest_single(
            current_pos: int,
            entry: dict[str, str],
            content: bytes,
            code: int,
            etag: str | None,
            last_mod: str | None,
        ) -> None:
            rid = entry["record_id"]
            coin = parse_nuds_xml(coins_conn, content, source_url=entry["html_url"])
            outcome = archive_and_upsert(
                coins_conn,
                raw_conn,
                coin=coin,
                raw_bytes=content,
                content_type="application/xml",
                http_status=code,
                http_etag=etag,
                http_last_modified=last_mod,
            )
            stats.records_fetched += 1
            if outcome == "inserted":
                stats.records_inserted += 1
            elif outcome == "updated":
                stats.records_updated += 1
            else:
                stats.records_unchanged += 1
            stats.cursor_end = str(current_pos)
            if on_progress:
                on_progress(stats.records_fetched, limit, f"{outcome} {rid}")

        try:
            with make_http_client(timeout_s=45.0) as feed_client:
                while stats.records_fetched < limit:
                    feed_url = f"{FEED_BASE}?q={quote(query)}&start={cursor}"
                    feed_resp = fetch_url(feed_client, feed_url)
                    total, entries = parse_atom_feed(feed_resp.content)
                    if not entries:
                        break

                    remaining = limit - stats.records_fetched
                    page_slice = entries[:remaining]
                    to_fetch: list[tuple[int, dict[str, str]]] = []

                    for idx_in_page, entry in enumerate(page_slice):
                        rid = entry["record_id"]
                        current_pos = cursor + idx_in_page + 1
                        if not refresh_existing and record_exists_with_source(
                            coins_conn, SOURCE_ID, rid
                        ):
                            stats.records_fetched += 1
                            stats.records_unchanged += 1
                            stats.cursor_end = str(current_pos)
                            if on_progress:
                                on_progress(stats.records_fetched, limit, f"skip {rid}")
                        else:
                            to_fetch.append((current_pos, entry))

                    if to_fetch:
                        if use_bulk_api:
                            for i in range(0, len(to_fetch), BATCH_SIZE):
                                chunk = to_fetch[i : i + BATCH_SIZE]
                                ids_param = "|".join(ent["record_id"] for _, ent in chunk)
                                group_map: dict[str, bytes] = {}
                                resp_code = 200
                                try:
                                    b_resp = fetch_url(
                                        feed_client,
                                        GET_NUDS_URL,
                                        params={"identifiers": ids_param},
                                    )
                                    resp_code = b_resp.status_code
                                    group_map = parse_nuds_group(b_resp.content)
                                except Exception:
                                    group_map = {}

                                for current_pos, entry in chunk:
                                    rid = entry["record_id"]
                                    raw_xml = group_map.get(rid)
                                    try:
                                        if raw_xml is not None:
                                            _ingest_single(
                                                current_pos, entry, raw_xml, resp_code, None, None
                                            )
                                        else:
                                            # Fallback to individual record endpoint if absent from batch
                                            xml_resp = fetch_url(feed_client, entry["xml_url"])
                                            _ingest_single(
                                                current_pos,
                                                entry,
                                                xml_resp.content,
                                                xml_resp.status_code,
                                                xml_resp.headers.get("etag"),
                                                xml_resp.headers.get("last-modified"),
                                            )
                                    except Exception:
                                        stats.errors += 1

                                coins_conn.commit()
                                raw_conn.commit()
                                if delay_s > 0:
                                    time.sleep(delay_s)
                        elif workers == 1:
                            for current_pos, entry in to_fetch:
                                try:
                                    xml_resp = fetch_url(feed_client, entry["xml_url"])
                                    _ingest_single(
                                        current_pos,
                                        entry,
                                        xml_resp.content,
                                        xml_resp.status_code,
                                        xml_resp.headers.get("etag"),
                                        xml_resp.headers.get("last-modified"),
                                    )
                                except Exception:
                                    stats.errors += 1
                                if delay_s > 0:
                                    time.sleep(delay_s)
                        else:
                            with ThreadPoolExecutor(max_workers=workers) as pool:
                                futures = [
                                    (pos, pool.submit(_fetch_one_nuds, feed_client, ent, delay_s))
                                    for pos, ent in to_fetch
                                ]
                                for current_pos, fut in futures:
                                    try:
                                        entry, content, code, etag, last_mod = fut.result()
                                        _ingest_single(
                                            current_pos, entry, content, code, etag, last_mod
                                        )
                                    except Exception:
                                        stats.errors += 1

                    coins_conn.commit()
                    raw_conn.commit()

                    if stats.records_fetched >= limit:
                        break
                    cursor += len(entries)
                    if cursor >= total:
                        stats.cursor_end = str(total)
                        break
        except Exception as exc:
            status = "partial" if stats.records_fetched > 0 else "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats


def reparse_ans_mantis(paths: ProjectPaths) -> dict[str, int]:
    """Re-parse all archived ANS MANTIS NUDS XML records offline from raw_archive.sqlite."""
    counts = {"reparsed": 0, "errors": 0}
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        rows = raw_conn.execute(
            """
            SELECT c.source_record_id, c.source_url, c.payload_sha256
            FROM raw_captures c
            JOIN (
                SELECT source_record_id, MAX(fetched_at) AS max_dt
                FROM raw_captures
                WHERE source_id = ?
                GROUP BY source_record_id
            ) latest ON latest.source_record_id = c.source_record_id AND latest.max_dt = c.fetched_at
            WHERE c.source_id = ?
            """,
            (SOURCE_ID, SOURCE_ID),
        ).fetchall()

        for row in rows:
            raw_bytes = load_raw_payload(raw_conn, row["payload_sha256"])
            if not raw_bytes:
                continue
            try:
                coin = parse_nuds_xml(coins_conn, raw_bytes, source_url=row["source_url"])
                archive_and_upsert(
                    coins_conn,
                    raw_conn,
                    coin=coin,
                    raw_bytes=raw_bytes,
                    content_type="application/xml",
                    force_reparse=True,
                )
                counts["reparsed"] += 1
            except Exception:
                counts["errors"] += 1
    return counts
