"""Münzkabinett Berlin / IKMK live connector & JSON-IKMK parser.

Uses the official `ikmk.smb.museum` session search (`quick_search?lang=en`) for cursor-paginated
discovery and downloads canonical JSON-IKMK records (`object?id=<id>&download=json_ext`).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any, Callable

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

SOURCE_ID = "ikmk"
BASE_URL = "https://ikmk.smb.museum"
DEFAULT_QUERY = "Byzanz"

_OBJECT_ID_RE = re.compile(r"object\?(?:lang=en&amp;|lang=en&)?id=(\d+)")
_NEXT_LINK_RE = re.compile(
    r"<a\s+href=['\"]\?lang=en(?:&amp;|&)id=(\d+)['\"][^>]*aria-label=['\"]Next['\"]",
    re.IGNORECASE,
)


_ACTIVE_PAGE_RE = re.compile(
    r"<li\s+class=['\"]active['\"]>\s*<a\s+href=['\"]\?lang=en(?:&amp;|&)id=\d+['\"]>(\d+)</a>",
    re.IGNORECASE,
)


def extract_ikmk_page_ids(
    html: str, visited_cursors: set[str] | None = None
) -> tuple[list[str], str | None]:
    """Extract unique object IDs and the sequential next-page cursor ID from an IKMK tray page.

    IKMK renders pagination in 5-page windows (e.g. 1..5) where `aria-label="Next"` jumps to the
    next 5-page block (page 6). To visit every single page without skipping 4 out of 5 pages,
    prefer the numbered page immediately following the active page, and fall back to `Next` only
    at the end of a 5-page block.
    """
    visited = visited_cursors or set()
    seen: set[str] = set()
    ids: list[str] = []
    for m in _OBJECT_ID_RE.finditer(html):
        oid = m.group(1)
        if oid not in seen:
            seen.add(oid)
            ids.append(oid)

    first_id = ids[0] if ids else None
    active_m = _ACTIVE_PAGE_RE.search(html)
    active_page = int(active_m.group(1)) if active_m else None

    pag_links = [
        (int(pnum), target_id)
        for target_id, pnum in re.findall(
            r"<a\s+href=['\"]\?lang=en(?:&amp;|&)id=(\d+)['\"]>(\d+)</a>", html
        )
    ]
    # Deduplicate and sort by page number ascending
    seen_pnums: dict[int, str] = {}
    for pnum, tid in pag_links:
        seen_pnums.setdefault(pnum, tid)

    if active_page is not None:
        for pnum in sorted(seen_pnums):
            tid = seen_pnums[pnum]
            if pnum > active_page and tid != first_id and tid not in visited:
                return ids, tid

    next_m = _NEXT_LINK_RE.search(html)
    if next_m and next_m.group(1) not in visited:
        return ids, next_m.group(1)

    for pnum in sorted(seen_pnums):
        tid = seen_pnums[pnum]
        if tid != first_id and tid not in visited:
            return ids, tid
    return ids, None


def parse_ikmk_json(
    conn: sqlite3.Connection,
    json_bytes: bytes,
    *,
    source_url: str | None = None,
) -> NormalizedCoin:
    """Parse an official IKMK JSON-IKMK (`download=json_ext`) object into a NormalizedCoin."""
    data: dict[str, Any] = json.loads(json_bytes.decode("utf-8"))

    record_id = str(data.get("ikmk_mds_id") or data.get("ikmk_id") or "").strip()
    if not record_id:
        raise ValueError("IKMK JSON missing ikmk_mds_id")

    title = str(data.get("title") or "").strip()
    date_from = parse_year_int(data.get("year_start"))
    date_to = parse_year_int(data.get("year_end"))
    if date_from is not None and date_to is None:
        date_to = date_from
    date_certainty = (
        "exact_year"
        if date_from is not None and date_from == date_to
        else "reign"
        if date_from is not None
        else "unknown"
    )
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    # Material & denomination
    mat_obj = data.get("material") or {}
    metal = normalize_metal(
        mat_obj.get("material_name_en") or mat_obj.get("material_name_de"),
        mat_obj.get("material_nomisma_id"),
    )
    nom_obj = data.get("nominal") or {}
    denomination = (
        (nom_obj.get("nominal_en") or nom_obj.get("nominal_de") or "").strip() or None
    )

    # Mint reconciliation
    mint_id: str | None = None
    mint_raw: str | None = None
    mint_uri: str | None = None
    mint_certainty = "unattributed"
    mint_list = data.get("mint") or []
    if isinstance(mint_list, list) and mint_list:
        m0 = mint_list[0]
        mint_uri = (m0.get("mint_nomisma_id") or "").strip() or None
        mint_raw = (
            m0.get("mint_name_en") or m0.get("mint_name_de") or m0.get("mint_name") or ""
        ).strip() or None
        for cand in (mint_uri, mint_raw):
            if not cand:
                continue
            mm = resolve_mint(conn, cand, year=mid_year)
            if mm is not None:
                mint_id = mm.mint_id
                mint_certainty = "confirmed" if mm.confidence >= 0.95 else "probable"
                break

    # Ruler reconciliation from linked_persons_corporations or title
    ruler_id: str | None = None
    ruler_raw: str | None = None
    co_rulers: list[str] = []
    persons = data.get("linked_persons_corporations") or {}
    person_candidates: list[tuple[int, str, str | None]] = []
    if isinstance(persons, dict):
        for group in persons.values():
            role_en = str(group.get("type_name_en") or "").lower()
            role_de = str(group.get("type_name_de") or "").lower()
            role_all = f"{role_en} {role_de}"
            if any(
                skip in role_all
                for skip in (
                    "owner",
                    "besitzer",
                    "collector",
                    "sammler",
                    "dealer",
                    "händler",
                    "haendler",
                    "seller",
                    "verkäufer",
                    "donor",
                    "finder",
                    "author",
                    "photographer",
                )
            ):
                continue
            prio = 0 if any(k in role_all for k in ("authority", "issuer", "ruler", "herrscher", "münzherr")) else 1
            items = group.get("items") or {}
            if isinstance(items, dict):
                for p in items.values():
                    pname = (
                        p.get("last_name_en")
                        or p.get("last_name_de")
                        or p.get("first_name_en")
                        or ""
                    ).strip()
                    lod = p.get("lod") or {}
                    nom_uri = None
                    if isinstance(lod, dict):
                        for uri in lod.keys():
                            if "nomisma.org/id/" in str(uri):
                                nom_uri = str(uri)
                                break
                    if pname and pname.lower() != "jesus christ":
                        person_candidates.append((prio, pname, nom_uri))
    person_candidates.sort(key=lambda x: x[0])

    for idx, (_prio, pname, nom_uri) in enumerate(person_candidates):
        if idx == 0:
            ruler_raw = pname
            rm = resolve_ruler(conn, pname, nomisma_uri=nom_uri, year=mid_year)
            if rm is not None:
                ruler_id = rm.ruler_id
        else:
            co_rulers.append(pname)

    if ruler_id is None and title:
        rm = resolve_ruler(conn, title, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id
            if ruler_raw is None:
                ruler_raw = title

    # Obverse & reverse iconography + images
    avers = data.get("avers") or {}
    revers = data.get("revers") or {}
    obv_legend = (avers.get("leg_text") or "").strip() or None
    obv_desc = (avers.get("image_description") or "").strip() or None
    rev_legend = (revers.get("leg_text") or "").strip() or None
    rev_desc = (revers.get("image_description") or "").strip() or None

    # Extract exergue mintmark after '//' in reverse legend if present
    mintmark_raw: str | None = None
    if rev_legend and "//" in rev_legend:
        mintmark_raw = rev_legend.split("//", 1)[1].strip() or None
        if mint_id is None and mintmark_raw:
            mm = resolve_mint(conn, mintmark_raw, year=mid_year)
            if mm is not None:
                mint_id = mm.mint_id
                mint_certainty = "probable"

    images: list[NormalizedImage] = []
    for side_obj, side_code in ((avers, "obv"), (revers, "rev")):
        img_url = side_obj.get("path_opt") or side_obj.get("path_thumbnail") or side_obj.get("path")
        if img_url:
            images.append(NormalizedImage(side=side_code, image_url=str(img_url)))

    # Literature & catalog citations
    lit_raw = str(data.get("literatur") or "").strip()
    catalog_refs = extract_catalog_refs([lit_raw]) if lit_raw else []

    owner_obj = data.get("owner") or {}
    owner_name = (owner_obj.get("owner_name") or "Münzkabinett Berlin (IKMK)").strip()
    inv_no = str(data.get("inventory_number") or record_id).strip()

    extra = {
        "title": title,
        "date_verbal": data.get("date_verbal"),
        "literatur": lit_raw or None,
        "comment": data.get("comment"),
        "period": (data.get("period") or {}).get("name_en"),
        "mint_nomisma_uri": mint_uri,
        "owner_isil": owner_obj.get("owner_isil_short"),
    }
    extra = {k: v for k, v in extra.items() if v}

    return NormalizedCoin(
        source_id=SOURCE_ID,
        source_record_id=record_id,
        source_url=source_url or data.get("permalink") or f"{BASE_URL}/object?id={record_id}",
        institution_or_dealer=owner_name,
        accession_or_lot_no=inv_no,
        mint_id=mint_id,
        mint_raw=mint_raw,
        mint_certainty=mint_certainty,
        ruler_id=ruler_id,
        ruler_raw=ruler_raw,
        co_rulers=co_rulers,
        authority_group="imperial",
        denomination=denomination,
        metal=metal,
        date_from=date_from,
        date_to=date_to,
        date_certainty=date_certainty,
        weight_g=parse_float_measure(data.get("weight")),
        diameter_mm=parse_float_measure(data.get("diameter")),
        die_axis_deg=parse_die_axis_deg(data.get("die_axis")),
        obverse_legend=obv_legend,
        obverse_desc=obv_desc,
        reverse_legend=rev_legend,
        reverse_desc=rev_desc,
        mintmark_raw=mintmark_raw,
        extra=extra,
        catalog_refs=catalog_refs,
        images=images,
    )


def _is_byzantine_era(coin: NormalizedCoin) -> bool:
    """Filter out pre-Byzantine Roman coins (e.g. Aelia Eudocia 423 CE) that match 'Byzanz' search."""
    if coin.date_to is not None and coin.date_to < 491:
        return False
    if coin.date_from is not None and coin.date_from > 1465:
        return False
    return True


def sync_ikmk(
    paths: ProjectPaths,
    *,
    limit: int = 30,
    delay_s: float = 0.25,
    resume: bool = True,
    refresh_existing: bool = False,
    query: str = DEFAULT_QUERY,
    byzantine_era_only: bool = True,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Incrementally fetch Byzantine coins from Münzkabinett Berlin (IKMK) via JSON-IKMK."""
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        start_cursor = get_source_watermark(coins_conn, SOURCE_ID) if resume else None
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None
        seen_pages: set[str] = set()

        try:
            with make_http_client() as client:
                # 1. Establish search session with POST to quick_search
                resp = client.post(
                    f"{BASE_URL}/quick_search?lang=en",
                    data={"quick_search_value": query, "search_type": "quick_search"},
                )
                resp.raise_for_status()

                # Jump directly to saved cursor page if resuming
                if start_cursor:
                    seen_pages.add(start_cursor)
                    resp = fetch_url(client, f"{BASE_URL}/tray?lang=en&id={start_cursor}")

                pages_scanned = 0
                max_pages = max(25, limit * 2)
                while stats.records_fetched < limit and pages_scanned < max_pages:
                    pages_scanned += 1
                    obj_ids, next_cursor = extract_ikmk_page_ids(resp.text, seen_pages)
                    if not obj_ids:
                        break
                    seen_pages.add(obj_ids[0])

                    for oid in obj_ids:
                        if stats.records_fetched >= limit:
                            break
                        if not refresh_existing and record_exists_with_source(
                            coins_conn, SOURCE_ID, oid
                        ):
                            stats.records_fetched += 1
                            stats.records_unchanged += 1
                            if on_progress:
                                on_progress(stats.records_fetched, limit, f"skip {oid}")
                            continue

                        try:
                            j_resp = fetch_url(
                                client, f"{BASE_URL}/object?id={oid}&download=json_ext"
                            )
                            coin = parse_ikmk_json(coins_conn, j_resp.content)
                            if byzantine_era_only and not _is_byzantine_era(coin):
                                continue
                            outcome = archive_and_upsert(
                                coins_conn,
                                raw_conn,
                                coin=coin,
                                raw_bytes=j_resp.content,
                                content_type="application/json",
                                http_status=j_resp.status_code,
                                http_etag=j_resp.headers.get("etag"),
                                http_last_modified=j_resp.headers.get("last-modified"),
                            )
                            stats.records_fetched += 1
                            if outcome == "inserted":
                                stats.records_inserted += 1
                            elif outcome == "updated":
                                stats.records_updated += 1
                            else:
                                stats.records_unchanged += 1
                            if on_progress:
                                on_progress(stats.records_fetched, limit, f"{outcome} {oid}")
                        except Exception:
                            stats.errors += 1

                        if delay_s > 0:
                            time.sleep(delay_s)

                    coins_conn.commit()
                    raw_conn.commit()

                    if next_cursor and next_cursor not in seen_pages:
                        seen_pages.add(next_cursor)
                        stats.cursor_end = next_cursor
                        if stats.records_fetched >= limit:
                            break
                        resp = fetch_url(client, f"{BASE_URL}/tray?lang=en&id={next_cursor}")
                    else:
                        break
        except Exception as exc:
            status = "partial" if stats.records_fetched > 0 else "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats


def reparse_ikmk(paths: ProjectPaths) -> dict[str, int]:
    """Re-parse all archived IKMK JSON-IKMK records offline from raw_archive.sqlite."""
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
                coin = parse_ikmk_json(coins_conn, raw_bytes, source_url=row["source_url"])
                archive_and_upsert(
                    coins_conn,
                    raw_conn,
                    coin=coin,
                    raw_bytes=raw_bytes,
                    content_type="application/json",
                    force_reparse=True,
                )
                counts["reparsed"] += 1
            except Exception:
                counts["errors"] += 1
    return counts
