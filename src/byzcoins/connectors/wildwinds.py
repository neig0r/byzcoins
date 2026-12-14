"""Wildwinds Byzantine reference catalog parser, local `.txt` importer, and polite live harvester.

Strictly honors `https://www.wildwinds.com/robots.txt` (`Crawl-delay: 30`; avoids `t.html`,
`cgi`, `bigpic`, `/coins/sear/`). Fetches only `/coins/byz/i.html` and per-emperor
`/coins/byz/<ruler>/i.html` tables (one polite HTTP request per emperor yields dozens to
hundreds of auction/dealer reference specimens with Sear SB numbers, metals, metrology,
DOC/MIB citations, and image URLs).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from lxml import html as lxml_html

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

SOURCE_ID = "wildwinds"
BYZ_INDEX_URL = "https://www.wildwinds.com/coins/byz/i.html"
BYZ_BASE_URL = "https://www.wildwinds.com/coins/byz"
DEFAULT_CRAWL_DELAY_S = 30.5  # robots.txt Crawl-delay: 30

_SB_BLOCK_RE = re.compile(r"(?:^|\n)\s*(?:SB|Sear)\s*0*(\d{1,4}[A-Za-z]?)\b", re.IGNORECASE)
_BGCOLOR_METAL: dict[str, str] = {
    "#ffd700": "AV",
    "#ffff00": "AV",
    "#f0e68c": "EL",
    "#c0c0c0": "AR",
    "#d3d3d3": "BI",
    "#b87333": "AE",
    "#cd7f32": "AE",
    "#cc9966": "AE",
}


def parse_wildwinds_index_rulers(index_html: str) -> list[str]:
    """Extract sorted unique ruler directory slugs from /coins/byz/i.html."""
    slugs = sorted(set(re.findall(r'href="([A-Za-z0-9_]+)/i\.html"', index_html)))
    return slugs


def parse_wildwinds_ruler_html(ruler_slug: str, page_html: str) -> list[dict[str, Any]]:
    """Parse a Wildwinds per-emperor `i.html` catalog table into commercial-style row dicts."""
    doc = lxml_html.fromstring(page_html)
    entries: list[dict[str, Any]] = []
    ruler_base = f"{BYZ_BASE_URL}/{ruler_slug}"

    for tr in doc.xpath("//tr"):
        tds = tr.xpath("./td")
        if len(tds) < 2:
            continue
        ref_cell = tds[0]
        desc_cell = tds[1]
        ref_text = " ".join(ref_cell.text_content().split()).strip()
        desc_text = " ".join(desc_cell.text_content().split()).strip()
        if not desc_text or len(desc_text) < 15:
            continue

        # Identify metal from table cell bgcolor if present
        bg = (ref_cell.get("bgcolor") or "").strip().lower()
        metal_hint = _BGCOLOR_METAL.get(bg, "")

        # Extract linked specimen text/image files in columns 2..3 (each pair represents a real specimen)
        txt_hrefs = tds[2].xpath(".//a/@href") if len(tds) > 2 else []
        img_hrefs = tds[3].xpath(".//a/@href") if len(tds) > 3 else []
        specimen_count = max(1, len(txt_hrefs), len(img_hrefs))

        # Emit one record per cataloged specimen on Wildwinds (preserves true specimen availability!)
        for s_idx in range(specimen_count):
            txt_rel = txt_hrefs[s_idx] if s_idx < len(txt_hrefs) else ""
            img_rel = img_hrefs[s_idx] if s_idx < len(img_hrefs) else ""
            item_url = f"{ruler_base}/{txt_rel}" if txt_rel else f"{ruler_base}/i.html"
            img_url = f"{ruler_base}/{img_rel}" if img_rel else ""

            sig = f"{ruler_slug}|{ref_text}|{txt_rel or s_idx}|{desc_text[:80]}"
            rec_id = f"ww:{ruler_slug}:{txt_rel or hashlib.sha1(sig.encode('utf-8')).hexdigest()[:10]}"

            entries.append(
                {
                    "id": rec_id,
                    "dealer": "Wildwinds Auction/Dealer Archive",
                    "lot": txt_rel.removesuffix(".txt") if txt_rel else f"{ref_text}#{s_idx + 1}",
                    "ruler": ruler_slug.replace("_", " "),
                    "title": f"{ref_text} {desc_text[:140]}".strip(),
                    "description": desc_text,
                    "reference": ref_text,
                    "metal": metal_hint,
                    "url": item_url,
                    "image_url": img_url,
                }
            )
    return entries


def sync_wildwinds(
    paths: ProjectPaths,
    *,
    limit: int = 300,
    max_rulers: int = 15,
    delay_s: float = DEFAULT_CRAWL_DELAY_S,
    resume: bool = True,
    refresh_existing: bool = False,
    ruler_filter: str | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> SyncStats:
    """Incrementally harvest Wildwinds Byzantine emperor `i.html` tables obeying Crawl-delay: 30."""
    effective_delay = max(30.0, delay_s)
    sear_index = SearCatalogIndex(paths.curated_dir)

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        start_idx = 0
        if resume and not ruler_filter:
            wm = get_source_watermark(coins_conn, SOURCE_ID)
            if wm and wm.isdigit():
                start_idx = int(wm)
        coins_conn.commit()

        status = "completed"
        error_msg: str | None = None

        try:
            with make_http_client(timeout_s=25.0) as client:
                idx_resp = fetch_url(client, BYZ_INDEX_URL)
                rulers = parse_wildwinds_index_rulers(idx_resp.text)
                if ruler_filter:
                    rf = ruler_filter.lower()
                    rulers = [r for r in rulers if rf in r.lower()]
                    start_idx = 0

                rulers_done = 0
                for r_idx in range(start_idx, len(rulers)):
                    if stats.records_fetched >= limit or rulers_done >= max_rulers:
                        break
                    slug = rulers[r_idx]
                    # Strictly honor Wildwinds robots.txt Crawl-delay: 30 after every HTTP request
                    time.sleep(effective_delay)
                    page_url = f"{BYZ_BASE_URL}/{slug}/i.html"
                    try:
                        resp = fetch_url(client, page_url)
                    except Exception:
                        stats.errors += 1
                        rulers_done += 1
                        continue

                    entries = parse_wildwinds_ruler_html(slug, resp.text)
                    for e_idx, entry in enumerate(entries, start=1):
                        if stats.records_fetched >= limit:
                            break
                        rid = entry["id"]
                        if not refresh_existing and record_exists_with_source(
                            coins_conn, SOURCE_ID, rid
                        ):
                            stats.records_fetched += 1
                            stats.records_unchanged += 1
                            continue
                        try:
                            coin = parse_commercial_row(
                                coins_conn,
                                entry,
                                row_index=e_idx,
                                source_id=SOURCE_ID,
                                sear_index=sear_index,
                            )
                            raw_bytes = json.dumps(
                                entry, sort_keys=True, ensure_ascii=False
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
                                on_progress(stats.records_fetched, limit, f"{slug}: {outcome} {rid}")
                        except Exception:
                            stats.errors += 1

                    rulers_done += 1
                    if not ruler_filter:
                        stats.cursor_end = str(r_idx + 1)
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


def parse_wildwinds_text_blocks(raw_text: str) -> list[dict[str, str]]:
    """Split a local Wildwinds ruler catalog `.txt` file into structured per-coin dicts."""
    blocks = re.split(r"\n\s*[-=]{4,}\s*\n|\n{2,}", raw_text.strip())
    entries: list[dict[str, str]] = []
    for block in blocks:
        cleaned = block.strip()
        if not cleaned:
            continue
        sb_match = _SB_BLOCK_RE.search(cleaned)
        if not sb_match:
            continue
        sb_num = sb_match.group(1)
        lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
        first_line = lines[0]
        rest = " ".join(lines[1:]) if len(lines) > 1 else first_line

        img_url = ""
        for ln in lines:
            m_img = re.search(r"(https?://\S+\.(?:jpg|jpeg|png|webp))", ln, re.IGNORECASE)
            if m_img:
                img_url = m_img.group(1)
                break

        dealer = "Wildwinds Archive"
        lot_no = ""
        m_auc = re.search(
            r"\b(CNG|Classical Numismatic Group|Roma|Leu|Savoca|Gorny|Künker|Heritage|Triton|Nomos|Naville|Numismatik Naumann)\b([^.;\n]{0,40})",
            cleaned,
            re.IGNORECASE,
        )
        if m_auc:
            dealer = m_auc.group(1).strip()
            lot_no = m_auc.group(2).strip(" ,:")

        entries.append(
            {
                "id": f"ww_sb{sb_num}_{hashlib.sha1(cleaned.encode('utf-8')).hexdigest()[:10]}",
                "title": first_line,
                "description": rest,
                "reference": f"SB {sb_num}",
                "dealer": dealer,
                "lot": lot_no,
                "image_url": img_url,
            }
        )
    return entries


def import_wildwinds_txt(
    paths: ProjectPaths,
    *,
    txt_path: Path,
    source_id: str = SOURCE_ID,
) -> SyncStats:
    """Import a local Wildwinds Byzantine `.txt` catalog dump incrementally."""
    sear_index = SearCatalogIndex(paths.curated_dir)
    raw_text = txt_path.read_text(encoding="utf-8-sig", errors="replace")
    entries = parse_wildwinds_text_blocks(raw_text)

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        run_id = start_ingestion_run(coins_conn, source_id)
        stats = SyncStats(run_id=run_id, source_id=source_id)
        status = "completed"
        error_msg: str | None = None

        try:
            for idx, entry in enumerate(entries, start=1):
                try:
                    coin = parse_commercial_row(
                        coins_conn,
                        entry,
                        row_index=idx,
                        source_id=source_id,
                        sear_index=sear_index,
                    )
                    raw_bytes = json.dumps(entry, sort_keys=True, ensure_ascii=False).encode("utf-8")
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
            stats.cursor_end = txt_path.name
        except Exception as exc:
            status = "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats
