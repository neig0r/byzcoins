"""Catalog-reference enrichment engine (Sear SB typology lookup -> fills missing mint/ruler/metal/dates)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db


@dataclass(frozen=True)
class SearLookupResult:
    sb_number: str
    mint_id: str | None = None
    ruler_id: str | None = None
    metal: str | None = None
    denomination: str | None = None
    date_from: int | None = None
    date_to: int | None = None
    exact_type_match: bool = False


class SearCatalogIndex:
    """In-memory lookup index loaded from data/curated/sear_catalog.yaml."""

    def __init__(self, curated_dir: Path) -> None:
        path = curated_dir / "sear_catalog.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.ruler_ranges: list[dict[str, Any]] = data.get("ruler_ranges", [])
        self.types: dict[str, dict[str, Any]] = {
            str(k).strip().upper(): v for k, v in (data.get("types") or {}).items()
        }

    def lookup(self, ref_no: str) -> SearLookupResult | None:
        cleaned = ref_no.strip().upper()
        if not cleaned:
            return None
        # Strip trailing letters like '163A' -> try exact '163A', then numeric '163'
        m = re.match(r"^(\d+)([A-Z]?)", cleaned)
        if not m:
            return None
        num_str = m.group(1)
        num_int = int(num_str)

        exact = self.types.get(cleaned) or self.types.get(num_str)
        if exact:
            return SearLookupResult(
                sb_number=num_str,
                mint_id=exact.get("mint_id"),
                ruler_id=exact.get("ruler_id"),
                metal=exact.get("metal"),
                denomination=exact.get("denomination"),
                date_from=exact.get("date_from"),
                date_to=exact.get("date_to"),
                exact_type_match=True,
            )

        for rng in self.ruler_ranges:
            if int(rng["sb_start"]) <= num_int <= int(rng["sb_end"]):
                return SearLookupResult(
                    sb_number=num_str,
                    ruler_id=rng.get("ruler_id"),
                    date_from=rng.get("date_from"),
                    date_to=rng.get("date_to"),
                    exact_type_match=False,
                )
        return None


def enrich_corpus_from_sear(
    paths: ProjectPaths, *, source_id: str | None = None
) -> dict[str, int]:
    """Fill missing mint, ruler, metal, denomination, or dates on coins with SB catalog refs.

    Never overwrites already-populated fields; marks inferred fields as `inferred_from_ref`.
    """
    index = SearCatalogIndex(paths.curated_dir)
    stats = {
        "scanned": 0,
        "coins_enriched": 0,
        "mints_inferred": 0,
        "rulers_inferred": 0,
        "dates_inferred": 0,
        "metals_inferred": 0,
    }

    where = "WHERE r.catalog = 'SB'"
    params: list[Any] = []
    if source_id:
        where += " AND c.source_id = ?"
        params.append(source_id)

    with open_db(paths.coins_db) as conn:
        rows = conn.execute(
            f"""
            SELECT c.coin_id, c.mint_id, c.ruler_id, c.metal, c.denomination,
                   c.date_from, c.date_to, r.reference_no
            FROM coin_records c
            JOIN coin_catalog_refs r ON r.coin_id = c.coin_id
            {where}
              AND (
                  c.mint_id IS NULL
                  OR c.ruler_id IS NULL
                  OR c.metal IS NULL
                  OR c.metal = 'UNKNOWN'
                  OR c.denomination IS NULL
                  OR c.date_from IS NULL
                  OR c.date_to IS NULL
              )
            """,
            params,
        ).fetchall()

        seen_coins: set[int] = set()
        for row in rows:
            cid = int(row["coin_id"])
            if cid in seen_coins:
                continue
            stats["scanned"] += 1
            hit = index.lookup(str(row["reference_no"]))
            if hit is None:
                continue

            updates: list[str] = []
            u_params: list[Any] = []

            if row["mint_id"] is None and hit.mint_id:
                updates.append("mint_id = ?")
                u_params.append(hit.mint_id)
                updates.append("mint_certainty = 'inferred_from_ref'")
                stats["mints_inferred"] += 1

            if row["ruler_id"] is None and hit.ruler_id:
                updates.append("ruler_id = ?")
                u_params.append(hit.ruler_id)
                stats["rulers_inferred"] += 1

            if (row["metal"] is None or row["metal"] == "UNKNOWN") and hit.metal:
                updates.append("metal = ?")
                u_params.append(hit.metal)
                stats["metals_inferred"] += 1

            if row["denomination"] is None and hit.denomination:
                updates.append("denomination = ?")
                u_params.append(hit.denomination)

            if (row["date_from"] is None or row["date_to"] is None) and hit.date_from and hit.date_to:
                updates.append("date_from = ?")
                u_params.append(hit.date_from)
                updates.append("date_to = ?")
                u_params.append(hit.date_to)
                updates.append("date_certainty = 'inferred_from_ref'")
                stats["dates_inferred"] += 1

            if updates:
                u_params.append(cid)
                conn.execute(
                    f"UPDATE coin_records SET {', '.join(updates)} WHERE coin_id = ?",
                    u_params,
                )
                seen_coins.add(cid)
                stats["coins_enriched"] += 1

    return stats
