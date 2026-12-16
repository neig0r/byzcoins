"""Official eBay Buy Browse API incremental connector for Byzantine coin listings.

Authenticates via OAuth 2.0 Client Credentials using `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET`
(or directly via a pre-minted `EBAY_OAUTH_TOKEN`) and queries eBay category `4734`
(Coins: Ancient > Byzantine 300–1400 AD) using `https://api.ebay.com/buy/browse/v1/item_summary/search`.
"""

from __future__ import annotations

import base64
import json
import os
import time
from typing import Any, Callable

import httpx

from byzcoins.config import ProjectPaths
from byzcoins.connectors import make_http_client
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

SOURCE_ID = "ebay"
EBAY_TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_BROWSE_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_BYZANTINE_CATEGORY = "4734"  # Coins: Ancient > Byzantine (300-1400 AD)


def _ebay_base_url() -> str:
    env = os.environ.get("EBAY_ENV", "").strip().lower()
    if env == "sandbox":
        return "https://api.sandbox.ebay.com"
    if env == "production":
        return "https://api.ebay.com"
    cid = os.environ.get("EBAY_CLIENT_ID", "").upper()
    csec = os.environ.get("EBAY_CLIENT_SECRET", "").upper()
    if "-SBX-" in cid or csec.startswith("SBX-"):
        return "https://api.sandbox.ebay.com"
    return "https://api.ebay.com"


def get_ebay_app_token(client: httpx.Client) -> str:
    """Obtain an OAuth 2.0 application access token from environment credentials."""
    if direct_token := os.environ.get("EBAY_OAUTH_TOKEN", "").strip():
        return direct_token

    client_id = os.environ.get("EBAY_CLIENT_ID", "").strip()
    client_secret = os.environ.get("EBAY_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise RuntimeError(
            "Missing eBay API credentials. Set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET "
            "(or EBAY_OAUTH_TOKEN) from https://developer.ebay.com/."
        )

    token_url = f"{_ebay_base_url()}/identity/v1/oauth2/token"
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    resp = client.post(
        token_url,
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data={
            "grant_type": "client_credentials",
            "scope": "https://api.ebay.com/oauth/api_scope",
        },
    )
    resp.raise_for_status()
    token = resp.json().get("access_token")
    if not token:
        raise RuntimeError("eBay OAuth response did not include access_token.")
    return str(token)


def ebay_item_to_commercial_dict(item: dict[str, Any]) -> dict[str, Any]:
    """Convert one eBay Browse API `itemSummary` JSON object into our commercial row dict."""
    item_id = str(item.get("itemId") or item.get("legacyItemId") or "").strip()
    title = str(item.get("title") or "").strip()
    desc = str(item.get("shortDescription") or "").strip()
    seller_obj = item.get("seller") or {}
    seller = str(seller_obj.get("username") or "eBay Seller").strip()

    price_obj = item.get("price") or item.get("currentBidPrice") or {}
    price_val = str(price_obj.get("value") or "")
    currency = str(price_obj.get("currency") or "USD").upper()

    img_obj = item.get("image") or {}
    img_url = str(img_obj.get("imageUrl") or "")
    if not img_url:
        thumbs = item.get("thumbnailImages") or []
        if thumbs and isinstance(thumbs[0], dict):
            img_url = str(thumbs[0].get("imageUrl") or "")

    return {
        "id": item_id,
        "dealer": f"eBay:{seller}",
        "lot": str(item.get("legacyItemId") or item_id),
        "title": title,
        "description": desc,
        "price": price_val,
        "currency": currency,
        "sale_date": str(item.get("itemCreationDate") or item.get("itemEndDate") or "")[:10],
        "status": "listed",
        "grade": str(item.get("condition") or ""),
        "url": str(item.get("itemWebUrl") or ""),
        "image_url": img_url,
    }


def sync_ebay(
    paths: ProjectPaths,
    *,
    limit: int = 200,
    delay_s: float = 0.25,
    resume: bool = True,
    refresh_existing: bool = False,
    query: str = "Byzantine coin",
    category_ids: str = EBAY_BYZANTINE_CATEGORY,
    marketplace_id: str = "EBAY_US",
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Incrementally fetch active Byzantine coin listings via the official eBay Buy Browse API."""
    sear_index = SearCatalogIndex(paths.curated_dir)

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        coins_conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
            VALUES (
                'ebay',
                'eBay Byzantine Coins (Official Browse API)',
                'retail',
                'https://api.ebay.com/buy/browse/v1/item_summary/search',
                'eBay API License Agreement',
                'Retail listings from eBay Ancient Byzantine category (4734); keep stratified separately due to attribution variance.'
            )
            """
        )
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)

        offset = 0
        if resume:
            wm = get_source_watermark(coins_conn, SOURCE_ID)
            if wm and wm.isdigit():
                offset = int(wm)
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None

        try:
            with make_http_client(timeout_s=25.0) as client:
                token = get_ebay_app_token(client)
                headers = {
                    "Authorization": f"Bearer {token}",
                    "X-EBAY-C-MARKETPLACE-ID": marketplace_id,
                    "Accept": "application/json",
                }

                browse_url = f"{_ebay_base_url()}/buy/browse/v1/item_summary/search"
                while stats.records_fetched < limit:
                    page_limit = min(200, limit - stats.records_fetched)
                    params = {
                        "q": query,
                        "category_ids": category_ids,
                        "limit": str(page_limit),
                        "offset": str(offset),
                    }
                    resp = client.get(browse_url, headers=headers, params=params)
                    resp.raise_for_status()
                    payload = resp.json()
                    items = payload.get("itemSummaries") or []
                    total = int(payload.get("total") or 0)
                    if not items:
                        break

                    for idx, item in enumerate(items, start=1):
                        if stats.records_fetched >= limit:
                            break
                        row_dict = ebay_item_to_commercial_dict(item)
                        rid = row_dict["id"]
                        if not rid:
                            continue
                        if not refresh_existing and record_exists_with_source(
                            coins_conn, SOURCE_ID, rid
                        ):
                            stats.records_fetched += 1
                            stats.records_unchanged += 1
                            continue
                        try:
                            coin = parse_commercial_row(
                                coins_conn,
                                row_dict,
                                row_index=idx,
                                source_id=SOURCE_ID,
                                sear_index=sear_index,
                            )
                            raw_bytes = json.dumps(
                                item, sort_keys=True, ensure_ascii=False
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

                    offset += len(items)
                    stats.cursor_end = str(offset)
                    coins_conn.commit()
                    raw_conn.commit()
                    if offset >= total:
                        break
                    if delay_s > 0:
                        time.sleep(delay_s)
        except Exception as exc:
            status = "partial" if stats.records_fetched > 0 else "failed"
            error_msg = str(exc)
            raise
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats
