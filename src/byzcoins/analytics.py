"""Phase 4 statistical engine: aoristic minting-volume shares, stratification, and bootstrap CIs.

Computes estimated minting share (%) over time from deduplicated `specimen_clusters`,
stratified by source class (`all`, `archaeological`, `museum`, `commercial`) and metal
(`ALL`, `AV`, `AR`, `AE`, `EL_BI`), with both physical-coin weighting (honoring FLAME
hoard counts) and unweighted sighting/group mode, plus bootstrap 95% confidence intervals.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db

MIN_YEAR = 498
MAX_YEAR = 1461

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


def build_analytics_bundle(paths: ProjectPaths) -> dict[str, Any]:
    """Precompute multi-stratum aoristic series, era benchmarks, and sample specimens per mint."""
    with open_db(paths.coins_db) as conn:
        specimens = load_deduplicated_specimens(conn)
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
        "sample_specimens": dict(sample_specimens),
    }
