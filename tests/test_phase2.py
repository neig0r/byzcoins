"""Phase 2 offline tests for parsers, reconciliation, incremental sync, FLAME import, and QA."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from byzcoins.config import ProjectPaths
from byzcoins.connectors.ans_mantis import parse_atom_feed, parse_nuds_xml, reparse_ans_mantis
from byzcoins.connectors.flame_csv import import_flame_csv
from byzcoins.connectors.ikmk import extract_ikmk_page_ids, parse_ikmk_json, reparse_ikmk
from byzcoins.connectors.nomisma_sparql import parse_sparql_binding
from byzcoins.db import open_db
from byzcoins.ingest import archive_and_upsert
from byzcoins.parsing import (
    extract_catalog_refs,
    normalize_metal,
    parse_die_axis_deg,
    parse_float_measure,
)
from byzcoins.qa import build_qa_report
from byzcoins.reconcile import resolve_ruler
from byzcoins.seed import seed_curated_database

SAMPLE_ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <opensearch:totalResults>13286</opensearch:totalResults>
  <entry>
    <title>Gold Solidus of Heraclius, Constantinople, 610-613. 1984.61.2086</title>
    <id>1984.61.2086</id>
    <link href="http://numismatics.org/collection/1984.61.2086"/>
    <link rel="alternate" type="application/xml" href="http://numismatics.org/collection/1984.61.2086.xml"/>
  </entry>
</feed>
"""

SAMPLE_NUDS = b"""<?xml version="1.0" encoding="UTF-8"?>
<nuds xmlns="http://nomisma.org/nuds" xmlns:mets="http://www.loc.gov/METS/"
      xmlns:tei="http://www.tei-c.org/ns/1.0" xmlns:xlink="http://www.w3.org/1999/xlink" recordType="physical">
  <control><recordId>1984.61.2086</recordId></control>
  <descMeta>
    <title xml:lang="en">Gold Solidus of Heraclius, Constantinople, 610-613</title>
    <typeDesc>
      <objectType xlink:href="http://nomisma.org/id/coin">Coin</objectType>
      <dateRange>
        <fromDate standardDate="0610">610</fromDate>
        <toDate standardDate="0613">613</toDate>
      </dateRange>
      <denomination xlink:href="http://nomisma.org/id/solidus">Solidus</denomination>
      <material xlink:href="http://nomisma.org/id/av">Gold</material>
      <symbol>:CONOB</symbol>
      <authority>
        <persname xlink:role="authority" xlink:href="http://nomisma.org/id/heraclius">Heraclius</persname>
      </authority>
      <geographic>
        <geogname xlink:role="productionPlace" xlink:href="http://nomisma.org/id/constantinople">Constantinople</geogname>
      </geographic>
      <obverse><legend>DN HERACLIVS PP AVG</legend><type><description>Facing bust</description></type></obverse>
      <reverse><legend>VICTORIA AVG</legend><type><description>Cross potent on three steps</description></type></reverse>
    </typeDesc>
    <physDesc>
      <axis>6</axis>
      <measurementsSet><weight units="g">4.41</weight><diameter units="mm">20.5</diameter></measurementsSet>
    </physDesc>
    <refDesc>
      <reference><tei:title>DOC II 1a</tei:title></reference>
      <citation>SB 731; Bates.2181</citation>
    </refDesc>
    <adminDesc><identifier>1984.61.2086</identifier><collection>American Numismatic Society</collection></adminDesc>
  </descMeta>
  <digRep>
    <mets:fileSec>
      <mets:fileGrp USE="obverse">
        <mets:file USE="reference"><mets:FLocat xlink:href="https://numismatics.org/obv.jpg"/></mets:file>
      </mets:fileGrp>
      <mets:fileGrp USE="reverse">
        <mets:file USE="reference"><mets:FLocat xlink:href="https://numismatics.org/rev.jpg"/></mets:file>
      </mets:fileGrp>
    </mets:fileSec>
  </digRep>
</nuds>
"""

