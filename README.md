# byzcoins — Byzantine Mints & Coinage Research Corpus

Local-first, incremental research database, aoristic minting-volume analytics engine, and interactive timeline toolkit for Byzantine mints (`498–1453 CE`, plus post-1204 successor states up to `1461 CE`).

## Documentation & Prebuilt Exports

- **[Data Sources & Coverage Inventory (`docs/DATA_SOURCES.md`)](docs/DATA_SOURCES.md)** — Full list of all **13 live ingested sources** (`45,290` clean records / `223,139` physical coins), **ready-to-run local/credentialed connectors** (`bnf`, `ebay`, `commercial_import`), and **evaluated sources not yet fetched** (`doaks.org`, `finds.org.uk`, Princeton, Harvard) with exact technical/access reasons.
- **[Dataset Rebuild & Reproduction Guide (`docs/REBUILD_GUIDE.md`)](docs/REBUILD_GUIDE.md)** — Complete step-by-step instructions, disk/runtime estimates, and copy-pasteable commands to rebuild `coins.sqlite`, `raw_archive.sqlite`, and the interactive dashboard from scratch or incrementally.
- **[Interactive Dashboard (`docs/index.html`)](docs/index.html)** — Self-contained Phase 4 dashboard (10-year aoristic mint shares with 95% bootstrap CIs, log-N strip, **Findspot Circulation Map & Mint→Findspot Flow Lines** across `196,423` geocoded finds, **Metrology & Debasement Explorer** across `22,914` weighed coins, 3-way Archaeological vs. Museum vs. Commercial bias check, lifespan Gantt, and specimen drawer) built from `43,926` dated clusters (`219,620` physical coins).

## Architecture (Phases 1–4)

- **`data/curated/`**: Version-controlled YAML registries for **34** Byzantine mints (`mints.yaml`), **47** discontinuous operating intervals (`mint_periods.yaml`), **85** emperors/usurpers/successor rulers (`emperors.yaml`), **13** major monetary/geopolitical shocks (`historical_events.yaml`), Sear catalog ranges (`sear_catalog.yaml`), and citation-backed post-750 CE excavation summary CSVs (`excavations/`).
- **`sql/`**:
  - `001_initial_schema.sql` → `data/storage/coins.sqlite` (normalized operational store with FTS5 search, ingestion runs, watermarks, catalog references, images, and 3-tier deduplication clusters).
  - `001_raw_archive_schema.sql` → `data/storage/raw_archive.sqlite` (separate zlib-compressed, SHA-256 deduplicated archive of upstream XML/JSON responses).
