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

        # Pass 2: Offline ruler recovery against expanded emperors.yaml & synonyms
        r_where = "WHERE ruler_id IS NULL AND ruler_raw IS NOT NULL"
        r_params: list[Any] = []
        if source_id:
            r_where += " AND source_id = ?"
            r_params.append(source_id)

        from byzcoins.reconcile import resolve_ruler

        emp_dates = {
            r["ruler_id"]: (r["reign_start"], r["reign_end"])
            for r in conn.execute("SELECT ruler_id, reign_start, reign_end FROM emperors").fetchall()
        }
        unmapped_rulers = conn.execute(
            f"SELECT coin_id, ruler_raw, date_from, date_to FROM coin_records {r_where}",
            r_params,
        ).fetchall()
        for row in unmapped_rulers:
            d_from, d_to = row["date_from"], row["date_to"]
            mid_y = (d_from + d_to) // 2 if (d_from is not None and d_to is not None) else d_from
            rm = resolve_ruler(conn, str(row["ruler_raw"]), year=mid_y)
            if rm is None:
                continue
            updates = ["ruler_id = ?"]
            u_params: list[Any] = [rm.ruler_id]
            stats["rulers_inferred"] += 1
            if d_from is None and rm.ruler_id in emp_dates:
                rs, re_ = emp_dates[rm.ruler_id]
                updates.extend(["date_from = ?", "date_to = ?", "date_certainty = 'reign'"])
                u_params.extend([rs, re_])
                stats["dates_inferred"] += 1
            u_params.append(int(row["coin_id"]))
            conn.execute(
                f"UPDATE coin_records SET {', '.join(updates)} WHERE coin_id = ?",
                u_params,
            )
            if int(row["coin_id"]) not in seen_coins:
                seen_coins.add(int(row["coin_id"]))
                stats["coins_enriched"] += 1

        # Pass 3: Attribute unattributed Class A–N Anonymous Folles (969–1095 CE, AE) to Constantinople (DOC III.2)
        a_where = (
            "WHERE ruler_id = 'anonymous_folles' AND mint_id IS NULL "
            "AND (metal = 'AE' OR lower(COALESCE(denomination, '')) LIKE '%follis%') "
            "AND (date_from IS NULL OR (date_from >= 960 AND date_from <= 1105))"
        )
        a_params: list[Any] = []
        if source_id:
            a_where += " AND source_id = ?"
            a_params.append(source_id)
        anon_rows = conn.execute(
            f"SELECT coin_id FROM coin_records {a_where}", a_params
        ).fetchall()
        for row in anon_rows:
            cid = int(row["coin_id"])
            conn.execute(
                "UPDATE coin_records SET mint_id = 'constantinople', mint_certainty = 'probable' WHERE coin_id = ?",
                (cid,),
            )
            stats["mints_inferred"] += 1
            if cid not in seen_coins:
                seen_coins.add(cid)
                stats["coins_enriched"] += 1

        # Pass 4: Extract canonical Byzantine officina letters (A–I) into extra_json['officina']
        import json as _json
        from byzcoins.parsing import extract_officina

        stats["officinae_extracted"] = 0
        o_where = (
            "WHERE json_extract(COALESCE(extra_json, '{}'), '$.officina') IS NULL "
            "AND (mintmark_raw IS NOT NULL OR reverse_legend IS NOT NULL "
            "OR COALESCE(extra_json, '') LIKE '%officina%' OR COALESCE(extra_json, '') LIKE '%Officina%')"
        )
        o_params: list[Any] = []
        if source_id:
            o_where += " AND source_id = ?"
            o_params.append(source_id)
        off_rows = conn.execute(
            f"SELECT coin_id, mintmark_raw, reverse_legend, extra_json FROM coin_records {o_where}",
            o_params,
        ).fetchall()
        for row in off_rows:
            extra_obj = {}
            if row["extra_json"]:
                try:
                    extra_obj = _json.loads(row["extra_json"])
                except Exception:
                    extra_obj = {}
            prose_hint = " ".join(
                str(extra_obj.get(k) or "") for k in ("title", "description", "comment")
            ).strip()
            off = extract_officina(
                mintmark_raw=row["mintmark_raw"],
                reverse_legend=row["reverse_legend"],
                prose=prose_hint or None,
            )
            if not off:
                continue
            extra_obj["officina"] = off
            cid = int(row["coin_id"])
            conn.execute(
                "UPDATE coin_records SET extra_json = ? WHERE coin_id = ?",
                (_json.dumps(extra_obj, ensure_ascii=False), cid),
            )
            stats["officinae_extracted"] += 1
            if cid not in seen_coins:
                seen_coins.add(cid)
                stats["coins_enriched"] += 1

    return stats
