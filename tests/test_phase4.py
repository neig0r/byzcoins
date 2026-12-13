"""Phase 4 tests: aoristic temporal allocation, stratification, bootstrap CIs, and dashboard export."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from byzcoins.analytics import (
    ClusterSpecimen,
    compute_aoristic_series,
    compute_era_benchmarks,
)
from byzcoins.config import ProjectPaths
from byzcoins.db import open_db
from byzcoins.export_dashboard import export_dashboard
from byzcoins.ingest import NormalizedCoin, upsert_coin_record
from byzcoins.seed import seed_curated_database


@pytest.fixture()
def populated_project(tmp_path: Path) -> ProjectPaths:
    repo_root = Path(__file__).resolve().parents[1]
    shutil.copytree(repo_root / "sql", tmp_path / "sql")
    shutil.copytree(repo_root / "data" / "curated", tmp_path / "data" / "curated")
    paths = ProjectPaths.from_root(tmp_path)
    seed_curated_database(paths)

    with open_db(paths.coins_db) as conn:
        coins = [
            NormalizedCoin(
                source_id="ans_mantis", source_record_id="M1", mint_id="constantinople",
                ruler_id="justinian_i", metal="AV", denomination="Solidus",
                date_from=538, date_to=547, weight_g=4.45,
            ),
            NormalizedCoin(
                source_id="ans_mantis", source_record_id="M2", mint_id="antioch",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547, weight_g=19.8,
            ),
            NormalizedCoin(
                source_id="flame", source_record_id="F1", mint_id="antioch",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547, extra={"group_coin_count": 20},
            ),
            NormalizedCoin(
                source_id="flame", source_record_id="F2", mint_id="constantinople",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547, extra={"group_coin_count": 30},
            ),
        ]
        for c in coins:
            upsert_coin_record(conn, c)
    return paths


def test_aoristic_conservation_and_stratification() -> None:
    specs = [
        # Single coin spanning 10 exact years (538..547) -> must sum to exactly 1.0 across bins!
        ClusterSpecimen(
            coin_id=1, cluster_id="c1", source_id="ans_mantis", source_class="museum",
            mint_id="constantinople", metal="AV", date_from=538, date_to=547, physical_count=1,
        ),
        # Hoard group of 10 coins spanning 20 years (538..557) -> must sum to 10.0 physical, 1.0 unweighted
        ClusterSpecimen(
            coin_id=2, cluster_id="c2", source_id="flame", source_class="archaeological",
            mint_id="antioch", metal="AE", date_from=538, date_to=557, physical_count=10,
        ),
    ]

    ser_phys = compute_aoristic_series(specs, bin_size=10, use_physical_count=True, bootstrap_reps=0)
    assert ser_phys["mint_totals"]["constantinople"] == pytest.approx(1.0, abs=0.01)
    assert ser_phys["mint_totals"]["antioch"] == pytest.approx(10.0, abs=0.01)

    ser_rec = compute_aoristic_series(specs, bin_size=10, use_physical_count=False, bootstrap_reps=0)
    assert ser_rec["mint_totals"]["antioch"] == pytest.approx(1.0, abs=0.01)

    # Metal stratification isolates AV (Constantinople 100%) from AE (Antioch 100%)
    ser_av = compute_aoristic_series(specs, metal_group="AV", bin_size=10, bootstrap_reps=0)
    assert set(ser_av["mint_totals"].keys()) == {"constantinople"}

    ser_ae = compute_aoristic_series(specs, metal_group="AE", bin_size=10, bootstrap_reps=0)
    assert set(ser_ae["mint_totals"].keys()) == {"antioch"}


def test_bootstrap_ci_bounds_and_era_benchmarks() -> None:
    specs = [
        ClusterSpecimen(
            coin_id=i, cluster_id=f"c{i}", source_id="ans_mantis", source_class="museum",
            mint_id="constantinople" if i % 4 != 0 else "carthage",
            metal="AV", date_from=540, date_to=545, physical_count=1,
        )
        for i in range(40)
    ]
    ser = compute_aoristic_series(specs, bin_size=10, bootstrap_reps=150, rng_seed=7)
    target_bin = next(b for b in ser["bins"] if b["start"] <= 540 <= b["end"])
    assert target_bin["shares"]["constantinople"] == pytest.approx(75.0)
    lo, hi = target_bin["ci95"]["constantinople"]
    assert 0.0 <= lo <= 75.0 <= hi <= 100.0

    benches = compute_era_benchmarks(specs, metal_group="AV")
    just = next(e for e in benches if "Justinianic" in e["era"])
    assert just["by_source_class"]["museum"]["top_mints"][0]["mint_id"] == "constantinople"
    assert just["by_source_class"]["museum"]["top_mints"][0]["share_pct"] == pytest.approx(75.0)


def test_dashboard_export_end_to_end(populated_project: ProjectPaths) -> None:
    html_path, json_path = export_dashboard(populated_project)
    assert html_path.exists() and json_path.exists()
    html_text = html_path.read_text(encoding="utf-8")
    assert "Byzantine Minting Volume" in html_text
    assert "__DASHBOARD_DATA_JSON__" not in html_text
    assert "constantinople" in html_text
    assert "antioch" in html_text
