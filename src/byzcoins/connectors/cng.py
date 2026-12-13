"""CNG (Classical Numismatic Group) live incremental auction connector.

Strictly honors `https://auctions.cngcoins.com/robots.txt` (`Disallow:` empty, `Crawl-delay: 10`).
Extracts structured JSON lots from `viewVars["lots"]["result_page"]` (up to 96 lots per request),
archives raw JSON per lot in `raw_archive.sqlite`, and enriches via SearCatalogIndex.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from typing import Any, Callable
from urllib.parse import quote

from byzcoins.config import ProjectPaths
from byzcoins.connectors import fetch_url, make_http_client
from byzcoins.connectors.commercial import parse_commercial_row
from byzcoins.db import open_db
from byzcoins.enrich import SearCatalogIndex
from byzcoins.ingest import (
    SyncStats,
    archive_and_upsert,
    finish_ingestion_run,
    get_source_watermark,
    record_exists_with_source,
    start_ingestion_run,
)

SOURCE_ID = "cng"
BASE_URL = "https://auctions.cngcoins.com"
DEFAULT_QUERY = "Byzantine"
DEFAULT_CRAWL_DELAY_S = 10.5  # robots.txt Crawl-delay: 10

_TAG_RE = re.compile(r"<[^>]+>")
_GROUP_LOT_RE = re.compile(
    r"\b(?:lot\s+of\s+(?:\w+\s+)?\(?[2-9]\d*\)?|group\s+of|mixed\.|pair\s+of|coins\s+in\s+lot)\b",
    re.IGNORECASE,
)
_NON_COIN_RE = re.compile(r"\b(?:pb\s+seal|lead\s+seal|bulla|weight\s+of|exagium|ring|amulet)\b", re.IGNORECASE)


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(html_lib.unescape(_TAG_RE.sub(" ", text)).split())


def extract_cng_viewvars_lots(page_html: str) -> tuple[int, list[dict[str, Any]]]:
    """Extract (total_num_results, result_page_lots) from CNG's embedded viewVars JSON."""
    m = re.search(r"viewVars\s*=\s*(\{.*)", page_html)
    if not m:
        return 0, []
    obj, _ = json.JSONDecoder().raw_decode(m.group(1))
    lots_block = obj.get("lots") or {}
    if not isinstance(lots_block, dict):
        return 0, []
    total = int((lots_block.get("query_info") or {}).get("total_num_results") or 0)
    result_page = lots_block.get("result_page") or []
    return total, result_page if isinstance(result_page, list) else []


def cng_lot_to_commercial_dict(lot: dict[str, Any]) -> dict[str, Any]:
    """Convert one raw CNG viewVars lot object into our normalized commercial row dict."""
    row_id = str(lot.get("row_id") or "").strip()
    title = _strip_html(str(lot.get("title") or ""))
    desc = _strip_html(str(lot.get("truncated_description") or ""))

    auction = lot.get("auction") or {}
    sale_name = ""
    sale_date = ""
    if isinstance(auction, dict):
        sale_name = str(
            auction.get("title") or auction.get("name") or auction.get("row_id") or ""
        ).strip()
        sale_date = str(
            auction.get("end_date")
            or auction.get("start_date")
            or auction.get("auction_date")
            or lot.get("last_updated")
            or ""
        )[:10]

    lot_num = lot.get("lot_number")
    lot_ext = str(lot.get("lot_number_extension") or "")
    lot_str = f"{lot_num}{lot_ext}" if lot_num is not None else ""

    price = lot.get("sold_price") or lot.get("highest_live_bid") or lot.get("estimate_high") or lot.get("estimate_low")
    currency = str(lot.get("currency_code") or "USD").strip().upper()

    detail_path = str(lot.get("_detail_url") or "").strip()
    url = (
        detail_path
        if detail_path.startswith("http")
        else f"{BASE_URL}{detail_path}"
        if detail_path.startswith("/")
        else f"{BASE_URL}/lots/view/{row_id}"
    )

    thumb = lot.get("cover_thumbnail")
    img_url = ""
    if isinstance(thumb, str):
        img_url = thumb
    elif isinstance(thumb, dict):
        img_url = str(thumb.get("url") or thumb.get("image_url") or thumb.get("src") or "")

    return {
        "id": row_id,
        "auction_house": "Classical Numismatic Group (CNG)",
        "sale": sale_name,
        "lot": lot_str,
        "title": title,
        "description": desc,
        "price": str(price) if price is not None else "",
        "currency": currency,
        "sale_date": sale_date,
        "status": str(lot.get("status") or "sold"),
        "url": url,
        "image_url": img_url,
    }


