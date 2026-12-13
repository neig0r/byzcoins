"""Commercial coin shop, auction archive (CSV/JSONL), and Wildwinds importers.

Parses messy retail/auction listings (VCoins, MA-Shops, CNG, NumisBids, Sixbid, Biddr,
ACSearch, Wildwinds), extracts prose metrology/grades/prices/refs, reconciles canonical
mints & rulers, and enriches incomplete records from the curated Sear (SB) typology index.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.enrich import SearCatalogIndex
from byzcoins.ingest import (
    NormalizedCoin,
    NormalizedImage,
    SyncStats,
    archive_and_upsert,
    finish_ingestion_run,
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

# Approximate FX rates for analytical price comparison (original amount & currency always preserved).
_APPROX_FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "$": 1.0,
    "EUR": 1.08,
    "€": 1.08,
    "GBP": 1.27,
    "£": 1.27,
    "CHF": 1.13,
    "CAD": 0.73,
    "AUD": 0.65,
}

_WEIGHT_RE = re.compile(r"\b(\d{1,2}(?:[.,]\d{1,3})?)\s*(?:g|gr|gm|grams?)\b", re.IGNORECASE)
_DIAM_RE = re.compile(r"\b(\d{1,2}(?:[.,]\d{1,2})?)\s*mm\b", re.IGNORECASE)
_AXIS_RE = re.compile(r"\b(1[0-2]|[1-9])\s*h\b", re.IGNORECASE)
_DATE_RANGE_RE = re.compile(r"\b((?:49|5\d|6\d|7\d|8\d|9\d|10\d|11\d|12\d|13\d|14[0-6])\d)\s*[-–/]\s*((?:49|5\d|6\d|7\d|8\d|9\d|10\d|11\d|12\d|13\d|14[0-6])\d)\b")
_GRADE_RE = re.compile(
    r"\b(?:FDC|MS\s*\d*|AU\s*\d*|Choice\s+(?:EF|XF|VF)|Good\s+(?:EF|XF|VF|F)|"
    r"About\s+(?:EF|XF|VF)|Near\s+(?:EF|XF|VF)|[ga]?(?:EF|XF|VF)|Very\s+Fine|"
    r"Extremely\s+Fine|Fine|VG|Good)\b",
    re.IGNORECASE,
)
_DENOM_KEYWORDS = [
    ("Histamenon Nomisma", "Histamenon Nomisma"),
    ("Tetarteron Nomisma", "Tetarteron Nomisma"),
    ("Half Tetarteron", "Half Tetarteron"),
    ("Hyperpyron", "Hyperpyron"),
    ("Aspron Trachy", "Aspron Trachy"),
    ("Half Follis", "Half Follis"),
    ("1/2 Follis", "Half Follis"),
    ("Halbfollis", "Half Follis"),
    ("Dodecanummium", "12 Nummi"),
    ("Decanummium", "10 Nummi"),
    ("Pentanummium", "5 Nummi"),
    ("16 Nummi", "16 Nummi"),
    ("12 Nummi", "12 Nummi"),
    ("Miliaresion", "Miliaresion"),
    ("Hexagram", "Hexagram"),
    ("Stavraton", "Stavraton"),
    ("Basilikon", "Basilikon"),
    ("Tetarteron", "Tetarteron"),
    ("Trachy", "Aspron Trachy"),
    ("Tremissis", "Tremissis"),
    ("Semissis", "Semissis"),
    ("Solidus", "Solidus"),
    ("Follis", "Follis"),
    ("Aspron", "Aspron"),
    ("Assarion", "Assarion"),
    ("Tornese", "Tornese"),
]


def _ci_get(row: dict[str, Any], *keys: str) -> str | None:
    lowered = {
        str(k).strip().lower(): (str(v).strip() if v is not None else "")
        for k, v in row.items()
    }
    for k in keys:
        val = lowered.get(k.lower())
        if val:
            return val
    return None


def parse_price(raw_price: str | None, raw_currency: str | None = None) -> tuple[float | None, str | None, float | None]:
    if not raw_price:
        return None, raw_currency, None
    text = raw_price.strip()
    cur = (raw_currency or "").strip().upper() or None
    if cur is None:
        for sym, code in (("€", "EUR"), ("EUR", "EUR"), ("£", "GBP"), ("GBP", "GBP"), ("CHF", "CHF"), ("$", "USD"), ("USD", "USD")):
            if sym in text.upper():
                cur = code
                break
    cleaned = re.sub(r"[^0-9.,]", "", text)
    if not cleaned:
        return None, cur, None
    # Handle European thousands/decimal like '1.250,00' vs '1,250.00'
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned and len(cleaned.split(",")[-1]) == 2:
        cleaned = cleaned.replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        amt = float(cleaned)
    except ValueError:
        return None, cur, None
    fx = _APPROX_FX_TO_USD.get(cur or "USD")
    usd = round(amt * fx, 2) if fx is not None else None
    return amt, (cur or "USD"), usd


def parse_commercial_row(
    conn: sqlite3.Connection,
    row: dict[str, Any],
    *,
    row_index: int,
    source_id: str,
    sear_index: SearCatalogIndex,
) -> NormalizedCoin:
    """Parse one commercial shop or auction record (CSV/JSONL dict) into a NormalizedCoin."""
    title = _ci_get(row, "title", "headline", "name", "lot_title") or ""
    desc = _ci_get(row, "description", "desc", "text", "lot_description", "notes") or ""
    prose = f"{title} {desc}".strip()

    dealer = (
        _ci_get(row, "auction_house", "house", "dealer", "shop", "seller", "firm", "institution")
        or source_id
    )
    sale_no = _ci_get(row, "sale", "sale_no", "auction", "auction_no")
    lot_no = _ci_get(row, "lot", "lot_no", "lot_number", "sku", "inventory_no", "item_id")
    accession_or_lot = (
        f"{sale_no}#{lot_no}" if sale_no and lot_no else (lot_no or sale_no)
    )

    source_url = _ci_get(row, "url", "link", "source_url", "lot_url")
    raw_id = _ci_get(row, "id", "record_id", "listing_id", "lot_id")
    if not raw_id:
        basis = source_url or f"{dealer}|{accession_or_lot or ''}|{title}|{row_index}"
        raw_id = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    # Dates from structured columns or prose
    date_from = parse_year_int(_ci_get(row, "date_from", "year_start", "from_year", "start_year"))
    date_to = parse_year_int(_ci_get(row, "date_to", "year_end", "to_year", "end_year"))
    if date_from is None:
        dm = _DATE_RANGE_RE.search(prose)
        if dm:
            date_from, date_to = int(dm.group(1)), int(dm.group(2))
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

    # Catalog refs
    ref_raw = _ci_get(row, "reference", "references", "catalog_ref", "sear", "sb", "doc", "mib")
    catalog_refs = extract_catalog_refs([x for x in (ref_raw, prose) if x])

    # Metal & denomination
    metal = normalize_metal(_ci_get(row, "metal", "material"))
    if metal is None or metal == "UNKNOWN":
        # Check title tokens like 'AV Solidus', 'AE Follis', 'Gold', 'Bronze'
        metal = normalize_metal(title)
        if metal == "UNKNOWN":
            metal = None

    denomination = _ci_get(row, "denomination", "nominal", "type")
    if not denomination:
        prose_low = prose.lower()
        for needle, canonical in _DENOM_KEYWORDS:
            if needle.lower() in prose_low:
                denomination = canonical
                break

    # Mint reconciliation
    mint_raw = _ci_get(row, "mint", "mint_name", "city")
    mint_id = None
    mint_certainty = "unattributed"
    for cand in (mint_raw, prose):
        if not cand:
            continue
        mm = resolve_mint(conn, cand, year=mid_year)
        if mm is not None:
            mint_id = mm.mint_id
            mint_certainty = "confirmed" if cand == mint_raw and mm.confidence >= 0.95 else "probable"
            break

    # Ruler reconciliation
    ruler_raw = _ci_get(row, "ruler", "emperor", "authority", "issuer")
    ruler_id = None
    for cand in (ruler_raw, title, desc):
        if not cand:
            continue
        rm = resolve_ruler(conn, cand, year=mid_year)
        if rm is not None:
            ruler_id = rm.ruler_id
            if not ruler_raw:
                ruler_raw = rm.ruler_name
            break

    # Sear (SB) enrichment fallback for incomplete shop listings
    for ref in catalog_refs:
        if ref.catalog != "SB":
            continue
        hit = sear_index.lookup(ref.reference_no)
        if hit is None:
            continue
        if mint_id is None and hit.mint_id:
            mint_id = hit.mint_id
            mint_certainty = "inferred_from_ref"
        if (ruler_id is None or ruler_id == "anonymous_folles") and hit.ruler_id:
            ruler_id = hit.ruler_id
        if metal is None and hit.metal:
            metal = hit.metal
        if denomination is None and hit.denomination:
            denomination = hit.denomination
        if (date_from is None or date_to is None) and hit.date_from and hit.date_to:
            date_from, date_to = hit.date_from, hit.date_to
            date_certainty = "inferred_from_ref"
        break

    # Metrology from structured columns or prose fallback
    weight_g = parse_float_measure(_ci_get(row, "weight", "weight_g", "wt"))
    if weight_g is None and (wm := _WEIGHT_RE.search(prose)):
        weight_g = parse_float_measure(wm.group(1))

    diameter_mm = parse_float_measure(_ci_get(row, "diameter", "diameter_mm", "size", "diam"))
    if diameter_mm is None and (dm := _DIAM_RE.search(prose)):
        diameter_mm = parse_float_measure(dm.group(1))

    die_axis_deg = parse_die_axis_deg(_ci_get(row, "die_axis", "axis"))
    if die_axis_deg is None and (am := _AXIS_RE.search(prose)):
        die_axis_deg = parse_die_axis_deg(am.group(1))

    # Grade & price
    grade = _ci_get(row, "grade", "condition")
    if not grade and (gm := _GRADE_RE.search(prose)):
        grade = gm.group(0).strip()

    price_amt, price_cur, price_usd = parse_price(
        _ci_get(row, "price", "hammer", "hammer_price", "realized", "price_amount", "estimate"),
        _ci_get(row, "currency", "price_currency"),
    )

    # Images
    images: list[NormalizedImage] = []
    if obv_u := _ci_get(row, "obverse_image", "obv_image", "obv_url"):
        images.append(NormalizedImage(side="obv", image_url=obv_u))
    if rev_u := _ci_get(row, "reverse_image", "rev_image", "rev_url"):
        images.append(NormalizedImage(side="rev", image_url=rev_u))
    if img_u := _ci_get(row, "image", "image_url", "img_url", "photo"):
        if not images:
            images.append(NormalizedImage(side="both", image_url=img_u))

    extra = {
        "title": title or None,
        "description": desc or None,
        "sale_no": sale_no,
        "lot_no": lot_no,
    }
    extra = {k: v for k, v in extra.items() if v}

    return NormalizedCoin(
        source_id=source_id,
        source_record_id=str(raw_id),
        source_url=source_url,
        institution_or_dealer=dealer,
        accession_or_lot_no=accession_or_lot,
        sale_date=_ci_get(row, "sale_date", "auction_date", "date_sold", "listed_date"),
        price_amount=price_amt,
        price_currency=price_cur,
        price_usd=price_usd,
        listing_status=_ci_get(row, "status", "listing_status") or "listed",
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
        date_certainty=date_certainty,
        weight_g=weight_g,
        diameter_mm=diameter_mm,
        die_axis_deg=die_axis_deg,
        obverse_desc=_ci_get(row, "obverse", "obverse_desc") or (desc or None),
        reverse_desc=_ci_get(row, "reverse", "reverse_desc"),
        grade=grade,
        extra=extra,
        catalog_refs=catalog_refs,
        images=images,
    )


def import_commercial_file(
    paths: ProjectPaths,
    *,
    input_path: Path,
    source_id: str = "commercial_import",
    source_type: str = "auction",
) -> SyncStats:
    """Incrementally import a commercial shop/auction CSV or JSONL export."""
    sear_index = SearCatalogIndex(paths.curated_dir)

    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        coins_conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, name, source_type, notes)
            VALUES (?, ?, ?, 'Imported commercial/auction dataset')
            """,
            (source_id, source_id.replace("_", " ").title(), source_type),
        )
        run_id = start_ingestion_run(coins_conn, source_id)
        stats = SyncStats(run_id=run_id, source_id=source_id)
        status = "completed"
        error_msg: str | None = None

        try:
            rows_iter: list[dict[str, Any]] = []
            if input_path.suffix.lower() in (".jsonl", ".ndjson"):
                for line in input_path.read_text(encoding="utf-8-sig").splitlines():
                    if line.strip():
                        rows_iter.append(json.loads(line))
            elif input_path.suffix.lower() == ".json":
                loaded = json.loads(input_path.read_text(encoding="utf-8-sig"))
                rows_iter = loaded if isinstance(loaded, list) else loaded.get("records", [])
            else:
                with input_path.open("r", encoding="utf-8-sig", newline="") as fh:
                    rows_iter = list(csv.DictReader(fh))

            for idx, row in enumerate(rows_iter, start=1):
                try:
                    coin = parse_commercial_row(
                        coins_conn,
                        row,
                        row_index=idx,
                        source_id=source_id,
                        sear_index=sear_index,
                    )
                    raw_bytes = json.dumps(
                        row, sort_keys=True, ensure_ascii=False, default=str
                    ).encode("utf-8")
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

            stats.cursor_end = input_path.name
        except Exception as exc:
            status = "failed"
            error_msg = str(exc)
        finally:
            finish_ingestion_run(coins_conn, stats, status=status, error_message=error_msg)
            coins_conn.commit()
            raw_conn.commit()

    return stats
