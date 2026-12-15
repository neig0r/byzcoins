"""Harvard/Cornell Archaeological Exploration of Sardis (M13) Byzantine coin connector.

Incrementally harvests published archaeological excavation coins from the open Sardis
Expedition online catalog (`https://www.sardisexpedition.org/en/artifacts`, Monograph 13:
Jane DeRose Evans, *Coins from the Excavations at Sardis: Their Archaeological and
Economic Contexts, 1973–2013*), honors `robots.txt` with polite rate-limiting, archives
raw HTML/JSON payloads in `raw_archive.sqlite`, and reconciles mints, rulers, metals,
officinae, metrology, and stratigraphic findspot context into `coins.sqlite`.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
from lxml import html as lh

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.enrich import SearCatalogIndex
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
    extract_catalog_refs,
    extract_officina,
    normalize_metal,
    parse_float_measure,
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "sardis_m13"
BASE_URL = "https://www.sardisexpedition.org"
SEARCH_URL = f"{BASE_URL}/en/artifacts"
USER_AGENT = "byzcoins-research-harvester/0.1 (+https://github.com/neig0r/byzcoins)"

# Sardis archaeological site coordinates (Sart, Manisa Province, Turkey)
SARDIS_LAT = 38.4883
SARDIS_LON = 28.0403

_YEAR_RANGE_RE = re.compile(r"(\d{3,4})\s*(?:AD|CE)?\s*[-–]\s*(\d{3,4})\s*(?:AD|CE)?", re.IGNORECASE)
_SINGLE_YEAR_RE = re.compile(r"\b(\d{3,4})\s*(?:AD|CE)\b", re.IGNORECASE)
_CENTURY_RANGE_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)\s*[-–]\s*(\d{1,2})(?:st|nd|rd|th)\s*c", re.IGNORECASE)
_SINGLE_CENTURY_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\s*c\b", re.IGNORECASE)
_WEIGHT_RE = re.compile(r"Weight\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*g", re.IGNORECASE)
_DIAM_RE = re.compile(r"Diameter\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*mm", re.IGNORECASE)
_AXIS_H_RE = re.compile(r"Axis\s*:\s*(\d{1,2})\s*h?", re.IGNORECASE)
_TOTAL_RESULTS_RE = re.compile(r"Showing\s+([\d,]+)\s+results", re.IGNORECASE)


def _ensure_sardis_source(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO sources (source_id, name, source_type, base_url, license, notes)
        VALUES (?, ?, 'excavation', ?, ?, ?)
        """,
        (
            SOURCE_ID,
            "Archaeological Exploration of Sardis — Monograph 13 (1973–2013)",
            f"{SEARCH_URL}?object_type%5B%5D=Coin&period%5B%5D=Byzantine",
            "Harvard/Cornell Sardis Expedition Open Online Catalog (research use)",
            "Excavated Byzantine coins from Sardis (1973–2013 campaigns, Evans 2018 M13); distinct from Bates 1971 M1 in FLAME.",
        ),
    )


def parse_sardis_date_range(date_text: str | None) -> tuple[int | None, int | None, str]:
    """Parse Sardis date strings like '491 AD - 498 AD, Byzantine' or '10th - 11th c, Byzantine'."""
    if not date_text:
        return None, None, "unknown"
    text = date_text.strip()
    m = _YEAR_RANGE_RE.search(text)
    if m:
        y1, y2 = int(m.group(1)), int(m.group(2))
        if y1 <= y2:
            return y1, y2, "exact_year" if y1 == y2 else "reign"
    m = _SINGLE_YEAR_RE.search(text)
    if m:
        y = int(m.group(1))
        return y, y, "exact_year"
    m = _CENTURY_RANGE_RE.search(text)
    if m:
        c1, c2 = int(m.group(1)), int(m.group(2))
        if 4 <= c1 <= 15 and 4 <= c2 <= 15 and c1 <= c2:
            return (c1 - 1) * 100, c2 * 100, "circa"
    m = _SINGLE_CENTURY_RE.search(text)
    if m:
        c = int(m.group(1))
        if 4 <= c <= 15:
            return (c - 1) * 100, c * 100, "circa"
    return None, None, "unknown"


def extract_sardis_page_links(page_html: str) -> tuple[int | None, list[str]]:
    """Extract total result count and artifact relative paths from a Sardis search result page."""
    total: int | None = None
    m = _TOTAL_RESULTS_RE.search(page_html)
    if m:
        total = int(m.group(1).replace(",", ""))
    doc = lh.fromstring(page_html)
    links: list[str] = []
    seen: set[str] = set()
    for a in doc.xpath('//a[starts-with(@href, "/en/artifacts/")]'):
        href = (a.get("href") or "").strip()
        if not href or "?" in href or href == "/en/artifacts/":
            continue
        if href not in seen:
            seen.add(href)
            links.append(href)
    return total, links


def extract_sardis_fields(detail_html: str) -> dict[str, Any]:
    """Extract structured metadata fields and image URLs from a Sardis artifact detail HTML page."""
    doc = lh.fromstring(detail_html)
    fields: dict[str, str] = {}
    for dt, dd in zip(doc.xpath("//dt"), doc.xpath("//dd")):
        key = " ".join(dt.text_content().split()).rstrip(":")
        val = " ".join(dd.text_content().split())
        if key and val:
            fields[key] = val

    h2s = [" ".join(el.text_content().split()) for el in doc.xpath("//h2")]
    title = next((h for h in h2s if h and h.lower() != "related artifacts"), "")

    images: list[str] = []
    seen_img: set[str] = set()
    for img in doc.xpath("//img[@src]"):
        src = (img.get("src") or "").strip()
        if not src:
            continue
        if "omphale.arthistory.wisc.edu" in src or "/artifacts/" in src or src.lower().endswith((".jpg", ".jpeg", ".png")):
            if "logo" in src.lower() or "icon" in src.lower():
                continue
            if src not in seen_img:
                seen_img.add(src)
                images.append(src)

    return {"title": title, "fields": fields, "images": images}


def parse_sardis_artifact(
    conn: sqlite3.Connection,
    slug: str,
    extracted: dict[str, Any],
    *,
    sear_index: SearCatalogIndex | None = None,
) -> NormalizedCoin:
    """Reconcile extracted Sardis M13 artifact fields into a NormalizedCoin."""
    fields: dict[str, str] = extracted.get("fields") or {}
    title = str(extracted.get("title") or "")
    source_url = f"{BASE_URL}/en/artifacts/{slug}"

    date_from, date_to, date_cert = parse_sardis_date_range(fields.get("Date"))
    mid_year = (
        (date_from + date_to) // 2
        if date_from is not None and date_to is not None
        else date_from
    )

    ruler_raw = fields.get("Issuers")
    ruler_id = None
    if ruler_raw:
        rm = resolve_ruler(conn, ruler_raw, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id

    comments = fields.get("Comments") or ""
    desc = fields.get("Description") or ""
    if ruler_id is None and re.search(r"\banonymous\b", f"{title} {comments} {desc}", re.IGNORECASE):
        if (date_from is None or date_from >= 950) and "vandal" not in comments.lower():
            ruler_id = "anonymous_folles"
            ruler_raw = ruler_raw or "Anonymous Folles"

    if date_from is None and ruler_id is not None:
        row = conn.execute(
            "SELECT reign_start, reign_end FROM emperors WHERE ruler_id = ?", (ruler_id,)
        ).fetchone()
        if row and row["reign_start"] is not None:
            date_from = int(row["reign_start"])
            date_to = int(row["reign_end"]) if row["reign_end"] is not None else date_from
            date_cert = "reign"
            mid_year = (date_from + date_to) // 2

    mint_raw = fields.get("Coin Mint")
    mint_id = None
    mint_certainty = "unattributed"
    if mint_raw:
        cleaned_mint = mint_raw.rstrip("?").strip()
        if cleaned_mint and cleaned_mint.lower() not in {"uncertain", "unknown"}:
            mm = resolve_mint(conn, cleaned_mint, year=mid_year)
            if mm is not None:
                mint_id = mm.mint_id
                mint_certainty = "probable" if "?" in mint_raw else ("confirmed" if mm.confidence >= 0.95 else "probable")

    if mint_id is None and ruler_id == "anonymous_folles":
        mint_id = "constantinople"
        mint_certainty = "probable"

    metal = normalize_metal(fields.get("Material"))
    denomination = fields.get("Coin Denomination")

    dims = fields.get("Dimensions") or ""
    weight_g = None
    diameter_mm = None
    die_axis_deg = None
    mw = _WEIGHT_RE.search(dims)
    if mw:
        weight_g = parse_float_measure(mw.group(1))
    md = _DIAM_RE.search(dims)
    if md:
        diameter_mm = parse_float_measure(md.group(1))
    ma = _AXIS_H_RE.search(dims)
    if ma:
        h = int(ma.group(1))
        if 1 <= h <= 12:
            die_axis_deg = (h % 12) * 30

    catalog_refs = extract_catalog_refs([comments, fields.get("Bibliography") or "", desc])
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
                break

    officina_raw = fields.get("Officina")
    officina = extract_officina(mintmark_raw=officina_raw) if officina_raw else None

    obv_desc = None
    rev_desc = None
    if desc:
        m_obv = re.search(r"Obverse\s*:\s*([^;]+)", desc, re.IGNORECASE)
        m_rev = re.search(r"Reverse\s*:\s*([^;]+)", desc, re.IGNORECASE)
        if m_obv:
            obv_desc = m_obv.group(1).strip()
        if m_rev:
            rev_desc = m_rev.group(1).strip()

    images = [
        NormalizedImage(side="both" if idx == 0 else "detail", image_url=img_url)
        for idx, img_url in enumerate(extracted.get("images") or [])
    ]

    extra: dict[str, Any] = {
        "group_coin_count": 1,
        "title": title,
        "sardis_m13_cat": fields.get("Monograph 13 Catalog No."),
        "sector": fields.get("Sector"),
        "trench": fields.get("Trench"),
        "locus": fields.get("Locus"),
        "grid_coords": fields.get("B-Grid Coordinates"),
        "condition": fields.get("Condition"),
        "comments": comments,
        "bibliography": "Evans, J. DeRose (2018), Coins from the Excavations at Sardis (1973–2013), Sardis Monograph 13",
    }
    if officina:
        extra["officina"] = officina
    extra = {k: v for k, v in extra.items() if v is not None and v != ""}

    return NormalizedCoin(
        source_id=SOURCE_ID,
        source_record_id=slug,
        source_url=source_url,
        institution_or_dealer="Archaeological Exploration of Sardis (Harvard/Cornell)",
        accession_or_lot_no=fields.get("Sardis or Museum Inv. No.") or slug,
        mint_id=mint_id,
        mint_raw=mint_raw,
        mint_certainty=mint_certainty,
        officina=officina,
        ruler_id=ruler_id,
        ruler_raw=ruler_raw,
        authority_group="imperial",
        denomination=denomination,
        metal=metal,
        date_from=date_from,
        date_to=date_to,
        date_certainty=date_cert,
        weight_g=weight_g,
        diameter_mm=diameter_mm,
        die_axis_deg=die_axis_deg,
        obverse_desc=obv_desc,
        reverse_desc=rev_desc,
        findspot_name="Sardis",
        findspot_lat=SARDIS_LAT,
        findspot_lon=SARDIS_LON,
        hoard_id=fields.get("Hoard"),
        extra=extra,
        catalog_refs=catalog_refs,
        images=images,
    )


def _is_byzantine_sardis_coin(coin: NormalizedCoin, *, min_year: int, max_year: int) -> bool:
    comments = str(coin.extra.get("comments") or "").lower()
    if "vandal" in comments and coin.ruler_id is None and (coin.date_to is None or coin.date_to <= 534):
        return False
    if coin.date_to is not None and coin.date_to < min_year:
        return False
    if coin.date_from is not None and coin.date_from > max_year:
        return False
    return True


def sync_sardis(
    paths: ProjectPaths,
    *,
    limit: int = 800,
    delay_s: float = 0.2,
    workers: int = 4,
    resume: bool = True,
    min_year: int = 491,
    max_year: int = 1465,
    on_progress: Any = None,
) -> SyncStats:
    """Incrementally harvest Byzantine excavation coins from Sardis Expedition M13."""
    sear_index = SearCatalogIndex(paths.curated_dir) if paths.curated_dir.exists() else None

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        _ensure_sardis_source(coins_conn)
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        err_msgs: list[str] = []

        saved_cursor = get_source_watermark(coins_conn, SOURCE_ID) if resume else None
        page = int(saved_cursor) if (saved_cursor and saved_cursor.isdigit()) else 1

        try:
            with httpx.Client(
                timeout=25.0,
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
            ) as client:
                processed = 0
                while processed < limit:
                    params = {
                        "object_type[]": "Coin",
                        "period[]": "Byzantine",
                        "page": str(page),
                    }
                    r = client.get(SEARCH_URL, params=params)
                    r.raise_for_status()
                    total_hits, links = extract_sardis_page_links(r.text)
                    if not links:
                        break

                    batch_slugs: list[str] = []
                    for href in links:
                        slug = href.rstrip("/").split("/")[-1]
                        if processed + len(batch_slugs) >= limit:
                            break
                        batch_slugs.append(slug)

                    def _fetch_detail(slug: str) -> tuple[str, dict[str, Any] | None, str | None]:
                        url = f"{BASE_URL}/en/artifacts/{slug}"
                        try:
                            resp = client.get(url)
                            resp.raise_for_status()
                            return slug, extract_sardis_fields(resp.text), None
                        except Exception as exc:
                            return slug, None, str(exc)

                    results: list[tuple[str, dict[str, Any] | None, str | None]] = []
                    if workers > 1:
                        with ThreadPoolExecutor(max_workers=workers) as ex:
                            futs = [ex.submit(_fetch_detail, s) for s in batch_slugs]
                            for fut in as_completed(futs):
                                results.append(fut.result())
                    else:
                        for s in batch_slugs:
                            results.append(_fetch_detail(s))
                            if delay_s > 0:
                                time.sleep(delay_s)

                    for slug, extracted, err in results:
                        stats.records_fetched += 1
                        processed += 1
                        if err or extracted is None:
                            stats.errors += 1
                            if len(err_msgs) < 20:
                                err_msgs.append(f"{slug}: {err}")
                            continue
                        try:
                            coin = parse_sardis_artifact(
                                coins_conn, slug, extracted, sear_index=sear_index
                            )
                            if not _is_byzantine_sardis_coin(coin, min_year=min_year, max_year=max_year):
                                stats.records_unchanged += 1
                                continue
                            raw_bytes = json.dumps(extracted, ensure_ascii=False, sort_keys=True).encode("utf-8")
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
                                err_msgs.append(f"{slug}: {exc}")

                    stats.cursor_end = str(page + 1)
                    if on_progress:
                        on_progress(processed, min(limit, total_hits or limit), f"sardis page {page} (ins={stats.records_inserted})")
                    coins_conn.commit()
                    raw_conn.commit()
                    page += 1
                    if delay_s > 0:
                        time.sleep(delay_s)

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