SAMPLE_IKMK = json.dumps(
    {
        "ikmk_mds_id": "18204100",
        "title": "Byzanz: Constans II.",
        "inventory_number": "18204100",
        "permalink": "https://ikmk.smb.museum/object?id=18204100",
        "year_start": "641",
        "year_end": "646",
        "weight": "4.48 g",
        "diameter": "21 mm",
        "die_axis": "6 h",
        "mint": [
            {
                "mint_name_en": "Constantinople",
                "mint_nomisma_id": "http://nomisma.org/id/constantinople",
            }
        ],
        "material": {
            "material_name_en": "Gold",
            "material_nomisma_id": "http://nomisma.org/id/av",
        },
        "nominal": {"nominal_en": "Solidus"},
        "avers": {
            "leg_text": "d N CONSTAN-TINVS PP AV",
            "image_description": "Facing bust of Constans II",
            "path_opt": "https://ikmk.smb.museum/image/18204100/vs_opt.jpg",
        },
        "revers": {
            "leg_text": "VICTORIA - AVG UH // CONOB",
            "image_description": "Cross potent on three steps",
            "path_opt": "https://ikmk.smb.museum/image/18204100/rs_opt.jpg",
        },
        "literatur": (
            "Ph. Grierson, Catalogue of the Byzantine coins in the Dumbarton Oaks Collection "
            "and in the Whittemore Collection II-2 (1968) 421 Nr. 1 h; "
            "D. R. Sear, Byzantine coins and their values ²(1987) 201 Nr. 938; "
            "W. Hahn, Moneta Imperii Byzantini III (1981) Nr. 3."
        ),
        "linked_persons_corporations": {
            "54": {
                "type_name_en": "Sitter",
                "items": {"481": {"last_name_en": "Constans II (641-668)", "lod": {}}},
            }
        },
        "owner": {"owner_name": "Berlin, Münzkabinett der Staatlichen Museen"},
    }
).encode("utf-8")


@pytest.fixture()
def seeded_project(tmp_path: Path) -> ProjectPaths:
    repo_root = Path(__file__).resolve().parents[1]
    shutil.copytree(repo_root / "sql", tmp_path / "sql")
    shutil.copytree(repo_root / "data" / "curated", tmp_path / "data" / "curated")
    paths = ProjectPaths.from_root(tmp_path)
    seed_curated_database(paths)
    return paths


def test_parsing_utilities() -> None:
    assert normalize_metal("Silber") == "AR"
    assert normalize_metal(None, "http://nomisma.org/id/av") == "AV"
    assert normalize_metal("Copper Alloy") == "AE"
    assert parse_float_measure("4.48 g") == pytest.approx(4.48)
    assert parse_float_measure("21,5 mm") == pytest.approx(21.5)
    assert parse_die_axis_deg("6 h") == 180
    assert parse_die_axis_deg("12") == 0
    assert parse_die_axis_deg("90°") == 90

    refs = extract_catalog_refs(
        [
            "DOC II 1a; Sear 938; W. Hahn, Moneta Imperii Byzantini III (1981) Nr. 3; Bates.2181"
        ]
    )
    cats = {r.catalog for r in refs}
    assert {"DOC", "SB", "MIB", "Bates"}.issubset(cats)


def test_ruler_reconciliation(seeded_project: ProjectPaths) -> None:
    with open_db(seeded_project.coins_db) as conn:
        r1 = resolve_ruler(conn, "Byzanz: Konstans II. (641-668)", year=644)
        assert r1 is not None and r1.ruler_id == "constans_ii"

        r2 = resolve_ruler(conn, "Justinian II", year=690)
        assert r2 is not None and r2.ruler_id == "justinian_ii_1"

        r3 = resolve_ruler(conn, "Justinian II", year=708)
        assert r3 is not None and r3.ruler_id == "justinian_ii_2"

        r4 = resolve_ruler(conn, "", nomisma_uri="http://nomisma.org/id/heraclius")
        assert r4 is not None and r4.ruler_id == "heraclius"