def _is_single_byzantine_coin(lot: dict[str, Any], row_dict: dict[str, Any]) -> bool:
    if lot.get("is_mixed_lot"):
        return False
    combined = f"{row_dict['title']} {row_dict['description']}"
    if _GROUP_LOT_RE.search(row_dict["title"]):
        return False
    if _NON_COIN_RE.search(row_dict["title"]):
        return False
    # Exclude clearly non-Byzantine lots that merely mention 'Byzantine' in provenance
    if "arab-byzantine" in combined.lower() or "umayyad" in row_dict["title"].lower():
        return False
    return True


def sync_cng(
    paths: ProjectPaths,
    *,
    limit: int = 200,
    page_size: int = 96,
    delay_s: float = DEFAULT_CRAWL_DELAY_S,
    resume: bool = True,
    refresh_existing: bool = False,
    query: str = DEFAULT_QUERY,
    include_group_lots: bool = False,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Incrementally harvest Byzantine auction lots from CNG respecting robots.txt Crawl-delay: 10."""
    effective_delay = max(10.0, delay_s)
    page_size = max(24, min(page_size, 96))
    sear_index = SearCatalogIndex(paths.curated_dir)

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        coins_conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
            VALUES (
                'cng',
                'Classical Numismatic Group (CNG) Auction Archive',
                'auction',
                'https://auctions.cngcoins.com/',
                'Public auction archive (Crawl-delay: 10 respected)',
                'Structured CNG auction lots with hammer prices, metrology, and DOC/MIB/SB citations.'
            )
            """
        )
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)

        page = 1
        if resume:
            wm = get_source_watermark(coins_conn, SOURCE_ID)
            if wm and wm.isdigit():
                page = max(1, int(wm))
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None

        try:
            with make_http_client(timeout_s=25.0) as client:
                pages_fetched = 0
                max_pages = max(12, (limit // 20) + 4)
                while stats.records_fetched < limit and pages_fetched < max_pages:
                    if pages_fetched > 0:
                        time.sleep(effective_delay)
                    url = f"{BASE_URL}/lots?search={quote(query)}&limit={page_size}&page={page}"
                    resp = fetch_url(client, url)
                    pages_fetched += 1
                    total, lots = extract_cng_viewvars_lots(resp.text)
                    if not lots:
                        break

                    for idx, lot in enumerate(lots, start=1):
                        if stats.records_fetched >= limit:
                            break
                        row_dict = cng_lot_to_commercial_dict(lot)
                        rid = row_dict["id"]
                        if not rid:
                            continue
                        if not include_group_lots and not _is_single_byzantine_coin(lot, row_dict):
                            continue
                        if not refresh_existing and record_exists_with_source(
                            coins_conn, SOURCE_ID, rid
                        ):
                            stats.records_fetched += 1
                            stats.records_unchanged += 1
                            if on_progress:
                                on_progress(stats.records_fetched, limit, f"skip {rid}")
                            continue
                        try:
                            coin = parse_commercial_row(
                                coins_conn,
                                row_dict,
                                row_index=idx,
                                source_id=SOURCE_ID,
                                sear_index=sear_index,
                            )
                            # Keep only Byzantine-era dates if explicitly dated
                            if coin.date_to is not None and coin.date_to < 491:
                                continue
                            raw_bytes = json.dumps(
                                lot, sort_keys=True, ensure_ascii=False
                            ).encode("utf-8")
                            outcome = archive_and_upsert(
                                coins_conn,
                                raw_conn,
                                coin=coin,
                                raw_bytes=raw_bytes,
                                content_type="application/json",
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
                                on_progress(stats.records_fetched, limit, f"{outcome} {rid}")
                        except Exception:
                            stats.errors += 1

                    stats.cursor_end = str(page + 1)
                    coins_conn.commit()
                    raw_conn.commit()
                    page += 1
                    if (page - 1) * page_size >= total:
                        break
        except Exception as exc:
            status = "partial" if stats.records_fetched > 0 else "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats
