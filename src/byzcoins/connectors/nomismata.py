"""NOMISMATA Zenodo CC-BY-4.0 dataset importer (University of Trieste).

Streams the official frozen Zenodo release (`DOI: 10.5281/zenodo.17989014`,
Callegher & Donato 2025, CC-BY-4.0) directly from its ZIP archive without unpacking
the 1.4 GB JSON file, joins geocoded findspots (`99.8%` lat/lon coverage) and mint
chronologies, aggregates coins by `(findspot, mint, ruler, metal, denomination,
date_from, date_to)` with exact `group_coin_count` (matching FLAME's physical-coin
weighting model), and applies built-in overlap guards against FLAME (`< 750 CE`),
Thompson 1954 (*Agora II*, kept with modern DOC IV mints), and Evans 2018 (*Sardis M13*).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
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
)
from byzcoins.reconcile import resolve_mint, resolve_ruler

SOURCE_ID = "nomismata"
ZENODO_DOI = "10.5281/zenodo.17989014"
ZENODO_URL = "https://zenodo.org/records/17989014"

_YEAR_RE = re.compile(r"\b(\d{3,4})\b")
_LEADING_SORT_KEY_RE = re.compile(r"^(?:[A-Z]_)?\d{3,4}\s+")
_TRAILING_DATES_RE = re.compile(r"\s*\(?\s*\d{3,4}(?:/\d{1,4})?\s*[-–]\s*(?:\d{1,4}(?:/\d{1,4})?|\?)\s*\)?.*$")
_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_TRAILING_TAG_RE = re.compile(
    r"\s+\b(?:byzantine|latin|nicaean|thessalonican|first reign|second reign|post-reform)\b.*$",
    re.IGNORECASE,
)


def clean_nomismata_mint(raw_mint: str | None) -> str | None:
    """Normalize NOMISMATA mint labels like 'Constantinople (Byzantine)' -> 'Constantinople'."""
    if not raw_mint:
        return None
    s = " ".join(raw_mint.replace("\xa0", " ").split()).strip()
    low = s.lower()
    if not s or "unknown mint" in low or "uncertain" in low:
        return None
    cleaned = _TRAILING_PAREN_RE.sub("", s).strip()
    if "/" in cleaned:
        cleaned = cleaned.split("/", 1)[0].strip()
    return cleaned or None


def clean_nomismata_authority(raw_auth: str | None) -> str | None:
    """Clean NOMISMATA issuing-authority strings like 'A_1143 Manuel I Comnenus 1143 - 1180 Byzantine'."""
    if not raw_auth:
        return None
    s = " ".join(raw_auth.replace("\xa0", " ").split()).strip()
    if not s or "unknown" in s.lower() or s.startswith("B_9999"):
        return None
    # Handle Anonymous Folles classes cleanly before stripping dates
    if "anonymous foll" in s.lower():
        return "Anonymous Folles"
    if "latin emperor" in s.lower() or "latin imitative" in s.lower():
        return "Latin Rulers of Constantinople"
    # Multi-ruler strings separated by comma (e.g. '976 Basil II ..., A_1025 Constantine VIII ...')
    # Only split when the second chunk starts with a sort key or capital ruler name after a date
    if re.search(r"Byzantine\s*,", s, re.IGNORECASE):
        s = re.split(r"Byzantine\s*,", s, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    s = _LEADING_SORT_KEY_RE.sub("", s).strip()
    s = _TRAILING_DATES_RE.sub("", s).strip()
    s = _TRAILING_TAG_RE.sub("", s).strip()
    s = re.sub(r"\([^)]*\)", "", s).strip(" ,;-")
    return s or None


def _parse_year(val: str | None) -> int | None:
    if not val:
        return None
    m = _YEAR_RE.search(val)
    if not m:
        return None
    y = int(m.group(1))
    return y if 300 <= y <= 1500 else None


def _is_included_kind(kind: str, auth: str, *, include_bulgarian_imitative: bool) -> bool:
    kl = (kind or "").strip().lower()
    if "bulgarian" in kl:
        return include_bulgarian_imitative
    if any(k in kl for k in ("byzant", "latin", "nicaea", "thessalon", "trebizond")):
        return True
    if not kl and "byzant" in (auth or "").lower():
        return True
    return False


_MIDDLE_BYZ_MONOPOLY_RULERS: set[str] = {
    "leo_vi",
    "alexander",
    "constantine_vii",
    "romanos_i",
    "romanos_ii",
    "nikephoros_ii",
    "john_i_tzimiskes",
    "basil_ii",
    "constantine_viii",
    "romanos_iii",
    "michael_iv",
    "michael_v",
    "constantine_ix",
    "theodora",
    "michael_vi",
    "isaac_i",
    "constantine_x",
    "romanos_iv",
    "michael_vii",
    "nikephoros_iii",
}

_PRE886_MILIARESION_RULERS: set[str] = {
    "leo_iii",
    "constantine_v",
    "leo_iv",
    "constantine_vi",
    "irene",
    "nikephoros_i",
    "michael_i",
    "leo_v",
    "michael_ii",
    "theophilos",
    "michael_iii",
    "basil_i",
}

_KOMNENIAN_ANGELOI_TRACHY_RULERS: set[str] = {
    "manuel_i",
    "andronikos_i",
    "isaac_ii",
    "alexios_iii",
}

_ANGELOI_PRECIOUS_RULERS: set[str] = {
    "andronikos_i",
    "isaac_ii",
    "alexios_iii",
}

_THESSALONICA_EMPIRE_RULERS: set[str] = {
    "theodore_komnenos_doukas",
    "manuel_komnenos_doukas",
    "john_komnenos_doukas",
}

_PALAIOLOGAN_GOLD_RULERS: set[str] = {
    "michael_viii",
    "andronikos_ii",
    "andronikos_iii",
}

_CHERSON_GUARD_AREAS: set[str] = {"crimea", "ukraine", "russia"}
_ITALY_GUARD_AREAS: set[str] = {"italy", "sicily", "malta"}


def infer_nomismata_mint(
    *,
    ruler_id: str | None,
    metal: str | None,
    denomination: str | None,
    date_from: int | None = None,
    date_to: int | None = None,
    area: str | None = None,
    findspot_name: str | None = None,
) -> tuple[str | None, str, str | None]:
    """Recover canonical mint_id for NOMISMATA 'Unknown mint()' rows using DOC III/IV/V exclusivity.

    Only applies where standard numismatic scholarship (Grierson DOC III, Hendy DOC IV,
    Grierson DOC V) assigns the `(ruler, metal, denomination)` exclusively to one mint.
    Genuinely multi-mint coinages (e.g., Manuel I tetartera/half-tetartera, Alexios I,
    John II, large-module Latin imitations) are intentionally left unattributed.

    Returns `(mint_id, mint_certainty, rule_name)`.
    """
    if not ruler_id:
        return None, "unknown", None

    m = (metal or "").upper()
    d = (denomination or "").lower().strip()
    area_low = (area or "").lower().strip()
    fs_low = (findspot_name or "").lower()

    is_trachy = any(k in d for k in ("trachy", "stamenon", "scyphate"))
    is_tetarteron = "tetarteron" in d
    is_cherson_zone = area_low in _CHERSON_GUARD_AREAS or "cherson" in fs_low
    is_italy_zone = area_low in _ITALY_GUARD_AREAS or "syracuse" in fs_low or "reggio" in fs_low

    # 1. Anonymous Folles Classes A-N (DOC III.2 -> Constantinople)
    if ruler_id == "anonymous_folles":
        return "constantinople", "probable", "doc3_anonymous_folles_constantinople"

    # 2. Komnenian & Angeloi Billon/AE Aspron Trachy (Manuel I, Andronikos I, Isaac II, Alexios III)
    # DOC IV (Hendy 1999) attributes all regular billon trachea of these reigns exclusively to Constantinople.
    if ruler_id in _KOMNENIAN_ANGELOI_TRACHY_RULERS and is_trachy and not is_tetarteron and m in ("BI", "AE", ""):
        return "constantinople", "probable", "doc4_komnenian_angeloi_billon_trachy_constantinople"

    # 3. Andronikos I, Isaac II, Alexios III Gold & Electrum (DOC IV -> Constantinople only)
    if ruler_id in _ANGELOI_PRECIOUS_RULERS and (
        m in ("AV", "EL") or any(k in d for k in ("hyperpyron", "solidus", "gold", "electrum"))
    ):
        return "constantinople", "probable", "doc4_angeloi_precious_constantinople"

    # 4. Latin Imitative Small Module Trachea (Hendy 1969 / DOC IV Types A-G -> Constantinople)
    if ruler_id == "latin_rulers" and "small module" in d:
        return "constantinople", "probable", "doc4_latin_small_module_constantinople"

    # 5. Middle Byzantine Imperial Monopoly (886-1081 CE, post-Syracuse / pre-Alexios I)
    if ruler_id in _MIDDLE_BYZ_MONOPOLY_RULERS:
        if m in ("AV", "EL", "AR") or any(
            k in d for k in ("solidus", "histamenon", "miliaresion", "gold", "silver", "nomisma")
        ):
            return "constantinople", "probable", "doc3_middle_byz_precious_monopoly"
        if m == "AE" or "follis" in d or d == "ae":
            # Exclude Crimean/Black Sea steppes (Cherson cast AE) and Southern Italy (rare Reggio AE)
            if not is_cherson_zone and not is_italy_zone:
                return "constantinople", "probable", "doc3_middle_byz_ae_monopoly"

    # 6. Pre-886 Single-Mint Silver Miliaresia & Basil I Non-Sicilian Folles (DOC III)
    if ruler_id in _PRE886_MILIARESION_RULERS and (m == "AR" or "miliaresion" in d):
        return "constantinople", "probable", "doc3_miliaresion_constantinople"
    if ruler_id == "basil_i" and (m == "AE" or "follis" in d) and not is_cherson_zone and not is_italy_zone:
        return "constantinople", "probable", "doc3_basil_i_follis_constantinople"

    # 7. Post-1204 Successor States & Palaiologan Single-Mint Coinages (DOC IV & V)
    if ruler_id == "theodore_i_laskaris" and (m in ("AV", "EL", "AR") or any(k in d for k in ("hyperpyron", "silver", "electrum"))):
        return "magnesia", "probable", "doc4_nicaea_precious_magnesia"
    if ruler_id == "john_iii_vatatzes" and (m == "AV" or "hyperpyron" in d or is_tetarteron):
        return "magnesia", "probable", "doc4_nicaea_john_iii_magnesia"
    if ruler_id == "theodore_ii_laskaris" and (m in ("AV", "AR") or is_tetarteron):
        return "magnesia", "probable", "doc4_nicaea_theodore_ii_magnesia"
    if ruler_id in _THESSALONICA_EMPIRE_RULERS:
        return "thessalonica", "probable", "doc4_empire_thessalonica"
    if ruler_id == "michael_ii_epiros":
        return "arta", "probable", "doc4_despotate_epiros_arta"
    if ruler_id.endswith("_trebizond"):
        return "trebizond", "probable", "doc4_empire_trebizond"
    if ruler_id in _PALAIOLOGAN_GOLD_RULERS and (m == "AV" or "hyperpyron" in d or "gold" in d):
        # Guard against pre-1261 Nicaean gold of Michael VIII (1258-1261)
        if ruler_id != "michael_viii" or (date_from is not None and date_from >= 1261):
            return "constantinople", "probable", "doc5_palaiologan_gold_constantinople"
    if ruler_id == "manuel_ii" and any(k in d for k in ("tournesion", "stavraton", "half-stavraton", "follaro")):
        return "constantinople", "probable", "doc5_palaiologan_manuel_ii_constantinople"

    return None, "unknown", None


def _infer_authority_group(kind: str, ruler_id: str | None, mint_id: str | None) -> str:
    kl = (kind or "").lower()
    if "latin" in kl or ruler_id == "latin_rulers":
        return "latin_imitative"
    if "nicaea" in kl or "thessalon" in kl or "trebizond" in kl:
        return "successor_state"
    if ruler_id and (
        ruler_id.endswith("_trebizond")
        or ruler_id.endswith("_epiros")
        or ruler_id
        in {
            "theodore_i_laskaris",
            "john_iii_vatatzes",
            "theodore_ii_laskaris",
            "john_iv_laskaris",
            "theodore_komnenos_doukas",
            "manuel_komnenos_doukas",
            "john_komnenos_doukas",
        }
    ):
        return "successor_state"
    if mint_id in {"trebizond", "nicaea", "magnesia", "arta"}:
        return "successor_state"
    return "imperial"


def _ensure_nomismata_source(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT INTO sources (source_id, name, source_type, base_url, license, notes)
        VALUES (?, ?, 'excavation', ?, ?, ?)
        ON CONFLICT(source_id) DO UPDATE SET
            name = excluded.name,
            source_type = 'excavation',
            base_url = excluded.base_url,
            license = excluded.license,
            notes = excluded.notes
        """,
        (
            SOURCE_ID,
            "NOMISMATA Byzantine Coin Finds Database (UniTS / Zenodo 17989014)",
            ZENODO_URL,
            "CC-BY-4.0 (Callegher & Donato 2025, DOI: 10.5281/zenodo.17989014)",
            "Geo- and chrono-referenced archaeological Byzantine coin finds (498–1453 CE); post-750 CE slice ingested with FLAME/Agora/Sardis overlap guards.",
        ),
    )