def test_ans_mantis_parser_upsert_reparse_and_fts(seeded_project: ProjectPaths) -> None:
    total, entries = parse_atom_feed(SAMPLE_ATOM)
    assert total == 13286
    assert len(entries) == 1
    assert entries[0]["xml_url"].startswith("https://")

    with open_db(seeded_project.coins_db) as c_conn, open_db(
        seeded_project.raw_archive_db
    ) as r_conn:
        coin = parse_nuds_xml(c_conn, SAMPLE_NUDS)
        assert coin.mint_id == "constantinople"
        assert coin.ruler_id == "heraclius"
        assert coin.metal == "AV"
        assert coin.weight_g == pytest.approx(4.41)
        assert coin.die_axis_deg == 180
        assert len(coin.images) == 2
        assert {ref.catalog for ref in coin.catalog_refs} >= {"DOC", "SB", "Bates"}

        out1 = archive_and_upsert(
            c_conn, r_conn, coin=coin, raw_bytes=SAMPLE_NUDS, content_type="application/xml"
        )
        out2 = archive_and_upsert(
            c_conn, r_conn, coin=coin, raw_bytes=SAMPLE_NUDS, content_type="application/xml"
        )
        assert out1 == "inserted"
        assert out2 == "unchanged"

        # FTS5 search trigger populated automatically
        fts_hits = c_conn.execute(
            "SELECT rowid FROM coin_records_fts WHERE coin_records_fts MATCH 'CONOB'"
        ).fetchall()
        assert len(fts_hits) == 1

    # Offline reparse from raw_archive.sqlite
    res = reparse_ans_mantis(seeded_project)
    assert res == {"reparsed": 1, "errors": 0}


def test_ikmk_parser_and_reparse(seeded_project: ProjectPaths) -> None:
    html = (
        "<a href='object?lang=en&id=18204100'>1</a>"
        "<a href='object?lang=en&id=18204101'>2</a>"
        "<a href='?lang=en&id=18209999' aria-label='Next'>Next</a>"
    )
    ids, nxt = extract_ikmk_page_ids(html)
    assert ids == ["18204100", "18204101"]
    assert nxt == "18209999"

    with open_db(seeded_project.coins_db) as c_conn, open_db(
        seeded_project.raw_archive_db
    ) as r_conn:
        coin = parse_ikmk_json(c_conn, SAMPLE_IKMK)
        assert coin.mint_id == "constantinople"
        assert coin.ruler_id == "constans_ii"
        assert coin.metal == "AV"
        assert coin.weight_g == pytest.approx(4.48)
        assert coin.diameter_mm == pytest.approx(21.0)
        assert coin.mintmark_raw == "CONOB"
        assert {ref.catalog for ref in coin.catalog_refs} >= {"DOC", "SB", "MIB"}
        assert len(coin.images) == 2

        assert (
            archive_and_upsert(
                c_conn, r_conn, coin=coin, raw_bytes=SAMPLE_IKMK, content_type="application/json"
            )
            == "inserted"
        )

    assert reparse_ikmk(seeded_project) == {"reparsed": 1, "errors": 0}

    # Federation tests: ID-prefixed sequential pagination (Vienna) & federated cross-cabinet URLs (NUMiD)
    from byzcoins.connectors.ikmk import extract_ikmk_page_items

    vienna_html = (
        "<a href='object?lang=en&id=ID127402'>A</a>"
        "<a href='object?lang=en&id=ID81870'>B</a>"
        "<li class='active'><a href='?lang=en&id=ID127402'>1</a></li>"
        "<li><a href='?lang=en&id=ID82065'>2</a></li>"
        "<li><a href='?lang=en&id=ID353256' aria-label='Next'>Next</a></li>"
    )
    v_items, v_nxt = extract_ikmk_page_items(vienna_html, base_url="https://www.ikmk.at")
    assert [i.record_id for i in v_items] == ["ID127402", "ID81870"]
    assert v_items[0].json_url == "https://www.ikmk.at/object?id=ID127402&download=json_ext"
    assert v_nxt == "ID82065"  # sequential page 2, NOT skipping to page 6

    numid_html = (
        "<a href='https://ikmk.uni-freiburg.de/object?id=ID10614'>Freiburg</a>"
        "<a href='https://archaeologie.uni-muenster.de/ikmk/object?id=ID3642'>Muenster</a>"
        "<li class='active'><a href='?lang=en&id=ID39035'>5</a></li>"
        "<li><a href='?lang=en&id=ID99999' aria-label='Next'>Next</a></li>"
    )
    n_items, n_nxt = extract_ikmk_page_items(
        numid_html, base_url="https://numid.online", federated=True
    )
    assert [i.record_id for i in n_items] == [
        "ikmk.uni-freiburg.de:ID10614",
        "archaeologie.uni-muenster.de:ID3642",
    ]
    assert n_items[0].json_url == "https://ikmk.uni-freiburg.de/object?id=ID10614&download=json_ext"
    assert n_nxt == "ID99999"


