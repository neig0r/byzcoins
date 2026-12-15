"""Phase 4 tests: aoristic temporal allocation, stratification, bootstrap CIs, and dashboard export."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from byzcoins.analytics import (
    ClusterSpecimen,
    classify_metrology_class,
    compute_aoristic_series,
    compute_circulation_flows,
    compute_era_benchmarks,
    compute_metrology_series,
    haversine_km,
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
                date_from=538, date_to=547, weight_g=4.45, diameter_mm=20.5,
            ),
            NormalizedCoin(
                source_id="ans_mantis", source_record_id="M2", mint_id="antioch",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547, weight_g=19.8, diameter_mm=36.0,
            ),
            NormalizedCoin(
                source_id="ans_mantis", source_record_id="M3", mint_id="constantinople",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547, weight_g=21.2, diameter_mm=38.0,
            ),
            # Wide-span vague coin (>100y) must be excluded from metrology bins
            NormalizedCoin(
                source_id="ans_mantis", source_record_id="M4", mint_id="constantinople",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=500, date_to=700, weight_g=1.5, diameter_mm=15.0,
            ),
            NormalizedCoin(
                source_id="flame", source_record_id="F1", mint_id="antioch",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547,
                findspot_name="Ancient Corinth", findspot_lat=37.91, findspot_lon=22.88,
                extra={"group_coin_count": 20},
            ),
            NormalizedCoin(
                source_id="flame", source_record_id="F2", mint_id="constantinople",
                ruler_id="justinian_i", metal="AE", denomination="Follis",
                date_from=538, date_to=547,
                findspot_name="Athenian Agora", findspot_lat=37.97, findspot_lon=23.72,
                extra={"group_coin_count": 30},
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


def test_circulation_flows_and_metrology_engines(populated_project: ProjectPaths) -> None:
    # Constantinople -> Athens ~560 km
    assert 520.0 <= haversine_km(41.01, 28.98, 37.97, 23.72) <= 600.0

    assert classify_metrology_class("AE", "Follis", 18.0) == "ae_follis"
    assert classify_metrology_class("AE", "1/2 Follis", 6.2) == "ae_small"
    assert classify_metrology_class("AV", "Solidus", 4.45) == "av_standard"
    assert classify_metrology_class("AV", "Tremissis", 1.45) == "av_fractional"
    assert classify_metrology_class("AR", "Hexagram", 6.5) == "ar_silver"
    assert classify_metrology_class("BI", "Aspron Trachy", 3.1) == "el_bi_trachy"

    with open_db(populated_project.coins_db) as conn:
        circ = compute_circulation_flows(conn)
        assert circ["summary"]["total_geocoded_physical"] == 50
        assert circ["summary"]["total_attributed_physical"] == 50
        assert len(circ["cells"]) == 2
        assert "constantinople" in circ["mint_reach"]
        assert 500.0 <= circ["mint_reach"]["constantinople"]["median_km"] <= 620.0
        assert circ["mint_reach"]["constantinople"]["local_pct_250km"] == 0.0

        met = compute_metrology_series(conn)
        # Wide-span M4 (500..700) must be excluded, leaving 3 weighed coins
        assert met["total_weighed"] == 3
        follis_bins = met["series"]["ae_follis"]
        assert len(follis_bins) == 1
        assert follis_bins[0]["start"] == 538
        assert follis_bins[0]["n"] == 2
        assert follis_bins[0]["w_med"] == pytest.approx(20.5, abs=0.05)
        assert follis_bins[0]["d_med"] == pytest.approx(37.0, abs=0.1)
        # Per-mint overlays & ruler debasement scorecard
        assert "constantinople" in met["mint_series"]["ae_follis"]
        assert "antioch" in met["mint_series"]["ae_follis"]
        assert len(met["by_ruler"]["ae_follis"]) == 1
        assert met["by_ruler"]["ae_follis"][0]["ruler_id"] == "justinian_i"
        assert "av_standard" in met["standards"]


def test_nomismata_doc_mint_recovery_and_guards(populated_project: ProjectPaths) -> None:
    from byzcoins.connectors.nomismata import infer_nomismata_mint, reparse_nomismata_mints

    # Komnenian/Angeloi billon trachy -> Constantinople (DOC IV)
    mid, cert, rule = infer_nomismata_mint(
        ruler_id="isaac_ii", metal="BI", denomination="stamenon (billon trachy)"
    )
    assert mid == "constantinople" and cert == "probable" and "komnenian_angeloi" in (rule or "")

    # Multi-mint Manuel I tetarteron MUST remain unattributed
    mid2, _, _ = infer_nomismata_mint(
        ruler_id="manuel_i", metal="AE", denomination="Tetarteron"
    )
    assert mid2 is None

    # Latin small module -> Constantinople, large module -> unattributed
    assert infer_nomismata_mint(
        ruler_id="latin_rulers", metal="BI", denomination="stamenon (latin imitation, small module)"
    )[0] == "constantinople"
    assert infer_nomismata_mint(
        ruler_id="latin_rulers", metal="BI", denomination="stamenon (latin imitation)"
    )[0] is None

    # Middle Byzantine AE monopoly honors Cherson geographic guard
    assert infer_nomismata_mint(
        ruler_id="basil_ii", metal="AE", denomination="AE", area="Bulgaria"
    )[0] == "constantinople"
    assert infer_nomismata_mint(
        ruler_id="basil_ii", metal="AE", denomination="AE", area="Ukraine", findspot_name="Cherson"
    )[0] is None

    # Offline reparse updates Unknown mint() rows cleanly & audit-logs mint_inferred_rule
    with open_db(populated_project.coins_db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO sources (source_id, name, source_type) VALUES ('nomismata', 'NOMISMATA', 'excavation')"
        )
        upsert_coin_record(
            conn,
            NormalizedCoin(
                source_id="nomismata",
                source_record_id="Z_TEST_1",
                mint_id=None,
                mint_raw="Unknown mint()",
                ruler_id="manuel_i",
                metal="BI",
                denomination="stamenon (billon trachy)",
                date_from=1143,
                date_to=1180,
                extra={"group_coin_count": 42, "area": "Greece"},
            ),
        )
        upsert_coin_record(
            conn,
            NormalizedCoin(
                source_id="nomismata",
                source_record_id="Z_TEST_2",
                mint_id=None,
                mint_raw="Unknown mint()",
                ruler_id="manuel_i",
                metal="AE",
                denomination="Tetarteron",
                date_from=1143,
                date_to=1180,
                extra={"group_coin_count": 15, "area": "Greece"},
            ),
        )
    res = reparse_nomismata_mints(populated_project)
    assert res["reparsed"] == 1
    assert res["recovered_physical"] == 42
    assert res["errors"] == 0


def test_dashboard_export_end_to_end(populated_project: ProjectPaths) -> None:
    html_path, json_path = export_dashboard(populated_project)
    assert html_path.exists() and json_path.exists()
    html_text = html_path.read_text(encoding="utf-8")
    assert "Byzantine Minting Volume" in html_text
    assert "Metrology &amp; Debasement Explorer" in html_text
    assert "Ruler-Level Metrology" in html_text
    assert "Overlay Selected Mint" in html_text
    assert "Findspots &amp; Flows" in html_text
    assert "__DASHBOARD_DATA_JSON__" not in html_text
    assert "constantinople" in html_text
    assert "antioch" in html_text
    assert "Athenian Agora" in html_text
