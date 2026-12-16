"""Phase 3 tests: Sear catalog enrichment, commercial & Wildwinds imports, WebP/pHash, and 3-tier dedupe."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from byzcoins.config import ProjectPaths
from byzcoins.connectors.commercial import import_commercial_file, parse_price
from byzcoins.connectors.wildwinds import import_wildwinds_txt
from byzcoins.db import open_db
from byzcoins.dedupe import run_deduplication
from byzcoins.enrich import SearCatalogIndex, enrich_corpus_from_sear
from byzcoins.images import phash_distance, process_image_bytes
from byzcoins.seed import seed_curated_database


@pytest.fixture()
def seeded_project(tmp_path: Path) -> ProjectPaths:
    repo_root = Path(__file__).resolve().parents[1]
    shutil.copytree(repo_root / "sql", tmp_path / "sql")
    shutil.copytree(repo_root / "data" / "curated", tmp_path / "data" / "curated")
    paths = ProjectPaths.from_root(tmp_path)
    seed_curated_database(paths)
    return paths


def _make_coin_image_bytes(seed_offset: int = 0, brightness_shift: int = 0) -> bytes:
    """Create a deterministic synthetic coin-like RGB image for pHash/WebP testing."""
    img = Image.new("RGB", (512, 512), (25 + brightness_shift, 25 + brightness_shift, 25 + brightness_shift))
    draw = ImageDraw.Draw(img)
    # Outer coin rim
    draw.ellipse((40, 40, 472, 472), fill=(195 + brightness_shift, 165 + brightness_shift, 75), outline=(90, 70, 30), width=10)
    # Distinctive cross / M monogram pattern depending on seed_offset
    if seed_offset == 0:
        draw.rectangle((225, 110, 285, 400), fill=(95, 75, 25))
        draw.rectangle((140, 190, 370, 250), fill=(95, 75, 25))
        draw.ellipse((110, 110, 175, 175), fill=(240, 215, 120))
    else:
        draw.polygon([(120, 380), (256, 110), (392, 380)], fill=(60, 45, 20))
        draw.rectangle((140, 340, 372, 390), fill=(230, 200, 110))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def test_price_parser_and_sear_lookup(seeded_project: ProjectPaths) -> None:
    amt, cur, usd = parse_price("€ 450,00")
    assert amt == pytest.approx(450.0)
    assert cur == "EUR"
    assert usd == pytest.approx(486.0)

    idx = SearCatalogIndex(seeded_project.curated_dir)
    # Exact type match
    sb163 = idx.lookup("163")
    assert sb163 is not None and sb163.exact_type_match is True
    assert sb163.mint_id == "constantinople"
    assert sb163.ruler_id == "justinian_i"
    assert sb163.metal == "AE"

    # Range fallback match (not in exact types, falls inside Heraclius 728..935)
    sb777 = idx.lookup("777")
    assert sb777 is not None and sb777.exact_type_match is False
    assert sb777.ruler_id == "heraclius"
    assert sb777.date_from == 610 and sb777.date_to == 641


def test_commercial_import_prose_parsing_and_sear_enrichment(
    seeded_project: ProjectPaths, tmp_path: Path
) -> None:
    csv_path = tmp_path / "vcoins_export.csv"
    csv_path.write_text(
        "dealer,lot,title,description,price,sale_date,url\n"
        # Minimal listing with only SB 163 -> Sear lookup fills mint, ruler, metal, denom, dates!
        'Byzantine Numismatics,VC-101,"Nice Large Bronze, SB 163","18.42 g, 35 mm, 6h. Good VF.",$145.00,2026-05-01,https://vcoins.example/101\n'
        # Auction lot with full prose
        'CNG,E550#612,"Heraclius AV Solidus, Carthage, 610-641","4.42 g, 12 mm, 6h. Globular solidus. EF. DOC 205; SB 867.",€ 620,2026-06-10,https://cng.example/550/612\n',
        encoding="utf-8",
    )

    stats = import_commercial_file(
        seeded_project, input_path=csv_path, source_id="vcoins", source_type="retail"
    )
    assert stats.records_inserted == 2
    assert stats.errors == 0

    with open_db(seeded_project.coins_db) as conn:
        c1 = conn.execute(
            "SELECT * FROM coin_records WHERE accession_or_lot_no = 'VC-101'"
        ).fetchone()
        assert c1["mint_id"] == "constantinople"
        assert c1["mint_certainty"] == "inferred_from_ref"
        assert c1["ruler_id"] == "justinian_i"
        assert c1["metal"] == "AE"
        assert c1["weight_g"] == pytest.approx(18.42)
        assert c1["diameter_mm"] == pytest.approx(35.0)
        assert c1["die_axis_deg"] == 180
        assert c1["price_usd"] == pytest.approx(145.0)
        assert c1["grade"] == "Good VF"

        c2 = conn.execute(
            "SELECT * FROM coin_records WHERE accession_or_lot_no = 'E550#612'"
        ).fetchone()
        assert c2["mint_id"] == "carthage"
        assert c2["ruler_id"] == "heraclius"
        assert c2["metal"] == "AV"
        assert c2["price_currency"] == "EUR"

        # Clear mint_id on c1 to verify standalone `enrich_corpus_from_sear` restores it
        conn.execute("UPDATE coin_records SET mint_id = NULL WHERE coin_id = ?", (c1["coin_id"],))

    enr = enrich_corpus_from_sear(seeded_project, source_id="vcoins")
    assert enr["coins_enriched"] == 1
    assert enr["mints_inferred"] == 1


def test_wildwinds_txt_importer(seeded_project: ProjectPaths, tmp_path: Path) -> None:
    ww_txt = tmp_path / "justinian.txt"
    ww_txt.write_text(
        "SB 0163\n"
        "Justinian I AE Follis, Constantinople, Year 14 (540/541). 21.30 g, 39 mm.\n"
        "CNG 112, lot 645.\n"
        "https://www.wildwinds.com/coins/byz/justinian_I/sb0163.jpg\n"
        "----\n"
        "SB 1813\n"
        "Anonymous Follis Class A2. 14.5 g, 31 mm. VF.\n",
        encoding="utf-8",
    )
    stats = import_wildwinds_txt(seeded_project, txt_path=ww_txt)
    assert stats.records_inserted == 2
    with open_db(seeded_project.coins_db) as conn:
        rows = conn.execute(
            "SELECT mint_id, ruler_id, metal, weight_g FROM coin_records WHERE source_id = 'wildwinds' ORDER BY coin_id"
        ).fetchall()
        assert rows[0]["mint_id"] == "constantinople"
        assert rows[0]["ruler_id"] == "justinian_i"
        assert rows[1]["mint_id"] == "constantinople"
        assert rows[1]["ruler_id"] == "basil_ii"


def test_webp_thumbnail_phash_and_3tier_deduplication(
    seeded_project: ProjectPaths, tmp_path: Path
) -> None:
    img_root = seeded_project.storage_dir / "images"
    coin_a_orig = _make_coin_image_bytes(seed_offset=0, brightness_shift=0)
    coin_a_resale = _make_coin_image_bytes(seed_offset=0, brightness_shift=8)  # slightly brighter resale photo
    coin_b_diff = _make_coin_image_bytes(seed_offset=1, brightness_shift=0)

    meta_a1 = process_image_bytes(coin_a_orig, images_root=img_root)
    meta_a2 = process_image_bytes(coin_a_resale, images_root=img_root)
    meta_b = process_image_bytes(coin_b_diff, images_root=img_root)

    assert Path(str(meta_a1["local_thumb_path"])).exists()
    assert meta_a1["width_px"] == 400 and meta_a1["height_px"] == 400
    assert phash_distance(str(meta_a1["phash"]), str(meta_a2["phash"])) <= 4
    assert phash_distance(str(meta_a1["phash"]), str(meta_b["phash"])) > 10

    # Import two aggregators showing the SAME auction lot (Tier 2: lot_exact)
    # AND a later retail shop listing reselling the SAME physical coin (Tier 3: metrology_phash)
    # AND a genuinely different coin of the same weight/type (must NOT merge!)
    agg1 = tmp_path / "numisbids.jsonl"
    agg1.write_text(
        json.dumps(
            {
                "id": "nb-1",
                "auction_house": "CNG",
                "sale": "120",
                "lot": "88",
                "title": "Heraclius AV Solidus, Constantinople, 610-613, SB 731",
                "weight": "4.45 g",
                "diameter": "20.2 mm",
                "price": "$550",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    agg2 = tmp_path / "sixbid.jsonl"
    agg2.write_text(
        json.dumps(
            {
                "id": "sb-999",
                "auction_house": "CNG",
                "sale": "120",
                "lot": "88",
                "title": "Heraclius AV Solidus, Constantinople, SB 731",
                "weight": "4.45 g",
                "diameter": "20.2 mm",
                "price": "$550",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    retail = tmp_path / "vcoins_resale.jsonl"
    retail.write_text(
        json.dumps(
            {
                "id": "vc-resale",
                "dealer": "Ancient Gold Gallery",
                "lot": "AGG-4401",
                "title": "Heraclius Solidus, Constantinople, SB 731",
                "weight": "4.44 g",  # within 0.01 g of 4.45 g!
                "diameter": "20.0 mm",
                "price": "$795",
            }
        )
        + "\n"
        + json.dumps(
            {
                "id": "vc-different",
                "dealer": "Other Dealer",
                "lot": "OD-99",
                "title": "Heraclius Solidus, Constantinople, SB 731",
                "weight": "4.45 g",
                "diameter": "20.1 mm",
                "price": "$650",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    import_commercial_file(seeded_project, input_path=agg1, source_id="numisbids", source_type="auction")
    import_commercial_file(seeded_project, input_path=agg2, source_id="sixbid", source_type="auction")
    import_commercial_file(seeded_project, input_path=retail, source_id="vcoins", source_type="retail")

    # Attach processed pHashes to the coins in SQLite
    with open_db(seeded_project.coins_db) as conn:
        id_map = {
            r["source_record_id"]: r["coin_id"]
            for r in conn.execute("SELECT coin_id, source_record_id FROM coin_records").fetchall()
        }
        conn.execute(
            "INSERT INTO coin_images (coin_id, side, image_sha256, phash) VALUES (?, 'obv', ?, ?)",
            (id_map["nb-1"], meta_a1["image_sha256"], meta_a1["phash"]),
        )
        conn.execute(
            "INSERT INTO coin_images (coin_id, side, image_sha256, phash) VALUES (?, 'obv', ?, ?)",
            (id_map["vc-resale"], meta_a2["image_sha256"], meta_a2["phash"]),
        )
        conn.execute(
            "INSERT INTO coin_images (coin_id, side, image_sha256, phash) VALUES (?, 'obv', ?, ?)",
            (id_map["vc-different"], meta_b["image_sha256"], meta_b["phash"]),
        )

    res = run_deduplication(seeded_project)
    # 4 records -> 2 unique physical coins: {nb-1, sb-999, vc-resale} merged + {vc-different} singleton!
    assert res.total_coins == 4
    assert res.total_clusters == 2
    assert res.merged_clusters == 1
    assert res.duplicate_records_linked == 2
    assert res.merges_by_method["lot_exact"] == 1
    assert res.merges_by_method["metrology_phash"] == 1


def test_cng_wildwinds_html_and_ebay_parsers(seeded_project: ProjectPaths) -> None:
    from byzcoins.connectors.cng import cng_lot_to_commercial_dict, extract_cng_viewvars_lots
    from byzcoins.connectors.commercial import parse_commercial_row
    from byzcoins.connectors.ebay import ebay_item_to_commercial_dict
    from byzcoins.connectors.wildwinds import parse_wildwinds_ruler_html

    sear_index = SearCatalogIndex(seeded_project.curated_dir)

    # 1. CNG embedded viewVars JSON
    sample_cng_html = (
        '<script>viewVars = {"lots":{"query_info":{"total_num_results":1},"result_page":['
        '{"row_id":"4-TEST1","lot_number":612,"status":"sold",'
        '"title":"Justinian I. 527-565. AV Solidus (21mm, 4.46 g, 6h). Constantinople mint.",'
        '"truncated_description":"<b>Justinian I.</b> AV Solidus. DOC 9; SB 140. EF.",'
        '"sold_price":"850.00","currency_code":"USD","auction":{"title":"CNG 125","end_date":"2026-05-10"},'
        '"_detail_url":"/lots/view/4-TEST1","cover_thumbnail":"https://cng.example/img.jpg"}'
        "]}};</script>"
    )
    total, lots = extract_cng_viewvars_lots(sample_cng_html)
    assert total == 1 and len(lots) == 1
    cng_row = cng_lot_to_commercial_dict(lots[0])

    # 2. Wildwinds ruler i.html table
    sample_ww_html = (
        '<html><body><table>'
        '<TR><TD bgcolor="#FFD700">SB 5</TD>'
        '<TD>Anastasius I. 491-518 AD. AV Solidus, 4.47 gm. Constantinople mint. DOC I 7e; SB 5.</TD>'
        '<TD><A HREF="sb0005.1.txt">Text</A><hr><A HREF="sb0005.2.txt">Text</A></TD>'
        '<TD><A HREF="sb0005.1.jpg">Img</A><hr><A HREF="sb0005.2.jpg">Img</A></TD></TR>'
        '</table></body></html>'
    )
    ww_rows = parse_wildwinds_ruler_html("anastasius", sample_ww_html)
    assert len(ww_rows) == 2
    assert ww_rows[0]["metal"] == "AV"

    # 3. eBay Browse API itemSummary
    sample_ebay = {
        "itemId": "v1|394812345|0",
        "legacyItemId": "394812345",
        "title": "Byzantine Empire Heraclius AE Follis 612-616 AD Constantinople SB 805 11.2 g",
        "seller": {"username": "ancient_vault"},
        "price": {"value": "68.50", "currency": "USD"},
        "condition": "Used",
        "itemWebUrl": "https://www.ebay.com/itm/394812345",
        "image": {"imageUrl": "https://i.ebayimg.com/images/g/sample/s-l500.jpg"},
    }
    ebay_row = ebay_item_to_commercial_dict(sample_ebay)

    with open_db(seeded_project.coins_db) as conn:
        c_cng = parse_commercial_row(conn, cng_row, row_index=1, source_id="cng", sear_index=sear_index)
        assert c_cng.mint_id == "constantinople" and c_cng.ruler_id == "justinian_i"
        assert c_cng.metal == "AV" and c_cng.price_usd == pytest.approx(850.0)

        c_ww = parse_commercial_row(conn, ww_rows[0], row_index=1, source_id="wildwinds", sear_index=sear_index)
        assert c_ww.mint_id == "constantinople" and c_ww.ruler_id == "anastasius_i" and c_ww.weight_g == pytest.approx(4.47)

        c_eb = parse_commercial_row(conn, ebay_row, row_index=1, source_id="ebay", sear_index=sear_index)
        assert c_eb.mint_id == "constantinople" and c_eb.ruler_id == "heraclius"
        assert c_eb.metal == "AE" and c_eb.weight_g == pytest.approx(11.2) and c_eb.price_usd == pytest.approx(68.50)


def test_cng_hygiene_officina_and_late_rulers(seeded_project: ProjectPaths) -> None:
    from byzcoins.connectors.cng import _is_single_byzantine_coin
    from byzcoins.parsing import extract_officina, normalize_metal
    from byzcoins.reconcile import resolve_ruler

    # Unicode Æ ligature used throughout CNG titles
    assert normalize_metal("Maurice Tiberius. 582-602. Æ Follis") == "AE"

    # Officina extraction across MANTIS prefix, exergue, reverse legend, and prose
    assert extract_officina(mintmark_raw="Gamma:CON") == "Γ"
    assert extract_officina(mintmark_raw="NIKOB") == "B"
    assert extract_officina(reverse_legend="VICTORIA AVGGG delta") == "Δ"
    assert extract_officina(prose="Constantinople mint, Officina E, Year 14") == "Ε"
    assert extract_officina(reverse_legend="VICTORIA AVGU I") == "I"

    # CNG noise rejection vs real coin acceptance
    noise_titles = [
        "Grierson, Philip. Byzantine Coins. (Berkeley, CA, 1982).",
        "Terracotta “True Cross” Pilgrim Relic Token. Byzantine, circa 7th century AD.",
        "OIL LAMP. Holyland. Byzantine Period. 6th-9th Cent. CE.",
        "BYZANTINE. Lot of fifteen (15) bronze issues.",
        "Artuqids of Mardin. Najm al-Din Alpi. AH 547-572. Æ Dirham (29mm, 11.2g).",
        "WITHDRAWN",
    ]
    for title in noise_titles:
        assert not _is_single_byzantine_coin({}, {"title": title, "description": title})

    assert _is_single_byzantine_coin(
        {},
        {
            "title": "Latin Rulers of Constantinople. 1204-1261. Æ Trachy (18mm, 0.81 g, 6h).",
            "description": "Constantinople mint. DOC 30.",
        },
    )

    # Despotate, Trebizond, Philadelphia & Latin Empire ruler reconciliation
    with open_db(seeded_project.coins_db) as conn:
        assert resolve_ruler(conn, "Theodore Comnenus-Ducas", year=1227).ruler_id == "theodore_komnenos_doukas"
        assert resolve_ruler(conn, "Theodor von Thessaloniki", year=1227).ruler_id == "theodore_komnenos_doukas"
        assert resolve_ruler(conn, "Manuel Comnenus-Ducas", year=1233).ruler_id == "manuel_komnenos_doukas"
        assert resolve_ruler(conn, "Latin Rulers of Constantinople", year=1220).ruler_id == "latin_rulers"
        assert resolve_ruler(conn, "Lateinisches Kaiserreich", year=1220).ruler_id == "latin_rulers"
        assert resolve_ruler(conn, "Theodore Mancaphas", year=1188).ruler_id == "theodore_mankaphas"
        assert resolve_ruler(conn, "Manuel I of Trebizond", year=1250).ruler_id == "manuel_i_trebizond"
        # Homonymous Imperial vs. Trebizond rulers disambiguated by year
        assert resolve_ruler(conn, "Johannes II.", year=1130).ruler_id == "john_ii"
        assert resolve_ruler(conn, "Johannes II.", year=1285).ruler_id == "john_ii_trebizond"
        assert resolve_ruler(conn, "Manuel I.", year=1160).ruler_id == "manuel_i"
        assert resolve_ruler(conn, "Manuel I.", year=1250).ruler_id == "manuel_i_trebizond"
        assert resolve_ruler(conn, "Alexios III.", year=1199).ruler_id == "alexios_iii"
        assert resolve_ruler(conn, "Alexios III.", year=1360).ruler_id == "alexios_iii_trebizond"

    # IKMK broad successor-state search hygiene filter
    from byzcoins.connectors.ikmk import _is_byzantine_era
    from byzcoins.ingest import NormalizedCoin

    assert not _is_byzantine_era(
        NormalizedCoin(
            source_id="ikmk",
            source_record_id="geo-1",
            date_from=1280,
            date_to=1297,
            metal="AR",
            extra={"title": "Georgien: Nachahmung Trapezunt"},
        )
    )
    assert not _is_byzantine_era(
        NormalizedCoin(
            source_id="ikmk",
            source_record_id="seal-1",
            date_from=1050,
            date_to=1100,
            metal="PB",
            extra={"title": "Byzanz: Siegel"},
        )
    )
    assert _is_byzantine_era(
        NormalizedCoin(
            source_id="ikmk",
            source_record_id="treb-1",
            date_from=1280,
            date_to=1297,
            metal="AR",
            extra={"title": "Trapezunt: Johannes II."},
        )
    )


def test_ebay_sync_end_to_end_mocked(seeded_project: ProjectPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from byzcoins.connectors import ebay as ebay_mod

    monkeypatch.setenv("EBAY_CLIENT_ID", "test-app-id")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "test-cert-secret")
    monkeypatch.delenv("EBAY_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("EBAY_ENV", raising=False)

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.url.path.endswith("/identity/v1/oauth2/token"):
            assert request.headers.get("Authorization", "").startswith("Basic ")
            return httpx.Response(200, json={"access_token": "mock-ebay-bearer-token", "expires_in": 7200})
        if request.url.path.endswith("/buy/browse/v1/item_summary/search"):
            assert request.headers.get("Authorization") == "Bearer mock-ebay-bearer-token"
            assert request.headers.get("X-EBAY-C-MARKETPLACE-ID") == "EBAY_US"
            offset = int(request.url.params.get("offset", "0"))
            if offset == 0:
                return httpx.Response(
                    200,
                    json={
                        "total": 2,
                        "itemSummaries": [
                            {
                                "itemId": "v1|395000000001|0",
                                "legacyItemId": "395000000001",
                                "title": "Byzantine Justinian I AE Follis, Constantinople, Year 14 (540/1), 21.1g, 37mm, SB 163",
                                "price": {"value": "145.00", "currency": "USD"},
                                "condition": "Used",
                                "seller": {"username": "ancient_byz_shop"},
                                "itemWebUrl": "https://www.ebay.com/itm/395000000001",
                                "image": {"imageUrl": "https://i.ebayimg.com/images/g/sample1/s-l500.jpg"},
                                "itemCreationDate": "2026-12-01T10:00:00.000Z",
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "itemSummaries": [
                        {
                            "itemId": "v1|395000000002|0",
                            "legacyItemId": "395000000002",
                            "title": "Heraclius AV Solidus, Constantinople mint, 4.44g, 20mm, SB 731",
                            "price": {"value": "680.00", "currency": "USD"},
                            "condition": "Used",
                            "seller": {"username": "gold_solidus_dealer"},
                            "itemWebUrl": "https://www.ebay.com/itm/395000000002",
                            "itemCreationDate": "2026-12-02T12:00:00.000Z",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        ebay_mod,
        "make_http_client",
        lambda timeout_s=25.0: httpx.Client(transport=transport, timeout=timeout_s),
    )

    # First run fetches page 1 (limit=1), saves watermark=1
    st1 = ebay_mod.sync_ebay(seeded_project, limit=1, delay_s=0.0, resume=True)
    assert st1.records_fetched == 1
    assert st1.records_inserted == 1
    assert st1.errors == 0
    assert st1.cursor_end == "1"

    # Resumed run picks up from offset=1 and fetches item 2
    st2 = ebay_mod.sync_ebay(seeded_project, limit=5, delay_s=0.0, resume=True)
    assert st2.records_fetched == 1
    assert st2.records_inserted == 1
    assert st2.errors == 0
    assert st2.cursor_end == "2"

    with open_db(seeded_project.coins_db) as conn:
        rows = conn.execute(
            "SELECT source_record_id, mint_id, ruler_id, metal, weight_g, price_usd FROM coin_records WHERE source_id='ebay' ORDER BY source_record_id"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0]["mint_id"] == "constantinople"
        assert rows[0]["ruler_id"] == "justinian_i"
        assert rows[0]["metal"] == "AE"
        assert rows[0]["weight_g"] == pytest.approx(21.1)
        assert rows[0]["price_usd"] == pytest.approx(145.0)
        assert rows[1]["ruler_id"] == "heraclius"
        assert rows[1]["metal"] == "AV"
        assert rows[1]["price_usd"] == pytest.approx(680.0)