def test_nomisma_sparql_binding_parser(seeded_project: ProjectPaths) -> None:
    binding = {
        "coin": {"type": "uri", "value": "http://afe.dainst.org/rdf/resource/AFE_coin_9474"},
        "mint": {"type": "uri", "value": "http://nomisma.org/id/constantinople"},
        "mat": {"type": "uri", "value": "http://nomisma.org/id/ae"},
        "denom": {"type": "uri", "value": "http://nomisma.org/id/follis"},
        "start": {"type": "literal", "value": "538"},
        "end": {"type": "literal", "value": "539"},
        "weight": {"type": "literal", "value": "21.4"},
        "ds": {"type": "uri", "value": "http://afe.dainst.org/AFE_RGK/"},
    }
    with open_db(seeded_project.coins_db) as conn:
        coin = parse_sparql_binding(
            conn, binding, authority_uri="http://nomisma.org/id/justinian_i"
        )
        assert coin.mint_id == "constantinople"
        assert coin.ruler_id == "justinian_i"
        assert coin.metal == "AE"
        assert coin.date_from == 538 and coin.date_to == 539


def test_flame_csv_import_and_qa_anomalies(seeded_project: ProjectPaths, tmp_path: Path) -> None:
    hoards_csv = tmp_path / "hoards.csv"
    hoards_csv.write_text(
        "CoinFindingID,Name,Latitude,Longitude,TPQ\n"
        "57,Sardis Excavation Hoard,38.488,28.040,616\n",
        encoding="utf-8",
    )
    mints_csv = tmp_path / "mints.csv"
    mints_csv.write_text("MintID,MintName\n10,Antioch\n11,Carthage\n", encoding="utf-8")
    groups_csv = tmp_path / "groups.csv"
    groups_csv.write_text(
        "CoinGroupID,CoinFindingID,MintID,Ruler,Metal,Denomination,MintYearFrom,MintYearTo,NumberOfCoins,Reference\n"
        "G1,57,10,Justinian I,AE,Follis,540,545,12,DOC I 215\n"
        "G2,57,10,Constans II,AE,Follis,650,655,1,SB 1000\n"  # Intentional anomaly: Antioch closed 610!
        "G3,57,11,Heraclius,AV,Solidus,615,620,3,MIB III 84\n"
        "G4,57,10,Constantine I,AE,Follis,330,335,5,RIC VII 1\n",  # Pre-Byzantine, filtered out
        encoding="utf-8",
    )

    stats1 = import_flame_csv(
        seeded_project, coin_groups_csv=groups_csv, hoards_csv=hoards_csv, mints_csv=mints_csv
    )
    assert stats1.records_fetched == 3
    assert stats1.records_inserted == 3

    # Re-importing same CSV is idempotent (all unchanged)
    stats2 = import_flame_csv(
        seeded_project, coin_groups_csv=groups_csv, hoards_csv=hoards_csv, mints_csv=mints_csv
    )
    assert stats2.records_unchanged == 3
    assert stats2.records_inserted == 0

    # QA report detects G2 chronological anomaly (Antioch coin dated 650–655)
    qa = build_qa_report(seeded_project)
    assert qa.total_coins == 3
    assert qa.coverage["mint_mapped_pct"] == 100.0
    assert len(qa.out_of_period_anomalies) == 1
    assert qa.out_of_period_anomalies[0]["source_record_id"] == "G2"


def test_met_museum_csv_importer(seeded_project: ProjectPaths, tmp_path: Path) -> None:
    from byzcoins.connectors.met_museum import import_met_csv

    met_csv = tmp_path / "MetObjects.csv"
    met_csv.write_text(
        "Object Number,Is Public Domain,Object ID,Department,Object Name,Title,Culture,Period,Reign,Object Date,Object Begin Date,Object End Date,Medium,Dimensions,Credit Line,City,Region,Classification,Link Resource\n"
        "17.190.167,True,467431,Medieval Art,Histamenon,Histamenon of Constantine IX Monomachos (1042-55),Byzantine,,,1042-55,1042,1055,Gold,Overall: 1 1/8 x 1/16 in. (2.8 x 0.1 cm),Gift of J. Pierpont Morgan,Constantinople,,Coins,http://www.metmuseum.org/art/collection/search/467431\n"
        "17.190.999,True,462704,Medieval Art,Solidus,Gold Solidus of Constantine II,Byzantine,,,337-361,337,361,Gold,(2.1 cm),Gift,Constantinople,,Coins,http://www.metmuseum.org/art/collection/search/462704\n"
        "17.190.888,True,999999,Medieval Art,Coin pendant,Gold Pendant with Solidus,Byzantine,,,610-641,610,641,Gold,(3.0 cm),Gift,Constantinople,,Jewelry,http://www.metmuseum.org/art/collection/search/999999\n",
        encoding="utf-8",
    )
    stats = import_met_csv(seeded_project, csv_path=met_csv)
    assert stats.records_inserted == 1
    assert stats.errors == 0
    with open_db(seeded_project.coins_db) as conn:
        row = conn.execute(
            "SELECT mint_id, ruler_id, metal, denomination, diameter_mm FROM coin_records WHERE source_id = 'met_museum'"
        ).fetchone()
        assert row["mint_id"] == "constantinople"
        assert row["ruler_id"] == "constantine_ix"
        assert row["metal"] == "AV"
        assert row["denomination"] == "Histamenon"
        assert row["diameter_mm"] == pytest.approx(28.0)


