"""3-Tier cross-source and commercial resale deduplication engine.

Preserves every sighting/sale row in `coin_records` while grouping duplicate sightings of
the same physical coin under a shared `specimen_clusters.cluster_id` so Phase 4 volume
estimation counts each physical specimen once.

Tiers:
  1. `accession_exact` (conf 1.00): identical source_url or (institution, accession_no) across sources.
  2. `lot_exact`       (conf 0.98): identical normalized auction (house, sale, lot) or identical image SHA-256.
  3. `metrology_phash` (conf 0.85–0.96): same (mint_id, ruler_id, metal), tight weight (±0.06g)
                                         & diameter (±0.6mm), and visual pHash Hamming distance <= 8.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.images import phash_distance

_SOURCE_TYPE_PRIORITY = {
    "museum": 0,
    "excavation": 1,
    "hoard": 2,
    "reference": 3,
    "auction": 4,
    "retail": 5,
}


class _UnionFind:
    def __init__(self, items: list[int]) -> None:
        self.parent = {x: x for x in items}
        self.reason: dict[int, tuple[str, float]] = {}

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int, method: str, conf: float) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if ra > rb:
            ra, rb = rb, ra
        self.parent[rb] = ra
        # Keep the highest-confidence reason attached to the cluster root
        prev = self.reason.get(ra)
        if prev is None or conf > prev[1]:
            self.reason[ra] = (method, conf)
        return True


@dataclass
class DedupeSummary:
    total_coins: int = 0
    total_clusters: int = 0
    merged_clusters: int = 0
    duplicate_records_linked: int = 0
    merges_by_method: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    sample_clusters: list[dict[str, Any]] = field(default_factory=list)


def _norm_key(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def run_deduplication(
    paths: ProjectPaths,
    *,
    weight_tol_g: float = 0.06,
    diameter_tol_mm: float = 0.6,
    phash_max_dist: int = 8,
    dry_run: bool = False,
) -> DedupeSummary:
    """Run deterministic 3-tier deduplication across coin_records and update specimen_clusters."""
    summary = DedupeSummary()

    with open_db(paths.coins_db) as conn:
        coins = conn.execute(
            """
            SELECT c.coin_id, c.source_id, s.source_type, c.source_record_id, c.source_url,
                   c.institution_or_dealer, c.accession_or_lot_no,
                   c.mint_id, c.ruler_id, c.metal, c.denomination,
                   c.weight_g, c.diameter_mm, c.date_from, c.date_to
            FROM coin_records c
            JOIN sources s ON s.source_id = c.source_id
            ORDER BY c.coin_id ASC
            """
        ).fetchall()

        if not coins:
            return summary

        summary.total_coins = len(coins)
        coin_by_id = {int(c["coin_id"]): c for c in coins}
        uf = _UnionFind(list(coin_by_id.keys()))

        # Load image SHA-256 and pHashes per coin
        img_rows = conn.execute(
            "SELECT coin_id, side, image_sha256, phash FROM coin_images"
        ).fetchall()
        shas_to_coins: dict[str, list[int]] = defaultdict(list)
        phashes_by_coin: dict[int, list[str]] = defaultdict(list)
        for ir in img_rows:
            cid = int(ir["coin_id"])
            if ir["image_sha256"]:
                shas_to_coins[str(ir["image_sha256"])].append(cid)
            if ir["phash"]:
                phashes_by_coin[cid].append(str(ir["phash"]))

        # --- Tier 1: Exact source_url or exact museum (institution, accession_no) ---
        url_buckets: dict[str, list[int]] = defaultdict(list)
        acc_buckets: dict[tuple[str, str], list[int]] = defaultdict(list)
        for c in coins:
            cid = int(c["coin_id"])
            if c["source_url"]:
                url_norm = str(c["source_url"]).strip().lower().rstrip("/")
                url_buckets[url_norm].append(cid)
            if c["source_type"] == "museum" and c["accession_or_lot_no"]:
                inst_k = _norm_key(c["institution_or_dealer"])
                acc_k = _norm_key(c["accession_or_lot_no"])
                if inst_k and acc_k:
                    acc_buckets[(inst_k, acc_k)].append(cid)

        for bucket in list(url_buckets.values()):
            if len(bucket) < 2:
                continue
            # Only merge identical URLs when they originate from distinct sources (avoiding shared index pages within one source)
            distinct_sources = {coin_by_id[cid]["source_id"] for cid in bucket}
            if len(distinct_sources) < 2:
                continue
            head = bucket[0]
            for other in bucket[1:]:
                if uf.union(head, other, "accession_exact", 1.0):
                    summary.merges_by_method["accession_exact"] += 1

        for bucket in list(acc_buckets.values()):
            if len(bucket) < 2:
                continue
            head = bucket[0]
            for other in bucket[1:]:
                if uf.union(head, other, "accession_exact", 1.0):
                    summary.merges_by_method["accession_exact"] += 1

        # --- Tier 2: Exact auction lot (dealer, lot_no) or identical image SHA-256 ---
        lot_buckets: dict[tuple[str, str], list[int]] = defaultdict(list)
        for c in coins:
            cid = int(c["coin_id"])
            if c["source_type"] in ("auction", "retail", "reference") and c["accession_or_lot_no"]:
                dealer_k = _norm_key(c["institution_or_dealer"])
                lot_k = _norm_key(c["accession_or_lot_no"])
                if dealer_k and lot_k:
                    lot_buckets[(dealer_k, lot_k)].append(cid)

        for bucket in list(lot_buckets.values()) + list(shas_to_coins.values()):
            if len(bucket) < 2:
                continue
            head = bucket[0]
            for other in bucket[1:]:
                if uf.union(head, other, "lot_exact", 0.98):
                    summary.merges_by_method["lot_exact"] += 1

        # --- Tier 3: Metrology + Perceptual Hash Resale Clustering ---
        # Block by (mint_id, ruler_id, metal) among coins that have pHashes and weight
        metro_blocks: dict[tuple[str | None, str | None, str | None], list[int]] = defaultdict(list)
        for c in coins:
            cid = int(c["coin_id"])
            if cid not in phashes_by_coin or c["weight_g"] is None:
                continue
            # Do not merge archaeological hoard groups (each FLAME row is a hoard group, not a resold single coin)
            if c["source_type"] in ("hoard", "excavation"):
                continue
            metro_blocks[(c["mint_id"], c["ruler_id"], c["metal"])].append(cid)

        for _key, block in metro_blocks.items():
            if len(block) < 2:
                continue
            # Sort by weight so we only compare close neighbors (O(N log N) sweep)
            block.sort(key=lambda cid: float(coin_by_id[cid]["weight_g"]))
            for i in range(len(block)):
                c1 = coin_by_id[block[i]]
                w1 = float(c1["weight_g"])
                d1 = c1["diameter_mm"]
                p1_list = phashes_by_coin[block[i]]
                for j in range(i + 1, len(block)):
                    c2 = coin_by_id[block[j]]
                    w2 = float(c2["weight_g"])
                    if w2 - w1 > weight_tol_g:
                        break
                    if d1 is not None and c2["diameter_mm"] is not None:
                        if abs(float(c2["diameter_mm"]) - float(d1)) > diameter_tol_mm:
                            continue
                    # Compare best pHash distance across sides
                    best_dist: int | None = None
                    for h1 in p1_list:
                        for h2 in phashes_by_coin[block[j]]:
                            dist = phash_distance(h1, h2)
                            if dist is not None and (best_dist is None or dist < best_dist):
                                best_dist = dist
                    if best_dist is not None and best_dist <= phash_max_dist:
                        conf = round(max(0.85, 0.96 - 0.012 * best_dist), 3)
                        if uf.union(block[i], block[j], "metrology_phash", conf):
                            summary.merges_by_method["metrology_phash"] += 1

        # Group final clusters
        clusters: dict[int, list[int]] = defaultdict(list)
        for cid in coin_by_id:
            clusters[uf.find(cid)].append(cid)

        summary.total_clusters = len(clusters)

        def _canonical_rank(cid: int) -> tuple[int, int, int]:
            c = coin_by_id[cid]
            prio = _SOURCE_TYPE_PRIORITY.get(str(c["source_type"]), 9)
            completeness = sum(
                1
                for col in ("mint_id", "ruler_id", "metal", "date_from", "weight_g", "diameter_mm")
                if c[col] is not None
            )
            return (prio, -completeness, cid)

        if not dry_run:
            # Clear existing cluster assignments and rebuild cleanly
            conn.execute("UPDATE coin_records SET cluster_id = NULL")
            conn.execute("DELETE FROM specimen_clusters")

        for root_id, member_ids in clusters.items():
            member_ids.sort(key=_canonical_rank)
            canonical_id = member_ids[0]
            if len(member_ids) > 1:
                summary.merged_clusters += 1
                summary.duplicate_records_linked += len(member_ids) - 1
                method, conf = uf.reason.get(root_id, ("lot_exact", 0.95))
                cluster_id = f"cl:merged:{canonical_id}"
                if len(summary.sample_clusters) < 10:
                    summary.sample_clusters.append(
                        {
                            "cluster_id": cluster_id,
                            "method": method,
                            "confidence": conf,
                            "size": len(member_ids),
                            "members": [
                                f"{coin_by_id[m]['source_id']}:{coin_by_id[m]['source_record_id']}"
                                for m in member_ids
                            ],
                        }
                    )
            else:
                method, conf = "singleton", 1.0
                c = coin_by_id[canonical_id]
                cluster_id = f"cl:{c['source_id']}:{c['source_record_id']}"

            if not dry_run:
                conn.execute(
                    """
                    INSERT INTO specimen_clusters (cluster_id, canonical_coin_id, match_method, confidence)
                    VALUES (?, ?, ?, ?)
                    """,
                    (cluster_id, canonical_id, method, conf),
                )
                for mid in member_ids:
                    conn.execute(
                        "UPDATE coin_records SET cluster_id = ? WHERE coin_id = ?",
                        (cluster_id, mid),
                    )

        if not dry_run:
            conn.commit()

    return summary