@dataclass
class _GroupAccumulator:
    findspot_id: str
    findspot_name: str
    kind_of_findspot: str | None
    lat: float | None
    lon: float | None
    area: str | None
    macroarea: str | None
    mint_raw: str | None
    auth_raw: str | None
    kind_of_coinage: str
    metal_raw: str | None
    denomination: str | None
    date_from: int
    date_to: int
    count: int = 0
    sample_coin_ids: list[str] = field(default_factory=list)
    citations: set[str] = field(default_factory=set)
    refs: set[str] = field(default_factory=set)
    weights: list[float] = field(default_factory=list)
    diameters: list[float] = field(default_factory=list)


def _find_zip_member(zf: zipfile.ZipFile, suffix: str) -> str:
    for name in zf.namelist():
        if name.endswith(suffix):
            return name
    raise FileNotFoundError(f"Expected CSV member ending in '{suffix}' inside Zenodo archive")


def import_nomismata_zenodo(
    paths: ProjectPaths,
    *,
    zip_path: Path,
    min_year: int = 750,
    max_year: int = 1465,
    exclude_thompson_agora: bool = True,
    exclude_evans_sardis: bool = True,
    include_bulgarian_imitative: bool = False,
) -> SyncStats:
    """Import grouped archaeological Byzantine coin finds from a NOMISMATA Zenodo ZIP archive."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        # 1. Load city coordinates (GeoJSON [lon, lat] -> (lat, lon))
        city_coords: dict[str, tuple[float, float]] = {}
        with zf.open(_find_zip_member(zf, "located_sub_objects_57.csv")) as raw:
            for r in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
                geom = (r.get("[Located] Geometry") or "").strip()
                if geom.startswith("{"):
                    try:
                        coords = json.loads(geom).get("coordinates")
                        if coords and len(coords) == 2:
                            city_coords[r["Object ID"]] = (float(coords[1]), float(coords[0]))
                    except Exception:
                        pass

        # 2. Load findspots metadata + join coordinates
        find_meta: dict[str, tuple[str, str | None, float | None, float | None, str | None, str | None]] = {}
        with zf.open(_find_zip_member(zf, "find_objects_13226.csv")) as raw:
            for r in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
                fid = r["Object ID"]
                fname = (r.get("Name") or r.get("Findspot Name") or "").strip()
                fkind = (r.get("Kind of findspot") or "").strip() or None
                loc_id = (r.get("Findspot Location - Object ID") or "").strip()
                lat, lon = city_coords.get(loc_id, (None, None))
                area = (r.get("Area") or "").strip() or None
                macro = (r.get("Macroarea") or "").strip() or None
                find_meta[fid] = (fname, fkind, lat, lon, area, macro)

        # 3. Load coin mint date ranges
        coin_dates: dict[str, tuple[int | None, int | None]] = {}
        with zf.open(_find_zip_member(zf, "mint_sub_objects_16089.csv")) as raw:
            for r in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
                oid = r["Object ID"]
                if oid not in coin_dates:
                    y1 = _parse_year(r.get("[Mint] Date Start"))
                    y2 = _parse_year(r.get("[Mint] Date End"))
                    coin_dates[oid] = (y1, y2)

        # 4. Stream coin_objects_13216.csv and aggregate into clean groups
        groups: dict[tuple[Any, ...], _GroupAccumulator] = {}
        raw_coins_scanned = 0
        raw_coins_included = 0
        raw_coins_skipped_overlap = 0

        with zf.open(_find_zip_member(zf, "coin_objects_13216.csv")) as raw:
            for r in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
                raw_coins_scanned += 1
                kind = (r.get("Kind of Coinage") or "").strip()
                auth_raw = (r.get("Issuing authority") or "").strip()
                if not _is_included_kind(kind, auth_raw, include_bulgarian_imitative=include_bulgarian_imitative):
                    continue

                oid = r["Object ID"]
                y1, y2 = coin_dates.get(oid, (None, None))
                if y1 is None and auth_raw:
                    ys = [int(x) for x in _YEAR_RE.findall(auth_raw) if 300 <= int(x) <= 1500]
                    if len(ys) >= 2:
                        y1, y2 = ys[-2], ys[-1]
                    elif len(ys) == 1:
                        y1 = y2 = ys[0]
                if y1 is not None and y2 is None:
                    y2 = y1
                if y1 is None or y2 is None:
                    continue
                if y1 > y2:
                    y1, y2 = y2, y1
                # Guard obvious upstream typos (e.g., 1323-130) or out-of-range dates
                if y2 < min_year or y1 > max_year:
                    continue

                citation = (r.get("Source Full Citation") or "").strip()
                cit_low = citation.lower()
                if exclude_thompson_agora and "thompson" in cit_low and "athenian agora" in cit_low:
                    raw_coins_skipped_overlap += 1
                    continue
                if exclude_evans_sardis and "derose evans" in cit_low and "sardis" in cit_low:
                    raw_coins_skipped_overlap += 1
                    continue

                raw_coins_included += 1
                fid = (r.get("Findspot Name - Object ID") or "").strip() or "unknown_find"
                f_info = find_meta.get(fid)
                if f_info:
                    fname, fkind, lat, lon, area, macro = f_info
                else:
                    fname = (r.get("Findspot Name") or "").strip() or "Unknown findspot"
                    fkind = None
                    lat = lon = None
                    area = (r.get("Area") or "").strip() or None
                    macro = (r.get("Macroarea") or "").strip() or None

                mint_raw = (r.get("Mint") or "").strip() or None
                metal_raw = (r.get("Metal") or "").strip() or None
                denom = (
                    (r.get("Alternative denomin.") or "").strip()
                    or (r.get("Source denomination") or "").strip()
                    or None
                )

                gkey = (fid, mint_raw or "", auth_raw, kind, metal_raw or "", denom or "", y1, y2)
                acc = groups.get(gkey)
                if acc is None:
                    acc = _GroupAccumulator(
                        findspot_id=fid,
                        findspot_name=fname,
                        kind_of_findspot=fkind,
                        lat=lat,
                        lon=lon,
                        area=area,
                        macroarea=macro,
                        mint_raw=mint_raw,
                        auth_raw=auth_raw or None,
                        kind_of_coinage=kind,
                        metal_raw=metal_raw,
                        denomination=denom,
                        date_from=y1,
                        date_to=y2,
                    )
                    groups[gkey] = acc

                acc.count += 1
                if len(acc.sample_coin_ids) < 5:
                    acc.sample_coin_ids.append(oid)
                if citation and len(acc.citations) < 3:
                    acc.citations.add(citation[:240])
                ref = (r.get("Reference") or "").strip()
                if ref and len(acc.refs) < 5:
                    acc.refs.add(ref[:120])
                w = parse_float_measure(r.get("Weight"))
                if w is not None and 0.05 <= w <= 80.0 and len(acc.weights) < 25:
                    acc.weights.append(w)
                d = parse_float_measure(r.get("Diameter"))
                if d is not None and 4.0 <= d <= 60.0 and len(acc.diameters) < 25:
                    acc.diameters.append(d)

    # 5. Reconcile & upsert all groups into SQLite + raw archive
    with open_db(paths.coins_db) as coins_conn, open_db(paths.raw_archive_db) as raw_conn:
        _ensure_nomismata_source(coins_conn)
        run_id = start_ingestion_run(coins_conn, SOURCE_ID)
        stats = SyncStats(run_id=run_id, source_id=SOURCE_ID)
        err_msgs: list[str] = []

        # Cache mint & ruler lookups in memory for speed across ~6,500 groups
        mint_cache: dict[tuple[str, int], tuple[str | None, str]] = {}
        ruler_cache: dict[tuple[str, int], str | None] = {}

        try:
            for gkey, acc in groups.items():
                stats.records_fetched += 1
                try:
                    mid_year = (acc.date_from + acc.date_to) // 2

                    cleaned_mint = clean_nomismata_mint(acc.mint_raw)
                    mint_id: str | None = None
                    mint_certainty = "unknown"
                    if cleaned_mint:
                        mc_key = (cleaned_mint, mid_year)
                        if mc_key not in mint_cache:
                            mm = resolve_mint(coins_conn, cleaned_mint, year=mid_year)
                            if mm is not None:
                                mint_cache[mc_key] = (
                                    mm.mint_id,
                                    "confirmed" if mm.confidence >= 0.95 else "probable",
                                )
                            else:
                                mint_cache[mc_key] = (None, "unknown")
                        mint_id, mint_certainty = mint_cache[mc_key]

                    cleaned_auth = clean_nomismata_authority(acc.auth_raw)
                    ruler_id: str | None = None
                    if cleaned_auth:
                        rc_key = (cleaned_auth, mid_year)
                        if rc_key not in ruler_cache:
                            rm = resolve_ruler(coins_conn, cleaned_auth, year=mid_year)
                            ruler_cache[rc_key] = rm.ruler_id if rm is not None else None
                        ruler_id = ruler_cache[rc_key]

                    metal = normalize_metal(acc.metal_raw)
                    if metal is None and acc.denomination:
                        dl = acc.denomination.lower()
                        if any(k in dl for k in ("follis", "numm", "tetarteron", "copper", "bronze")):
                            metal = "AE"
                        elif any(k in dl for k in ("solidus", "hyperpyron", "histamenon", "tremissis", "semissis")):
                            metal = "AV"
                        elif any(k in dl for k in ("miliaresion", "stavraton", "basilikon", "asper", "silver")):
                            metal = "AR"
                        elif "trachy" in dl or "stamenon" in dl or "billon" in dl:
                            metal = "BI"

                    inferred_rule: str | None = None
                    if mint_id is None:
                        mint_id, mint_certainty, inferred_rule = infer_nomismata_mint(
                            ruler_id=ruler_id,
                            metal=metal,
                            denomination=acc.denomination,
                            date_from=acc.date_from,
                            date_to=acc.date_to,
                            area=acc.area,
                            findspot_name=acc.findspot_name,
                        )

                    sig = "|".join(str(x) for x in gkey)
                    rec_id = f"z17989014:{acc.findspot_id}:{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:10]}"

                    avg_w = round(sum(acc.weights) / len(acc.weights), 3) if acc.weights else None
                    avg_d = round(sum(acc.diameters) / len(acc.diameters), 2) if acc.diameters else None
                    cat_refs = extract_catalog_refs(sorted(acc.refs)) if acc.refs else []

                    extra: dict[str, Any] = {
                        "group_coin_count": acc.count,
                        "zenodo_doi": ZENODO_DOI,
                        "nomismata_find_id": acc.findspot_id,
                        "nomismata_sample_coin_ids": acc.sample_coin_ids,
                        "kind_of_findspot": acc.kind_of_findspot,
                        "kind_of_coinage": acc.kind_of_coinage,
                        "area": acc.area,
                        "macroarea": acc.macroarea,
                        "bibliography": "; ".join(sorted(acc.citations)) if acc.citations else None,
                        "mint_inferred_rule": inferred_rule,
                    }
                    extra = {k: v for k, v in extra.items() if v is not None and v != ""}

                    coin = NormalizedCoin(
                        source_id=SOURCE_ID,
                        source_record_id=rec_id,
                        source_url=f"https://byzantinefind.units.it/viewer.p/83/3852/object/13226-{acc.findspot_id}"
                        if acc.findspot_id.isdigit()
                        else ZENODO_URL,
                        institution_or_dealer="NOMISMATA (University of Trieste, Zenodo 17989014)",
                        accession_or_lot_no=rec_id,
                        mint_id=mint_id,
                        mint_raw=acc.mint_raw,
                        mint_certainty=mint_certainty,
                        ruler_id=ruler_id,
                        ruler_raw=cleaned_auth or acc.auth_raw,
                        authority_group=_infer_authority_group(acc.kind_of_coinage, ruler_id, mint_id),
                        denomination=acc.denomination,
                        metal=metal,
                        date_from=acc.date_from,
                        date_to=acc.date_to,
                        date_certainty="exact_year" if acc.date_from == acc.date_to else "reign",
                        weight_g=avg_w,
                        diameter_mm=avg_d,
                        findspot_name=acc.findspot_name,
                        findspot_lat=acc.lat,
                        findspot_lon=acc.lon,
                        hoard_id=acc.findspot_id if (acc.kind_of_findspot or "").lower() == "hoard" else None,
                        extra=extra,
                        catalog_refs=cat_refs,
                    )

                    raw_payload = {
                        "doi": ZENODO_DOI,
                        "findspot_id": acc.findspot_id,
                        "findspot_name": acc.findspot_name,
                        "mint_raw": acc.mint_raw,
                        "auth_raw": acc.auth_raw,
                        "kind_of_coinage": acc.kind_of_coinage,
                        "metal_raw": acc.metal_raw,
                        "denomination": acc.denomination,
                        "date_from": acc.date_from,
                        "date_to": acc.date_to,
                        "group_coin_count": acc.count,
                        "sample_coin_ids": acc.sample_coin_ids,
                        "citations": sorted(acc.citations),
                    }
                    raw_bytes = json.dumps(raw_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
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
                        err_msgs.append(f"find={acc.findspot_id}: {exc}")

            stats.cursor_end = (
                f"doi:{ZENODO_DOI}|scanned={raw_coins_scanned}|included={raw_coins_included}"
                f"|skipped_overlap={raw_coins_skipped_overlap}|groups={len(groups)}"
            )
            coins_conn.commit()
            raw_conn.commit()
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


def reparse_nomismata_mints(paths: ProjectPaths) -> dict[str, Any]:
    """Offline pass recovering canonical mints for NOMISMATA 'Unknown mint()' rows in SQLite.

    Preserves `mint_raw` verbatim, sets `mint_certainty='probable'`, and audit-logs the exact
    DOC III/IV/V attribution rule in `extra_json.mint_inferred_rule`.
    """
    reparsed_groups = 0
    recovered_phys = 0
    by_rule_phys: dict[str, int] = defaultdict(int)
    by_mint_phys: dict[str, int] = defaultdict(int)
    errors = 0

    with open_db(paths.coins_db) as conn:
        rows = conn.execute(
            """
            SELECT coin_id, ruler_id, metal, denomination, date_from, date_to,
                   findspot_name, extra_json, authority_group
            FROM coin_records
            WHERE source_id = ? AND mint_id IS NULL
            """,
            (SOURCE_ID,),
        ).fetchall()

        for r in rows:
            try:
                extra = json.loads(r["extra_json"]) if r["extra_json"] else {}
                mint_id, cert, rule = infer_nomismata_mint(
                    ruler_id=r["ruler_id"],
                    metal=r["metal"],
                    denomination=r["denomination"],
                    date_from=r["date_from"],
                    date_to=r["date_to"],
                    area=extra.get("area"),
                    findspot_name=r["findspot_name"],
                )
                if not mint_id or not rule:
                    continue
                extra["mint_inferred_rule"] = rule
                auth_grp = _infer_authority_group(
                    str(extra.get("kind_of_coinage") or ""),
                    r["ruler_id"],
                    mint_id,
                )
                conn.execute(
                    """
                    UPDATE coin_records
                    SET mint_id = ?, mint_certainty = ?, authority_group = ?, extra_json = ?
                    WHERE coin_id = ?
                    """,
                    (
                        mint_id,
                        cert,
                        auth_grp,
                        json.dumps(extra, ensure_ascii=False),
                        r["coin_id"],
                    ),
                )
                qty = max(1, int(extra.get("group_coin_count") or 1))
                reparsed_groups += 1
                recovered_phys += qty
                by_rule_phys[rule] += qty
                by_mint_phys[mint_id] += qty
            except Exception:
                errors += 1
        conn.commit()

    return {
        "reparsed": reparsed_groups,
        "recovered_physical": recovered_phys,
        "by_rule_physical": dict(sorted(by_rule_phys.items(), key=lambda kv: -kv[1])),
        "by_mint_physical": dict(sorted(by_mint_phys.items(), key=lambda kv: -kv[1])),
        "errors": errors,
    }