def test_bnf_sru_parser_and_import(seeded_project: ProjectPaths, tmp_path: Path) -> None:
    from byzcoins.connectors.bnf import import_bnf_sru_xml, parse_bnf_sru_page

    sru_xml = """<?xml version="1.0" encoding="UTF-8"?>
<srw:searchRetrieveResponse xmlns:srw="http://www.loc.gov/zing/srw/"
    xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/"
    xmlns:dc="http://purl.org/dc/elements/1.1/">
  <srw:numberOfRecords>2</srw:numberOfRecords>
  <srw:records>
    <srw:record>
      <srw:recordData>
        <oai_dc:dc>
          <dc:identifier>https://gallica.bnf.fr/ark:/12148/btv1b10412345z</dc:identifier>
          <dc:title>Monnaie : Solidus, or, Constantinople, Héraclius (610-641)</dc:title>
          <dc:creator>Heraclius (empereur byzantin ; 0575?-0641)</dc:creator>
          <dc:date>610-641</dc:date>
          <dc:format>or ; 4,42 g ; 21 mm ; 6 h</dc:format>
          <dc:coverage>Constantinople</dc:coverage>
          <dc:description>Réf. DOC II 13a ; SB 738</dc:description>
        </oai_dc:dc>
      </srw:recordData>
    </srw:record>
    <srw:record>
      <srw:recordData>
        <oai_dc:dc>
          <dc:identifier>https://catalogue.bnf.fr/ark:/12148/cb99999999x</dc:identifier>
          <dc:title>Sceau en plomb byzantin</dc:title>
          <dc:date>1050-1080</dc:date>
          <dc:format>plomb ; 12,5 g ; 26 mm</dc:format>
        </oai_dc:dc>
      </srw:recordData>
    </srw:record>
  </srw:records>
</srw:searchRetrieveResponse>"""
    xml_path = tmp_path / "bnf_sru.xml"
    xml_path.write_text(sru_xml, encoding="utf-8")

    total, blocks = parse_bnf_sru_page(xml_path.read_bytes())
    assert total == 2
    assert len(blocks) == 2

    stats = import_bnf_sru_xml(seeded_project, xml_path=xml_path)
    # Lead seal (plomb / PB) filtered out cleanly; solidus imported
    assert stats.records_inserted == 1
    assert stats.errors == 0
    with open_db(seeded_project.coins_db) as conn:
        row = conn.execute(
            "SELECT mint_id, ruler_id, metal, denomination, weight_g, diameter_mm, die_axis_deg FROM coin_records WHERE source_id = 'bnf'"
        ).fetchone()
        assert row["mint_id"] == "constantinople"
        assert row["ruler_id"] == "heraclius"
        assert row["metal"] == "AV"
        assert row["denomination"] == "Solidus"
        assert row["weight_g"] == pytest.approx(4.42)
        assert row["diameter_mm"] == pytest.approx(21.0)
        assert row["die_axis_deg"] == 180


