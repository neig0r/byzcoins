"""Phase 1 tests for schema initialization, idempotent seeding, validation, reconciliation, and export."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from byzcoins.config import ProjectPaths
from byzcoins.db import init_databases, load_raw_payload, open_db, store_raw_payload
from byzcoins.export_timeline import build_timeline_payload, export_timeline_json
from byzcoins.reconcile import resolve_mint
from byzcoins.seed import seed_curated_database
from byzcoins.validate import validate_database


@pytest.fixture()
def temp_project(tmp_path: Path) -> ProjectPaths:
    repo_root = Path(__file__).resolve().parents[1]
    shutil.copytree(repo_root / "sql", tmp_path / "sql")
    shutil.copytree(repo_root / "data" / "curated", tmp_path / "data" / "curated")
    return ProjectPaths.from_root(tmp_path)


def test_init_and_idempotent_seeding(temp_project: ProjectPaths) -> None:
    first_init = init_databases(temp_project)
    assert first_init["coins_db_migrated"] is True
    assert first_init["raw_archive_migrated"] is True

    second_init = init_databases(temp_project)
    assert second_init["coins_db_migrated"] is False
    assert second_init["raw_archive_migrated"] is False

    counts1 = seed_curated_database(temp_project)
    counts2 = seed_curated_database(temp_project)
    assert counts1 == counts2
    assert counts1["mints"] >= 30
    assert counts1["mint_periods"] >= 40
    assert counts1["emperors"] >= 50
    assert counts1["historical_events"] >= 10


def test_curated_dataset_validates_cleanly(temp_project: ProjectPaths) -> None:
    seed_curated_database(temp_project)
    report = validate_database(temp_project)
    assert report.ok, f"Unexpected validation errors: {report.errors}"


def test_raw_payload_archive_deduplicates_and_roundtrips(temp_project: ProjectPaths) -> None:
    init_databases(temp_project)
    sample = json.dumps({"id": "1944.100.12345", "mint": "Constantinople"}).encode("utf-8")

    with open_db(temp_project.raw_archive_db) as raw_conn:
        sha1, is_new1 = store_raw_payload(
            raw_conn,
            source_id="ans_mantis",
            source_record_id="1944.100.12345",
            payload_bytes=sample,
            source_url="https://numismatics.org/collection/1944.100.12345.jsonld",
        )
        sha2, is_new2 = store_raw_payload(
            raw_conn,
            source_id="ans_mantis",
            source_record_id="1944.100.12345",
            payload_bytes=sample,
        )
        assert sha1 == sha2
        assert is_new1 is True
        assert is_new2 is False
        restored = load_raw_payload(raw_conn, sha1)
        assert restored == sample


def test_mint_reconciliation_variants(temp_project: ProjectPaths) -> None:
    seed_curated_database(temp_project)
    with open_db(temp_project.coins_db) as conn:
        # Exact Nomisma URI
        m1 = resolve_mint(conn, "http://nomisma.org/id/carthage", year=580)
        assert m1 is not None and m1.mint_id == "carthage" and m1.period_match is True

        # German/historical spelling
        m2 = resolve_mint(conn, "Konstantinopel", year=1050)
        assert m2 is not None and m2.mint_id == "constantinople" and m2.period_match is True

        # Exergue mintmark (Theoupolis -> Antioch)
        m3 = resolve_mint(conn, "THEUP", year=550)
        assert m3 is not None and m3.mint_id == "antioch" and m3.period_match is True

        # Out-of-period check: Antioch was closed by 650 CE
        m4 = resolve_mint(conn, "Antioch", year=650)
        assert m4 is not None and m4.mint_id == "antioch" and m4.period_match is False

        # Single-letter contextual mintmark 'S' -> Sardinia in 705 CE
        m5 = resolve_mint(conn, "S", year=705)
        assert m5 is not None and m5.mint_id == "sardinia" and m5.period_match is True

        # Substring inside messy dealer title
        m6 = resolve_mint(conn, "Byzantine Empire, Thessalonica mint, AE Follis", year=1150)
        assert m6 is not None and m6.mint_id == "thessalonica" and m6.period_match is True


def test_timeline_export_structure(temp_project: ProjectPaths) -> None:
    seed_curated_database(temp_project)
    payload = build_timeline_payload(temp_project)
    assert payload["meta"]["mint_count"] >= 30
    assert payload["meta"]["peak_imperial_active"]["imperial"] >= 10
    out_file = export_timeline_json(temp_project)
    assert out_file.exists()
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["meta"]["mint_count"] == payload["meta"]["mint_count"]

    from byzcoins.export_timeline import export_timeline_html

    html_file = export_timeline_html(temp_project)
    assert html_file.exists()
    html_text = html_file.read_text(encoding="utf-8")
    assert "Byzantine Mint Centers" in html_text
    assert "constantinople" in html_text
    assert "__TIMELINE_DATA_JSON__" not in html_text