- **`src/byzcoins/`**:
  - Core & QA: `models.py`, `db.py`, `seed.py`, `validate.py`, `parsing.py`, `reconcile.py`, `ingest.py`, `qa.py`, `cli.py`.
  - Phase 3 Enrichment & Dedupe: `enrich.py` (Sear `SB` lookup + prose parser), `images.py` (400px WebP thumbnails + 64-bit `pHash`), `dedupe.py` (3-tier cross-source URL/catalog/metrology+pHash clustering).
  - Phase 4 Volume, Circulation & Metrology Analytics: `analytics.py` (aoristic temporal allocation, metal/source stratification, vectorized NumPy bootstrap 95% CIs, era benchmarks, geocoded findspot circulation flows & Haversine reach stats, and 20-year weight/diameter IQR metrology series), `export_dashboard.py` (synchronized mint-share area chart, log-N strip, interactive Findspot Flow & Mint Share map, Metrology & Debasement Explorer, 3-way bias comparison, lifespan Gantt, and specimen drawer), `export_timeline.py`.
  - Connectors (`src/byzcoins/connectors/`):
    - `nomismata.py` — Streaming **NOMISMATA** Zenodo CC-BY-4.0 ZIP importer (`DOI: 10.5281/zenodo.17989014`, `byzcoins import-nomismata`, `99.8%` geocoded, built-in FLAME/Agora/Sardis overlap guards).
    - `ans_mantis.py` — Live incremental Atom + bulk `apis/getNuds` XML harvester for **ANS MANTIS**.
    - `ikmk.py` — Live incremental JSON-IKMK federation harvester for **Münzkabinett Berlin (`ikmk`)**, **KHM Wien (`ikmk_vienna`)**, **Münzkabinett Winterthur (`ikmk_winterthur`)**, and **NUMiD (`numid`, 40+ German university cabinets)**.
    - `sardis.py` — Live incremental archaeological harvester for **Harvard/Cornell Sardis Excavations — Monograph 13 (`sardis_m13`)**.
    - `excavation.py` — Generic archaeological excavation & published site-catalog CSV importer (`byzcoins import-excavation`; supports specimen-level, summary-table `quantity`, NOMISMATA headers, and `--min-year 750` FLAME overlap guard).
    - `nomisma_sparql.py` — Live **Nomisma.org SPARQL** LOD harvester.
    - `bnf.py` — Official **Bibliothèque nationale de France (BnF)** Catalogue Général / Gallica SRU 1.2 connector (`byzcoins sync bnf` & offline `byzcoins import-bnf`).
    - `met_museum.py` — Local **Metropolitan Museum of Art** Open Access CC0 `MetObjects.csv` Byzantine coin filter & importer.
    - `flame_csv.py` — Incremental **Princeton FLAME** `.xlsx` workbook and CSV importer.
    - `cng.py` — Live **Classical Numismatic Group (CNG)** auction lot harvester (`Crawl-delay: 10`) + offline `reparse cng` noise filter.
    - `wildwinds.py` — Live **Wildwinds** Byzantine emperor table harvester (`Crawl-delay: 30`) + local `.txt` importer.
    - `ebay.py` — Official **eBay Buy Browse API** OAuth2 connector (`EBAY_CLIENT_ID` / `EBAY_CLIENT_SECRET`).
    - `commercial.py` — Generic CSV/JSON/JSONL importer for VCoins, MA-Shops, NumisBids, Sixbid, Biddr, and ACSearch exports.

## Quickstart

```bash
uv sync --extra dev
uv run byzcoins seed
uv run byzcoins validate

# Incremental live harvesting (resumes automatically from saved watermarks)
uv run byzcoins sync ans_mantis --limit 100
uv run byzcoins sync ikmk --limit 100
uv run byzcoins sync ikmk_vienna --limit 500 --workers 3
uv run byzcoins sync ikmk_winterthur --limit 100
uv run byzcoins sync numid --limit 1500 --workers 4
uv run byzcoins sync sardis_m13 --limit 800 --workers 4
uv run byzcoins sync bnf --limit 500
uv run byzcoins sync nomisma_lod --limit 50
uv run byzcoins sync cng --limit 100
uv run byzcoins sync wildwinds --limit 1000 --max-rulers 15
uv run byzcoins sync ebay --limit 50          # requires EBAY_CLIENT_ID & EBAY_CLIENT_SECRET

# Local museum, archaeological & commercial imports
uv run byzcoins import-met data/imports/MetObjects.csv
uv run byzcoins import-bnf data/imports/bnf_sru.xml
uv run byzcoins import-flame data/imports/FLAME-database-May-2024.xlsx
uv run byzcoins import-nomismata data/imports/nomismata/nomismata_zenodo_17989014.zip --min-year 750
uv run byzcoins import-excavation data/curated/excavations/ --source-id excavation_greece --min-year 750
uv run byzcoins import-commercial exports/vcoins.csv --source vcoins

# Offline reparse, Sear/officina enrichment, image caching, and deduplication
uv run byzcoins reparse cng
uv run byzcoins enrich
uv run byzcoins fetch-images --limit 100
uv run byzcoins dedupe

# Phase 4 aoristic volume analytics & interactive dashboard export
uv run byzcoins analyze --metal ALL
uv run byzcoins analyze --metal AV
uv run byzcoins analyze --metal AE
uv run byzcoins export-dashboard

# Corpus health, FTS5 search, and test suite
uv run byzcoins stats
uv run byzcoins qa
uv run byzcoins search "CONOB" --metal AV
uv run pytest -v
```