def test_excavation_csv_and_sardis_parser(seeded_project: ProjectPaths, tmp_path: Path) -> None:
    from byzcoins.connectors.excavation import import_excavation_csv
    from byzcoins.connectors.sardis import (
        extract_sardis_fields,
        extract_sardis_page_links,
        parse_sardis_artifact,
        parse_sardis_date_range,
    )

    # 1. Generic excavation CSV with FLAME min_year=750 filter + NOMISMATA column aliases
    exc_csv = tmp_path / "post750_excavations.csv"
    exc_csv.write_text(
        "Findspot Name,lat,lon,Source (Author/Date),Issuing authority,Mint,Metal,Source denomination,Date Start,Date End,Quantity\n"
        "Athenian Agora,37.9755,23.7225,Thompson 1954 Agora II,Justinian I,Constantinople,AE,Follis,527,565,132\n"
        "Athenian Agora,37.9755,23.7225,Thompson 1954 Agora II,Manuel I,Thebes,AE,Half Tetarteron,1143,1180,3086\n"
        "Ancient Corinth,37.9059,22.8802,Harris 1941,Anonymous Folles,,AE,Follis,969,1034,1910\n",
        encoding="utf-8",
    )
    st = import_excavation_csv(
        seeded_project, csv_path=exc_csv, source_id="excavation_test", min_year=750
    )
    assert st.records_fetched == 3
    assert st.records_inserted == 2  # Justinian I (527-565) skipped by min_year=750 FLAME guard
    assert st.errors == 0

    with open_db(seeded_project.coins_db) as conn:
        rows = conn.execute(
            "SELECT mint_id, ruler_id, extra_json FROM coin_records WHERE source_id = 'excavation_test' ORDER BY date_from"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0]["ruler_id"] == "anonymous_folles"
        assert rows[0]["mint_id"] == "constantinople"
        assert json.loads(rows[0]["extra_json"])["group_coin_count"] == 1910
        assert rows[1]["ruler_id"] == "manuel_i"
        assert rows[1]["mint_id"] == "thebes"
        assert json.loads(rows[1]["extra_json"])["group_coin_count"] == 3086

    # 2. Sardis M13 HTML parser + Isaac of Cyprus disambiguation + circa century parsing
    assert parse_sardis_date_range("10th - 11th c, Byzantine") == (900, 1100, "circa")
    assert parse_sardis_date_range("1184 AD - 1191 AD, Byzantine") == (1184, 1191, "reign")

    search_html = '<p>Showing 668 results</p><a href="/en/artifacts/m13-1240-0001">Coin</a>'
    total, links = extract_sardis_page_links(search_html)
    assert total == 668 and links == ["/en/artifacts/m13-1240-0001"]

    detail_html = """<html><body>
    <h2>Byzantine Bronze/Copper Alloy Tetarteron of Nicosia</h2>
    <dl>
      <dt>Date</dt><dd>1184 AD - 1191 AD, Byzantine</dd>
      <dt>Sardis or Museum Inv. No.</dt><dd>1995.0123</dd>
      <dt>Material</dt><dd>Bronze/Copper Alloy</dd>
      <dt>Coin Denomination</dt><dd>Tetarteron</dd>
      <dt>Coin Mint</dt><dd>Nicosia</dd>
      <dt>Issuers</dt><dd>Isaac I</dd>
      <dt>Dimensions</dt><dd>Weight: 3.12g; Diameter: 20mm; Axis: 6h</dd>
      <dt>Comments</dt><dd>Usurper in Cyprus; cf. SB 1998.</dd>
    </dl></body></html>"""
    extracted = extract_sardis_fields(detail_html)
    with open_db(seeded_project.coins_db) as conn:
        coin = parse_sardis_artifact(conn, "m13-1240-0001", extracted)
        assert coin.mint_id == "nicosia"
        assert coin.ruler_id == "isaac_komnenos_cyprus"
        assert coin.metal == "AE"
        assert coin.weight_g == pytest.approx(3.12)
        assert coin.diameter_mm == pytest.approx(20.0)
        assert coin.die_axis_deg == 180
        assert coin.findspot_name == "Sardis"


