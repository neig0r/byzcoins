"""Phase 4 statistical engine: aoristic minting-volume shares, stratification, and bootstrap CIs.

Computes estimated minting share (%) over time from deduplicated `specimen_clusters`,
stratified by source class (`all`, `archaeological`, `museum`, `commercial`) and metal
(`ALL`, `AV`, `AR`, `AE`, `EL_BI`), with both physical-coin weighting (honoring FLAME
hoard counts) and unweighted sighting/group mode, plus bootstrap 95% confidence intervals.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db

MIN_YEAR = 498
MAX_YEAR = 1461

METROLOGY_CLASSES: list[dict[str, str]] = [
    {"id": "ae_follis", "label": "Bronze Follis (40 Nummi)", "metal": "AE", "unit": "Bronze standard"},
    {"id": "av_standard", "label": "Gold Standard (Solidus / Histamenon / Hyperpyron)", "metal": "AV", "unit": "Full gold unit"},
    {"id": "ar_silver", "label": "Silver (Hexagram / Miliaresion / Stavraton / Asper)", "metal": "AR", "unit": "Silver coinage"},
    {"id": "el_bi_trachy", "label": "Electrum & Billon Aspron Trachy", "metal": "EL_BI", "unit": "Concave trachy"},
    {"id": "av_fractional", "label": "Gold Fractional (Semissis & Tremissis)", "metal": "AV", "unit": "Fractional gold"},
    {"id": "ae_small", "label": "Bronze Fractional & Tetarteron", "metal": "AE", "unit": "Small bronze"},
]

METROLOGY_REFORMS: list[dict[str, Any]] = [
    {"year": 498, "label": "Anastasian Follis", "classes": ["ae_follis", "ae_small"], "desc": "Anastasius I introduces large 40-nummi copper follis (~9g, later ~18g)."},
    {"year": 538, "label": "Justinian Heavy Follis", "classes": ["ae_follis"], "desc": "Justinian I raises follis weight to ~21–22g with regnal-year dating."},
    {"year": 615, "label": "Heraclian Hexagram", "classes": ["ar_silver"], "desc": "Heraclius introduces the ~6.8g silver hexagram to finance the Persian war."},
    {"year": 642, "label": "Constans II Light Follis", "classes": ["ae_follis"], "desc": "Post-Arab-conquest collapse of copper weight down to ~3–4g."},
    {"year": 720, "label": "Leo III Miliaresion", "classes": ["ar_silver"], "desc": "Leo III introduces the broad, thin ~2.2–2.9g silver miliaresion."},
    {"year": 970, "label": "Anonymous Folles", "classes": ["ae_follis"], "desc": "John I & Basil II strike heavy Class A2 copper folles (~14–18g)."},
    {"year": 1042, "label": "11th-c. Gold Debasement", "classes": ["av_standard"], "desc": "Progressive purity debasement of the histamenon from Constantine IX to Nikephoros III."},
    {"year": 1092, "label": "Alexios I Hyperpyron Reform", "classes": ["av_standard", "el_bi_trachy", "ae_follis", "ae_small"], "desc": "Alexios I replaces the debased histamenon with the hyperpyron, electrum/billon aspron trachy, and copper tetarteron."},
    {"year": 1367, "label": "John V Stavraton", "classes": ["ar_silver", "av_standard"], "desc": "End of Byzantine gold coinage; heavy silver stavraton becomes the main high-value coin."},
]

METROLOGY_STANDARDS: dict[str, list[dict[str, Any]]] = {
    "av_standard": [
        {"g": 4.54, "label": "4.54g Solidus (1/72 Roman lb)", "primary": True},
        {"g": 4.30, "label": "4.30g Hyperpyron target", "primary": False},
    ],
    "ae_follis": [
        {"g": 21.8, "label": "21.8g Justinian 538 CE (1/15 lb)", "primary": False},
        {"g": 18.2, "label": "18.2g Anastasius 512 CE (1/18 lb)", "primary": True},
    ],
    "ar_silver": [
        {"g": 6.82, "label": "6.82g Hexagram (6 scruples)", "primary": False},
        {"g": 2.27, "label": "2.27g Miliaresion (1/144 lb)", "primary": True},
    ],
    "el_bi_trachy": [
        {"g": 4.30, "label": "4.30g Komnenian trachy target", "primary": True},
    ],
    "av_fractional": [
        {"g": 2.27, "label": "2.27g Semissis (1/2 solidus)", "primary": False},
        {"g": 1.51, "label": "1.51g Tremissis (1/3 solidus)", "primary": True},
    ],
    "ae_small": [
        {"g": 4.00, "label": "4.00g Tetarteron / small AE norm", "primary": True},
    ],
}

SOURCE_CLASS_MAP: dict[str, str] = {
    "hoard": "archaeological",
    "excavation": "archaeological",
    "museum": "museum",
    "auction": "commercial",
    "retail": "commercial",
    "reference": "commercial",
}

METAL_GROUPS: dict[str, set[str]] = {
    "ALL": {"AV", "AR", "AE", "EL", "BI", "PB", "UNKNOWN"},
    "AV": {"AV"},
    "AE": {"AE"},
    "AR": {"AR"},
    "EL_BI": {"EL", "BI"},
}

BENCHMARK_ERAS: list[tuple[str, int, int, str]] = [
    ("Justinianic Expansion", 527, 565, "Peak multi-mint network (Constantinople, Antioch, Nicomedia, Thessalonica, Carthage, Rome, Alexandria)."),
    ("Heraclian Crisis & War", 610, 641, "Eastern mint closures (628/629), emergency mints (Seleucia, Isaura, Cyprus), loss of Levant/Egypt."),
    ("7th-c. Contraction", 642, 700, "Constantinople, Carthage, Ravenna, Rome, and rising Syracuse after eastern provincial losses."),
    ("Middle Byzantine Monopoly", 878, 1080, "Constantinople dominance after fall of Syracuse (878), with Cherson regional copper."),
    ("Komnenian & Late Fragmentation", 1081, 1453, "Revival of Thessalonica, post-1204 Nicaea/Magnesia & Trebizond, Palaiologan silver stavrata."),
]


@dataclass
class ClusterSpecimen:
    coin_id: int
    cluster_id: str
    source_id: str
    source_class: str
    mint_id: str  # canonical mint_id or 'unattributed'
    metal: str
    date_from: int
    date_to: int
    physical_count: int
    ruler_name: str | None = None
    denomination: str | None = None
    weight_g: float | None = None
    source_record_id: str = ""
    source_url: str | None = None


def load_deduplicated_specimens(conn: sqlite3.Connection) -> list[ClusterSpecimen]:
    """Load one canonical coin per physical specimen_cluster with valid Byzantine-overlapping dates."""
    rows = conn.execute(
        """
        SELECT
            c.coin_id,
            COALESCE(c.cluster_id, 'singleton:' || c.coin_id) AS cluster_id,
            c.source_id,
            s.source_type,
            COALESCE(c.mint_id, 'unattributed') AS mint_id,
            COALESCE(c.metal, 'UNKNOWN') AS metal,
            c.date_from,
            c.date_to,
            COALESCE(CAST(json_extract(c.extra_json, '$.group_coin_count') AS INTEGER), 1) AS physical_count,
            COALESCE(e.name, c.ruler_raw) AS ruler_name,
            c.denomination,
            c.weight_g,
            c.source_record_id,
            c.source_url
        FROM coin_records c
        JOIN sources s ON s.source_id = c.source_id
        LEFT JOIN specimen_clusters cl ON cl.cluster_id = c.cluster_id
        LEFT JOIN emperors e ON e.ruler_id = c.ruler_id
        WHERE (cl.canonical_coin_id IS NULL OR cl.canonical_coin_id = c.coin_id)
          AND c.date_from IS NOT NULL
          AND c.date_to IS NOT NULL
          AND c.date_to >= ?
          AND c.date_from <= ?
        """,
        (MIN_YEAR, MAX_YEAR),
    ).fetchall()

    out: list[ClusterSpecimen] = []
    for r in rows:
        d_from = max(MIN_YEAR, int(r["date_from"]))
        d_to = min(MAX_YEAR, int(r["date_to"]))
        if d_from > d_to:
            continue
        # Guard against implausibly wide >250y vague spans distorting short bins
        if d_to - d_from > 250:
            continue
        pcount = max(1, int(r["physical_count"] or 1))
        out.append(
            ClusterSpecimen(
                coin_id=int(r["coin_id"]),
                cluster_id=str(r["cluster_id"]),
                source_id=str(r["source_id"]),
                source_class=SOURCE_CLASS_MAP.get(str(r["source_type"]), "museum"),
                mint_id=str(r["mint_id"]),
                metal=str(r["metal"]),
                date_from=d_from,
                date_to=d_to,
                physical_count=pcount,
                ruler_name=r["ruler_name"],
                denomination=r["denomination"],
                weight_g=r["weight_g"],
                source_record_id=str(r["source_record_id"]),
                source_url=r["source_url"],
            )
        )
    return out


def compute_aoristic_series(
    specimens: list[ClusterSpecimen],
    *,
    source_class: str = "all",
    metal_group: str = "ALL",
    bin_size: int = 10,
    use_physical_count: bool = True,
    include_unattributed: bool = True,
    bootstrap_reps: int = 120,
    rng_seed: int = 42,
) -> dict[str, Any]:
    """Compute aoristic mint volumes, normalized % shares, sample sizes, and bootstrap 95% CIs."""
    allowed_metals = METAL_GROUPS.get(metal_group, METAL_GROUPS["ALL"])

    filtered: list[ClusterSpecimen] = []
    for sp in specimens:
        if source_class != "all" and sp.source_class != source_class:
            continue
        if metal_group != "ALL" and sp.metal not in allowed_metals:
            continue
        if not include_unattributed and sp.mint_id == "unattributed":
            continue
        filtered.append(sp)

    # Build bins covering [MIN_YEAR, MAX_YEAR]
    bin_starts = list(range(MIN_YEAR, MAX_YEAR + 1, bin_size))
    n_bins = len(bin_starts)

    # Map mints present in this stratum
    mint_totals: dict[str, float] = defaultdict(float)
    # Per-bin sparse specimen contributions for exact counts and fast bootstrap
    bin_contrib_records: list[list[tuple[str, float]]] = [[] for _ in range(n_bins)]
    bin_cluster_counts = [0] * n_bins
    bin_physical_totals = [0.0] * n_bins

    for sp in filtered:
        span_len = float(sp.date_to - sp.date_from + 1)
        qty = float(sp.physical_count) if use_physical_count else 1.0
        per_year = qty / span_len

        first_b = max(0, (sp.date_from - MIN_YEAR) // bin_size)
        last_b = min(n_bins - 1, (sp.date_to - MIN_YEAR) // bin_size)

        for b_idx in range(first_b, last_b + 1):
            b_start = bin_starts[b_idx]
            b_end = min(MAX_YEAR, b_start + bin_size - 1)
            ov_start = max(sp.date_from, b_start)
            ov_end = min(sp.date_to, b_end)
            if ov_start <= ov_end:
                w = per_year * (ov_end - ov_start + 1)
                bin_contrib_records[b_idx].append((sp.mint_id, w))
                bin_cluster_counts[b_idx] += 1
                bin_physical_totals[b_idx] += w
                mint_totals[sp.mint_id] += w

    # Order mints by total volume descending
    ranked_mints = sorted(mint_totals.keys(), key=lambda m: mint_totals[m], reverse=True)
    rng = np.random.default_rng(rng_seed)

    bins_out: list[dict[str, Any]] = []
    for b_idx, b_start in enumerate(bin_starts):
        b_end = min(MAX_YEAR, b_start + bin_size - 1)
        b_years = b_end - b_start + 1
        contribs = bin_contrib_records[b_idx]
        total_w = bin_physical_totals[b_idx]

        mint_weights: dict[str, float] = defaultdict(float)
        for mid, w in contribs:
            mint_weights[mid] += w

        shares: dict[str, float] = {}
        densities: dict[str, float] = {}
        ci95: dict[str, list[float]] = {}

        if total_w > 0:
            for mid, w in mint_weights.items():
                shares[mid] = round(100.0 * w / total_w, 2)
                densities[mid] = round(w / b_years, 3)

            # Vectorized bootstrap 95% CI across contributing clusters in this bin (top 6 mints)
            if bootstrap_reps > 0 and len(contribs) >= 5:
                top_bin_mints = sorted(
                    mint_weights.keys(), key=lambda m: mint_weights[m], reverse=True
                )[:6]
                mint_to_col = {m: i for i, m in enumerate(top_bin_mints)}
                n_c = len(contribs)
                w_arr = np.array([w for _, w in contribs], dtype=np.float64)
                m_idx = np.array(
                    [mint_to_col.get(m, -1) for m, _ in contribs], dtype=np.int32
                )
                sample_idx = rng.integers(0, n_c, size=(bootstrap_reps, n_c))
                sampled_w = w_arr[sample_idx]  # (R, n_c)
                sampled_tot = sampled_w.sum(axis=1)  # (R,)
                valid = sampled_tot > 0
                for m_name, col in mint_to_col.items():
                    mask = m_idx[sample_idx] == col
                    m_sum = np.where(mask, sampled_w, 0.0).sum(axis=1)
                    pct = np.where(valid, 100.0 * m_sum / np.where(valid, sampled_tot, 1.0), 0.0)
                    lo, hi = np.percentile(pct, [2.5, 97.5])
                    ci95[m_name] = [round(float(lo), 1), round(float(hi), 1)]

        bins_out.append(
            {
                "start": b_start,
                "end": b_end,
                "n_clusters": bin_cluster_counts[b_idx],
                "aoristic_total": round(total_w, 2),
                "coins_per_year": round(total_w / b_years, 3),
                "shares": shares,
                "densities": densities,
                "ci95": ci95,
            }
        )

    return {
        "source_class": source_class,
        "metal_group": metal_group,
        "bin_size": bin_size,
        "use_physical_count": use_physical_count,
        "include_unattributed": include_unattributed,
        "total_clusters": len(filtered),
        "total_physical_coins": sum(sp.physical_count for sp in filtered),
        "ranked_mints": ranked_mints,
        "mint_totals": {m: round(v, 2) for m, v in sorted(mint_totals.items(), key=lambda kv: -kv[1])},
        "bins": bins_out,
    }


def compute_era_benchmarks(
    specimens: list[ClusterSpecimen],
    *,
    metal_group: str = "ALL",
    use_physical_count: bool = True,
) -> list[dict[str, Any]]:
    """Compute top-mint shares per historical benchmark era across all source classes."""
    allowed_metals = METAL_GROUPS.get(metal_group, METAL_GROUPS["ALL"])
    out: list[dict[str, Any]] = []

    for era_name, e_start, e_end, desc in BENCHMARK_ERAS:
        by_class: dict[str, dict[str, Any]] = {}
        for s_class in ("all", "archaeological", "museum", "commercial"):
            mint_w: dict[str, float] = defaultdict(float)
            n_clusters = 0
            total_w = 0.0
            for sp in specimens:
                if s_class != "all" and sp.source_class != s_class:
                    continue
                if metal_group != "ALL" and sp.metal not in allowed_metals:
                    continue
                ov_s = max(sp.date_from, e_start)
                ov_e = min(sp.date_to, e_end)
                if ov_s > ov_e:
                    continue
                qty = float(sp.physical_count) if use_physical_count else 1.0
                w = qty * (ov_e - ov_s + 1) / float(sp.date_to - sp.date_from + 1)
                mint_w[sp.mint_id] += w
                total_w += w
                n_clusters += 1

            top_shares = []
            if total_w > 0:
                for mid, w in sorted(mint_w.items(), key=lambda kv: -kv[1])[:6]:
                    top_shares.append(
                        {"mint_id": mid, "share_pct": round(100.0 * w / total_w, 1), "aoristic_n": round(w, 1)}
                    )
            by_class[s_class] = {
                "n_clusters": n_clusters,
                "aoristic_total": round(total_w, 1),
                "top_mints": top_shares,
            }

        out.append(
            {
                "era": era_name,
                "start_year": e_start,
                "end_year": e_end,
                "description": desc,
                "by_source_class": by_class,
            }
        )
    return out


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 points."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _metal_bucket(metal: str | None) -> str:
    m = (metal or "UNKNOWN").upper()
    if m in ("AV", "AE", "AR"):
        return m
    if m in ("EL", "BI"):
        return "EL_BI"
    return "OTHER"


def _clean_findspot_label(raw: str | None) -> str:
    if not raw:
        return ""
    text = " ".join(str(raw).split()).strip(" ,;:-")
    # Shorten overly long verbose excavation descriptors while keeping site/city name
    if len(text) > 42:
        text = text[:41].rsplit(" ", 1)[0] + "…"
    return text


def compute_circulation_flows(
    conn: sqlite3.Connection,
    *,
    grid_deg: float = 1.0,
    max_cells: int = 380,
) -> dict[str, Any]:
    """Compute geocoded findspot clusters, mint->findspot circulation edges, and reach stats.

    Groups geocoded dated archaeological/museum finds onto a `grid_deg` spatial grid
    (preserving weighted centroids and dominant site names) and aggregates flows by
    `(mint_id, cell_idx, bin50, metal_bucket)` so the interactive dashboard can filter
    flows by era, metal, and selected mint dynamically on the client.
    """
    mint_coords: dict[str, tuple[float, float]] = {}
    for r in conn.execute(
        "SELECT mint_id, latitude, longitude FROM mints WHERE latitude IS NOT NULL AND longitude IS NOT NULL"
    ).fetchall():
        mint_coords[str(r["mint_id"])] = (float(r["latitude"]), float(r["longitude"]))

    rows = conn.execute(
        """
        SELECT
            COALESCE(c.mint_id, 'unattributed') AS mint_id,
            COALESCE(c.metal, 'UNKNOWN') AS metal,
            c.date_from,
            c.date_to,
            c.findspot_lat,
            c.findspot_lon,
            c.findspot_name,
            COALESCE(CAST(json_extract(c.extra_json, '$.group_coin_count') AS INTEGER), 1) AS physical_count
        FROM coin_records c
        LEFT JOIN specimen_clusters cl ON cl.cluster_id = c.cluster_id
        WHERE (cl.canonical_coin_id IS NULL OR cl.canonical_coin_id = c.coin_id)
          AND c.findspot_lat IS NOT NULL
          AND c.findspot_lon IS NOT NULL
          AND c.date_from IS NOT NULL
          AND c.date_to IS NOT NULL
          AND c.date_to >= ?
          AND c.date_from <= ?
        """,
        (MIN_YEAR, MAX_YEAR),
    ).fetchall()

    # Accumulate spatial grid cells & exact mint-level reach distances
    cell_stats: dict[tuple[float, float], dict[str, Any]] = {}
    raw_edges: dict[tuple[str, tuple[float, float], int, str], list[int]] = defaultdict(lambda: [0, 0])
    mint_dist_weighted: dict[str, list[tuple[float, int]]] = defaultdict(list)

    total_groups = 0
    total_phys = 0
    total_attrib_phys = 0

    for r in rows:
        d_from = max(MIN_YEAR, int(r["date_from"]))
        d_to = min(MAX_YEAR, int(r["date_to"]))
        if d_from > d_to or (d_to - d_from) > 250:
            continue
        lat = float(r["findspot_lat"])
        lon = float(r["findspot_lon"])
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue

        qty = max(1, int(r["physical_count"] or 1))
        mid = str(r["mint_id"])
        mb = _metal_bucket(r["metal"])
        mid_year = (d_from + d_to) // 2
        bin50 = max(500, min(1450, (mid_year // 50) * 50))

        g_lat = round(round(lat / grid_deg) * grid_deg, 2)
        g_lon = round(round(lon / grid_deg) * grid_deg, 2)
        ckey = (g_lat, g_lon)

        st = cell_stats.get(ckey)
        if st is None:
            st = {"lat_sum": 0.0, "lon_sum": 0.0, "phys": 0, "groups": 0, "names": Counter()}
            cell_stats[ckey] = st
        st["lat_sum"] += lat * qty
        st["lon_sum"] += lon * qty
        st["phys"] += qty
        st["groups"] += 1
        lbl = _clean_findspot_label(r["findspot_name"])
        if lbl:
            st["names"][lbl] += qty

        edge = raw_edges[(mid, ckey, bin50, mb)]
        edge[0] += qty
        edge[1] += 1

        total_groups += 1
        total_phys += qty
        if mid != "unattributed" and mid in mint_coords:
            total_attrib_phys += qty
            mlat, mlon = mint_coords[mid]
            dist = haversine_km(mlat, mlon, lat, lon)
            mint_dist_weighted[mid].append((dist, qty))

    # Rank cells by total physical coins and keep top `max_cells`
    ranked_ckeys = sorted(cell_stats.keys(), key=lambda k: cell_stats[k]["phys"], reverse=True)[:max_cells]
    ckey_to_idx = {ck: i for i, ck in enumerate(ranked_ckeys)}

    cells_out: list[dict[str, Any]] = []
    for ck in ranked_ckeys:
        st = cell_stats[ck]
        c_lat = round(st["lat_sum"] / st["phys"], 2)
        c_lon = round(st["lon_sum"] / st["phys"], 2)
        top_name = st["names"].most_common(1)[0][0] if st["names"] else f"{c_lat:.1f}°N, {c_lon:.1f}°E"
        cells_out.append(
            {
                "label": top_name,
                "lat": c_lat,
                "lon": c_lon,
                "phys": int(st["phys"]),
                "groups": int(st["groups"]),
            }
        )

    edges_out: list[dict[str, Any]] = []
    for (mid, ck, bin50, mb), (phys, groups) in raw_edges.items():
        c_idx = ckey_to_idx.get(ck)
        if c_idx is None:
            continue
        edges_out.append(
            {
                "mint_id": mid,
                "cell_idx": c_idx,
                "bin50": bin50,
                "metal": mb,
                "phys": phys,
                "groups": groups,
            }
        )
    edges_out.sort(key=lambda e: e["phys"], reverse=True)

    # Weighted distance summary per attributed mint
    mint_reach: dict[str, dict[str, Any]] = {}
    for mid, pairs in mint_dist_weighted.items():
        pairs.sort(key=lambda x: x[0])
        tot_q = sum(q for _, q in pairs)
        if tot_q <= 0:
            continue
        local_q = sum(q for d, q in pairs if d <= 250.0)
        med_km = 0.0
        p90_km = 0.0
        cum = 0
        got_med = False
        for d, q in pairs:
            cum += q
            if not got_med and cum >= 0.5 * tot_q:
                med_km = d
                got_med = True
            if cum >= 0.9 * tot_q:
                p90_km = d
                break
        mint_reach[mid] = {
            "coins": tot_q,
            "median_km": round(med_km, 0),
            "p90_km": round(p90_km, 0),
            "max_km": round(pairs[-1][0], 0),
            "local_pct_250km": round(100.0 * local_q / tot_q, 1),
        }

    return {
        "summary": {
            "total_geocoded_groups": total_groups,
            "total_geocoded_physical": total_phys,
            "total_attributed_physical": total_attrib_phys,
            "total_cells": len(cells_out),
            "total_edges": len(edges_out),
            "grid_deg": grid_deg,
        },
        "cells": cells_out,
        "edges": edges_out,
        "mint_reach": mint_reach,
    }


def classify_metrology_class(metal: str | None, denomination: str | None, weight_g: float) -> str | None:
    """Map a weighed coin into one of the six canonical Byzantine metrology series."""
    m = (metal or "").upper()
    d = (denomination or "").lower().strip()

    if m == "AV":
        if "tremissis" in d or "semissis" in d or weight_g < 2.5:
            return "av_fractional"
        if (
            any(k in d for k in ("solidus", "histamenon", "hyperpyron", "nomisma", "tetarteron"))
            or (not d and weight_g >= 2.8)
        ):
            return "av_standard"
        return "av_standard" if weight_g >= 2.8 else "av_fractional"

    if m == "AR":
        return "ar_silver"

    if m in ("EL", "BI"):
        return "el_bi_trachy"

    if m == "AE":
        if "trachy" in d:
            return "el_bi_trachy"
        if any(k in d for k in ("1/2", "half", "20 nummi", "12 nummi", "10 nummi", "5 nummi", "tetarteron", "nummus", "pentanummium", "decanummium")):
            return "ae_small"
        if any(k in d for k in ("follis", "40 nummi", "anonymous")):
            return "ae_follis"
        return "ae_follis" if weight_g >= 5.5 else "ae_small"

    return None


def compute_metrology_series(
    conn: sqlite3.Connection,
    *,
    bin_size: int = 20,
    max_date_span: int = 100,
) -> dict[str, Any]:
    """Compute time-binned median + IQR weight (g) & diameter (mm), per-mint overlays, and ruler scorecards."""
    rows = conn.execute(
        """
        SELECT
            COALESCE(c.mint_id, 'unattributed') AS mint_id,
            COALESCE(c.metal, 'UNKNOWN') AS metal,
            c.denomination,
            c.date_from,
            c.date_to,
            c.weight_g,
            c.diameter_mm,
            c.ruler_id,
            COALESCE(e.name, c.ruler_raw) AS ruler_name,
            e.reign_start,
            e.reign_end
        FROM coin_records c
        LEFT JOIN specimen_clusters cl ON cl.cluster_id = c.cluster_id
        LEFT JOIN emperors e ON e.ruler_id = c.ruler_id
        WHERE (cl.canonical_coin_id IS NULL OR cl.canonical_coin_id = c.coin_id)
          AND c.weight_g IS NOT NULL
          AND c.weight_g >= 0.1
          AND c.weight_g <= 40.0
          AND c.date_from IS NOT NULL
          AND c.date_to IS NOT NULL
          AND c.date_to >= ?
          AND c.date_from <= ?
        """,
        (MIN_YEAR, MAX_YEAR),
    ).fetchall()

    # Bin starts aligned to MIN_YEAR=498 so 538 CE (Justinian heavy follis) is an exact bin boundary
    bin_starts = list(range(MIN_YEAR, MAX_YEAR + 1, bin_size))
    n_bins = len(bin_starts)

    buckets: dict[str, list[dict[str, Any]]] = {
        cls["id"]: [
            {"w": [], "d": [], "rulers": Counter(), "denoms": Counter()}
            for _ in range(n_bins)
        ]
        for cls in METROLOGY_CLASSES
    }
    # Per-mint bins: mint_buckets[cid][mint_id][b_idx] = {"w": [], "d": []}
    mint_buckets: dict[str, dict[str, dict[int, dict[str, list[float]]]]] = {
        cls["id"]: defaultdict(lambda: defaultdict(lambda: {"w": [], "d": []}))
        for cls in METROLOGY_CLASSES
    }
    mint_counts: dict[str, Counter[str]] = {cls["id"]: Counter() for cls in METROLOGY_CLASSES}

    # Per-ruler scorecard accumulators: ruler_buckets[cid][ruler_id]
    ruler_buckets: dict[str, dict[str, dict[str, Any]]] = {
        cls["id"]: {} for cls in METROLOGY_CLASSES
    }

    class_all_w: dict[str, list[float]] = defaultdict(list)
    class_all_d: dict[str, list[float]] = defaultdict(list)
    total_weighed = 0

    for r in rows:
        d_from = max(MIN_YEAR, int(r["date_from"]))
        d_to = min(MAX_YEAR, int(r["date_to"]))
        if d_from > d_to or (d_to - d_from) > max_date_span:
            continue
        w = float(r["weight_g"])
        cls_id = classify_metrology_class(r["metal"], r["denomination"], w)
        if cls_id is None:
            continue

        mid_yr = (d_from + d_to) // 2
        b_idx = max(0, min(n_bins - 1, (mid_yr - MIN_YEAR) // bin_size))
        slot = buckets[cls_id][b_idx]
        slot["w"].append(w)
        class_all_w[cls_id].append(w)
        total_weighed += 1

        diam = r["diameter_mm"]
        dv: float | None = None
        if diam is not None:
            cand = float(diam)
            if 5.0 <= cand <= 50.0:
                dv = cand
                slot["d"].append(dv)
                class_all_d[cls_id].append(dv)

        if r["ruler_name"]:
            slot["rulers"][str(r["ruler_name"])] += 1
        if r["denomination"]:
            slot["denoms"][str(r["denomination"]).strip()] += 1

        # Per-mint accumulator (named mints only)
        mid = str(r["mint_id"])
        if mid != "unattributed":
            mint_counts[cls_id][mid] += 1
            mslot = mint_buckets[cls_id][mid][b_idx]
            mslot["w"].append(w)
            if dv is not None:
                mslot["d"].append(dv)

        # Per-ruler accumulator (canonical rulers only)
        rid = r["ruler_id"]
        if rid:
            rkey = str(rid)
            rslot = ruler_buckets[cls_id].get(rkey)
            if rslot is None:
                rs = int(r["reign_start"]) if r["reign_start"] is not None else d_from
                re_ = int(r["reign_end"]) if r["reign_end"] is not None else d_to
                rslot = {
                    "ruler_id": rkey,
                    "name": str(r["ruler_name"] or rkey),
                    "start": max(MIN_YEAR, rs),
                    "end": min(MAX_YEAR, re_),
                    "w": [],
                    "d": [],
                    "denoms": Counter(),
                }
                ruler_buckets[cls_id][rkey] = rslot
            rslot["w"].append(w)
            if dv is not None:
                rslot["d"].append(dv)
            if r["denomination"]:
                rslot["denoms"][str(r["denomination"]).strip()] += 1

    series_out: dict[str, list[dict[str, Any]]] = {}
    mint_series_out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    by_ruler_out: dict[str, list[dict[str, Any]]] = {}
    classes_meta: list[dict[str, Any]] = []

    for cls in METROLOGY_CLASSES:
        cid = cls["id"]
        bins_out: list[dict[str, Any]] = []
        for b_idx, b_start in enumerate(bin_starts):
            slot = buckets[cid][b_idx]
            ws = slot["w"]
            if not ws:
                continue
            w_arr = np.array(ws, dtype=np.float64)
            w_p25, w_med, w_p75 = np.percentile(w_arr, [25, 50, 75])

            ds = slot["d"]
            if ds:
                d_arr = np.array(ds, dtype=np.float64)
                d_p25, d_med, d_p75 = np.percentile(d_arr, [25, 50, 75])
                d_fields = {
                    "d_n": len(ds),
                    "d_med": round(float(d_med), 1),
                    "d_p25": round(float(d_p25), 1),
                    "d_p75": round(float(d_p75), 1),
                }
            else:
                d_fields = {"d_n": 0, "d_med": None, "d_p25": None, "d_p75": None}

            bins_out.append(
                {
                    "start": b_start,
                    "end": min(MAX_YEAR, b_start + bin_size - 1),
                    "n": len(ws),
                    "w_med": round(float(w_med), 2),
                    "w_p25": round(float(w_p25), 2),
                    "w_p75": round(float(w_p75), 2),
                    **d_fields,
                    "top_ruler": slot["rulers"].most_common(1)[0][0] if slot["rulers"] else "—",
                    "top_denom": slot["denoms"].most_common(1)[0][0] if slot["denoms"] else cls["unit"],
                }
            )
        series_out[cid] = bins_out

        # Per-mint compact series for top mints with meaningful weighed sample sizes
        min_mint_n = 10 if len(class_all_w[cid]) >= 50 else 1
        m_out: dict[str, list[dict[str, Any]]] = {}
        for mid, tot_m in mint_counts[cid].most_common(14):
            if tot_m < min_mint_n:
                continue
            mbins: list[dict[str, Any]] = []
            for b_idx in sorted(mint_buckets[cid][mid].keys()):
                mslot = mint_buckets[cid][mid][b_idx]
                mws = mslot["w"]
                if not mws:
                    continue
                mds = mslot["d"]
                b_start = bin_starts[b_idx]
                mbins.append(
                    {
                        "start": b_start,
                        "end": min(MAX_YEAR, b_start + bin_size - 1),
                        "n": len(mws),
                        "w_med": round(float(np.median(mws)), 2),
                        "d_n": len(mds),
                        "d_med": round(float(np.median(mds)), 1) if mds else None,
                    }
                )
            if mbins:
                m_out[mid] = mbins
        mint_series_out[cid] = m_out

        # Ruler-level debasement scorecard (vs primary theoretical standard or class median)
        all_w = class_all_w[cid]
        all_d = class_all_d[cid]
        class_med_g = float(np.median(all_w)) if all_w else None
        stds = METROLOGY_STANDARDS.get(cid, [])
        ref_g = next((s["g"] for s in stds if s.get("primary")), None) or class_med_g

        min_ruler_n = 5 if len(all_w) >= 80 else 1
        r_list: list[dict[str, Any]] = []
        for rslot in ruler_buckets[cid].values():
            rws = rslot["w"]
            if len(rws) < min_ruler_n:
                continue
            rp25, rmed, rp75 = np.percentile(np.array(rws, dtype=np.float64), [25, 50, 75])
            rds = rslot["d"]
            delta_pct = round(100.0 * (float(rmed) - ref_g) / ref_g, 1) if ref_g and ref_g > 0 else 0.0
            r_list.append(
                {
                    "ruler_id": rslot["ruler_id"],
                    "name": rslot["name"],
                    "start": rslot["start"],
                    "end": rslot["end"],
                    "n": len(rws),
                    "w_med": round(float(rmed), 2),
                    "w_p25": round(float(rp25), 2),
                    "w_p75": round(float(rp75), 2),
                    "d_n": len(rds),
                    "d_med": round(float(np.median(rds)), 1) if rds else None,
                    "delta_pct": delta_pct,
                    "top_denom": rslot["denoms"].most_common(1)[0][0] if rslot["denoms"] else cls["unit"],
                }
            )
        r_list.sort(key=lambda x: (x["start"], -x["n"]))
        by_ruler_out[cid] = r_list

        classes_meta.append(
            {
                **cls,
                "n_weighed": len(all_w),
                "median_g": round(class_med_g, 2) if class_med_g is not None else None,
                "median_mm": round(float(np.median(all_d)), 1) if all_d else None,
                "ref_g": ref_g,
            }
        )

    return {
        "bin_size": bin_size,
        "total_weighed": total_weighed,
        "classes": classes_meta,
        "series": series_out,
        "mint_series": mint_series_out,
        "by_ruler": by_ruler_out,
        "standards": METROLOGY_STANDARDS,
        "reforms": METROLOGY_REFORMS,
    }


def build_analytics_bundle(paths: ProjectPaths) -> dict[str, Any]:
    """Precompute multi-stratum aoristic series, era benchmarks, circulation flows, metrology, and samples."""
    with open_db(paths.coins_db) as conn:
        specimens = load_deduplicated_specimens(conn)
        circulation = compute_circulation_flows(conn)
        metrology = compute_metrology_series(conn)
        mint_name_map = {
            r["mint_id"]: r["name"]
            for r in conn.execute("SELECT mint_id, name FROM mints").fetchall()
        }
        mint_name_map["unattributed"] = "Unattributed / Uncertain"

        # Fetch top representative detailed specimens per mint (for the interactive Specimen Drawer)
        sample_specimens: dict[str, list[dict[str, Any]]] = defaultdict(list)
        sample_rows = conn.execute(
            """
            SELECT c.coin_id, COALESCE(c.mint_id, 'unattributed') AS mint_id,
                   c.source_id, s.source_type, c.source_record_id, c.source_url,
                   c.institution_or_dealer, COALESCE(e.name, c.ruler_raw) AS ruler,
                   c.metal, c.denomination, c.date_from, c.date_to,
                   c.weight_g, c.diameter_mm, c.price_usd, c.grade, c.findspot_name,
                   COALESCE(CAST(json_extract(c.extra_json, '$.group_coin_count') AS INTEGER), 1) AS qty,
                   (SELECT group_concat(r.catalog || ' ' || r.reference_no, '; ')
                    FROM coin_catalog_refs r WHERE r.coin_id = c.coin_id) AS refs
            FROM coin_records c
            JOIN sources s ON s.source_id = c.source_id
            LEFT JOIN emperors e ON e.ruler_id = c.ruler_id
            WHERE c.date_from IS NOT NULL
            ORDER BY
                CASE s.source_type WHEN 'museum' THEN 0 WHEN 'auction' THEN 1 WHEN 'reference' THEN 2 ELSE 3 END,
                (c.weight_g IS NOT NULL) DESC,
                (refs IS NOT NULL) DESC,
                qty DESC
            """
        ).fetchall()

        for r in sample_rows:
            mid = str(r["mint_id"])
            if len(sample_specimens[mid]) >= 8:
                continue
            sample_specimens[mid].append(
                {
                    "source_id": r["source_id"],
                    "source_type": r["source_type"],
                    "record_id": r["source_record_id"],
                    "url": r["source_url"],
                    "ruler": r["ruler"] or "—",
                    "metal": r["metal"] or "—",
                    "denomination": r["denomination"] or "—",
                    "dates": f"{r['date_from']}–{r['date_to']}" if r["date_to"] else str(r["date_from"]),
                    "weight_g": round(float(r["weight_g"]), 2) if r["weight_g"] is not None else None,
                    "price_usd": round(float(r["price_usd"]), 0) if r["price_usd"] is not None else None,
                    "findspot": r["findspot_name"],
                    "qty": int(r["qty"] or 1),
                    "refs": r["refs"] or "",
                }
            )

    # Precompute compact matrices across source_class x metal x weighting (10-year bins + 25-year bins)
    series_matrix: dict[str, Any] = {}
    for s_class in ("all", "archaeological", "museum", "commercial"):
        for metal in ("ALL", "AV", "AE", "AR", "EL_BI"):
            for phys in (True, False):
                key = f"{s_class}|{metal}|{'phys' if phys else 'rec'}|10"
                # Run bootstrap CIs on the primary 10-year 'ALL'/'AV'/'AE' views for speed
                reps = 120 if (metal in ("ALL", "AV", "AE") and phys) else 0
                series_matrix[key] = compute_aoristic_series(
                    specimens,
                    source_class=s_class,
                    metal_group=metal,
                    bin_size=10,
                    use_physical_count=phys,
                    include_unattributed=True,
                    bootstrap_reps=reps,
                )

    benchmarks_all = compute_era_benchmarks(specimens, metal_group="ALL", use_physical_count=True)
    benchmarks_av = compute_era_benchmarks(specimens, metal_group="AV", use_physical_count=True)
    benchmarks_ae = compute_era_benchmarks(specimens, metal_group="AE", use_physical_count=True)

    source_summary: dict[str, dict[str, int]] = defaultdict(lambda: {"clusters": 0, "physical": 0})
    for sp in specimens:
        source_summary[sp.source_class]["clusters"] += 1
        source_summary[sp.source_class]["physical"] += sp.physical_count

    return {
        "mint_names": mint_name_map,
        "corpus_summary": {
            "total_dated_clusters": len(specimens),
            "total_dated_physical_coins": sum(sp.physical_count for sp in specimens),
            "by_source_class": dict(source_summary),
        },
        "series": series_matrix,
        "benchmarks": {
            "ALL": benchmarks_all,
            "AV": benchmarks_av,
            "AE": benchmarks_ae,
        },
        "circulation": circulation,
        "metrology": metrology,
        "sample_specimens": dict(sample_specimens),
    }