def test_nomismata_zenodo_zip_importer(seeded_project: ProjectPaths, tmp_path: Path) -> None:
    import zipfile

    from byzcoins.connectors.nomismata import (
        clean_nomismata_authority,
        clean_nomismata_mint,
        import_nomismata_zenodo,
    )

    assert clean_nomismata_mint("Constantinople (Byzantine)") == "Constantinople"
    assert clean_nomismata_mint("Unknown mint()") is None
    assert clean_nomismata_authority("A_1143 Manuel I Comnenus 1143 - 1180 Byzantine") == "Manuel I Comnenus"
    assert clean_nomismata_authority("976 Anonymous follis Class\xa0A2 976-1030/5") == "Anonymous Folles"
    assert clean_nomismata_authority("A_1204 Latin Emperors 1204 - 1261") == "Latin Rulers of Constantinople"

    # Build a tiny synthetic Zenodo-format ZIP archive with all 4 relational CSVs
    zip_path = tmp_path / "nomismata_sample.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "data/city_5/located_sub_objects_57.csv",
            'Object ID,[Located] Geometry\n'
            '501,"{""type"": ""Point"", ""coordinates"": [27.5, 42.65]}"\n',
        )
        zf.writestr(
            "data/find_13226/find_objects_13226.csv",
            "Object ID,Name,Findspot Name,Kind of findspot,Findspot Location - Object ID,Area,Macroarea\n"
            "9001,Nesebar Hoard,Nesebar,Hoard,501,Bulgaria,Balkans\n"
            "9002,Athenian Agora,Athens,Excavation,501,Greece,Balkans\n",
        )
        zf.writestr(
            "data/coin_13216/mint_sub_objects_16089.csv",
            "Object ID,[Mint] Date Start,[Mint] Date End,[Mint] :\n"
            "1001,1143,1180,Constantinople (Byzantine)\n"
            "1002,1143,1180,Constantinople (Byzantine)\n"
            "1003,540,565,Constantinople (Byzantine)\n"
            "1004,1143,1180,Constantinople (Byzantine)\n"
            "1005,1204,1261,Unknown mint()\n",
        )
        zf.writestr(
            "data/coin_13216/coin_objects_13216.csv",
            "Object ID,Source denomination,Alternative denomin.,Findspot Name - Object ID,Findspot Name,Mint,Issuing authority,Kind of Coinage,Area,Macroarea,Metal,Reference,Weight,Diameter,Source Full Citation\n"
            "1001,Aspron trachy,,9001,Nesebar Hoard,Constantinople (Byzantine),A_1143 Manuel I Comnenus 1143 - 1180 Byzantine,Byzantine coinage,Bulgaria,Balkans,Billon,DOC IV 13,3.8,26,Yordanov 2001\n"
            "1002,Aspron trachy,,9001,Nesebar Hoard,Constantinople (Byzantine),A_1143 Manuel I Comnenus 1143 - 1180 Byzantine,Byzantine coinage,Bulgaria,Balkans,Billon,DOC IV 13,4.0,27,Yordanov 2001\n"
            "1003,Follis,,9001,Nesebar Hoard,Constantinople (Byzantine),527 Justinian I 527 - 565 Byzantine,Byzantine coinage,Bulgaria,Balkans,Bronze,DOC I 40,18.2,35,Yordanov 2001\n"
            "1004,Half tetarteron,,9002,Athenian Agora,Constantinople (Byzantine),A_1143 Manuel I Comnenus 1143 - 1180 Byzantine,Byzantine coinage,Greece,Balkans,Bronze,,2.1,16,\"Thompson, M. THE ATHENIAN AGORA II\"\n"
            "1005,Trachy,,9001,Nesebar Hoard,Unknown mint(),A_1204 Latin Emperors 1204 - 1261,Latin imitative coinage,Bulgaria,Balkans,Billon,,1.9,21,Yordanov 2001\n",
        )

    st = import_nomismata_zenodo(seeded_project, zip_path=zip_path, min_year=750)
    # 1001+1002 grouped (count=2); 1003 skipped (<750); 1004 skipped (Thompson Agora overlap); 1005 inserted (count=1)
    assert st.records_fetched == 2
    assert st.records_inserted == 2
    assert st.errors == 0

    with open_db(seeded_project.coins_db) as conn:
        rows = conn.execute(
            "SELECT mint_id, ruler_id, authority_group, findspot_lat, findspot_lon, weight_g, extra_json "
            "FROM coin_records WHERE source_id = 'nomismata' ORDER BY date_from"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0]["mint_id"] == "constantinople"
        assert rows[0]["ruler_id"] == "manuel_i"
        assert rows[0]["findspot_lat"] == pytest.approx(42.65)
        assert rows[0]["findspot_lon"] == pytest.approx(27.5)
        assert rows[0]["weight_g"] == pytest.approx(3.9)
        assert json.loads(rows[0]["extra_json"])["group_coin_count"] == 2
        assert rows[1]["ruler_id"] == "latin_rulers"
        assert rows[1]["authority_group"] == "latin_imitative"




