# Dataset Rebuild & Reproduction Guide

Because the SQLite operational database (`coins.sqlite`, ~77 MB), raw XML/JSON archive (`raw_archive.sqlite`, ~80 MB), and third-party bulk downloads (`data/imports/`) are excluded via [`.gitignore`](../.gitignore), this guide provides the exact commands to **rebuild the entire `byzcoins` corpus and interactive dashboard from scratch** (or update it incrementally).

---

## Prerequisites

- **Python 3.12+** and **[`uv`](https://docs.astral.sh/uv/)**
- **Disk space:**
  - ~**160 MB** for the final SQLite databases (`coins.sqlite` + `raw_archive.sqlite`)
  - ~**340 MB** temporary space under `data/imports/` for `MetObjects.csv` (326 MB) and `FLAME-database-May-2024.xlsx` (12 MB)
  - Optional: ~**350 MB** extra if you choose to cache WebP thumbnails for all `17,154` image URLs
- **Total runtime:**
  - **Fast core rebuild (~10 minutes):** Curated registries + FLAME (40,571 coins) + Met CSV + ANS MANTIS (13,285) + IKMK Berlin/Vienna/Winterthur + NUMiD
  - **Full rebuild including CNG & Wildwinds (~75 minutes):** Adds CNG (`~17 min`, `Crawl-delay: 10`) and all 87 Wildwinds rulers (`~45 min`, `Crawl-delay: 30`)

> **Incremental & resumable by design:** Every connector commits batches to SQLite and saves its cursor in `source_watermarks`. If any command is interrupted, re-running the exact same command automatically resumes where it left off without duplicating records.

---

## Step 1 — Clone, Install Dependencies & Seed Curated Registries (~15 seconds)

```bash
git clone https://github.com/neig0r/byzcoins.git
cd byzcoins
uv sync --extra dev

# Initialize coins.sqlite & raw_archive.sqlite and load curated YAML registries
uv run byzcoins seed
uv run byzcoins validate

# Verify the test suite passes
uv run pytest -v
```

This seeds **34 mints**, **248 aliases**, **47 operating periods**, **85 emperors/rulers**, **13 historical events**, and source metadata into `data/storage/coins.sqlite`.

---

## Step 2 — Download & Import Open Bulk Datasets (~1 minute)

### 2a. Princeton FLAME Archaeological Hoards & Finds (`13,687` groups / `40,571` physical coins)

```bash
mkdir -p data/imports
curl -sSL https://github.com/leemordechai/FLAME/raw/main/FLAME-database-May-2024.xlsx \
  -o data/imports/FLAME-database-May-2024.xlsx

uv run byzcoins import-flame data/imports/FLAME-database-May-2024.xlsx
```

### 2b. Metropolitan Museum of Art CC0 Open Access CSV (`35` Byzantine-era coins from 503,588 objects)

```bash
curl -sSL https://media.githubusercontent.com/media/metmuseum/openaccess/master/MetObjects.csv \
  -o data/imports/MetObjects.csv

uv run byzcoins import-met data/imports/MetObjects.csv
```

*(You may safely delete `data/imports/MetObjects.csv` after import if you want to reclaim 326 MB of disk space — matched rows are permanently preserved in `raw_archive.sqlite`.)*

### 2c. Post-750 CE Published Greek Excavation Summaries (`97` groups / `24,417` physical coins)
Imports the version-controlled citation-backed post-750 CE excavation tables in [`data/curated/excavations/`](../data/curated/excavations/) (Athenian Agora II & Corinth 1936–1939; `--min-year 750` prevents FLAME overlap):

```bash
uv run byzcoins import-excavation data/curated/excavations/ \
  --source-id excavation_greece \
  --source-name "Published Greek Excavation Catalogs (Athenian Agora II & Corinth 1936–1939)" \
  --min-year 750
```

### 2d. Harvard/Cornell Sardis Excavations — Monograph 13 (`668` excavated Byzantine coins, ~2 minutes)
Live-harvests the open Sardis M13 catalog (`1973–2013` campaigns, distinct from Bates M1 in FLAME):

```bash
uv run byzcoins sync sardis_m13 --from-start --limit 800 --workers 4 --delay 0.15
```

### 2e. NOMISMATA Zenodo CC-BY-4.0 Snapshot (`6,671` geocoded groups / `133,316` net-new post-750 CE coins, ~25 seconds)
Downloads the official University of Trieste Zenodo snapshot (`DOI: 10.5281/zenodo.17989014`, 55 MB ZIP) and streams the post-750 CE relational CSVs directly without unpacking the 1.4 GB JSON, automatically skipping FLAME (`< 750 CE`), Thompson 1954 *Agora II*, and Evans 2018 *Sardis M13*:

```bash
mkdir -p data/imports/nomismata
curl -sSL "https://zenodo.org/api/records/17989014/files/publication-5669-20251218170540.zip/content" \
  -o data/imports/nomismata/nomismata_zenodo_17989014.zip

uv run byzcoins import-nomismata data/imports/nomismata/nomismata_zenodo_17989014.zip --min-year 750
```

---

## Step 3 — Harvest Open Museum Collections (~12–15 minutes)

### 3a. ANS MANTIS — All `13,285` Byzantine Coins (~6–8 minutes)
Uses the official ANS bulk `apis/getNuds` REST endpoint (`25` full NUDS XML records per request):

```bash
uv run byzcoins sync ans_mantis --from-start --limit 15000 --delay 0.1
```

### 3b. IKMK & NUMiD European Museum Federation (~6–8 minutes)
Harvests Münzkabinett Berlin (`525`), Kunsthistorisches Museum Wien (`51`), Münzkabinett Winterthur (`11`), and the 40+ German university cabinets in NUMiD (`974`), including post-1204 successor-state queries (`Trapezunt`, `Nikaia`, `Lateinisches Kaiserreich`, `Epirus`):

```bash
# Core "Byzanz" passes across all 4 portals
uv run byzcoins sync ikmk --from-start --limit 1000 --delay 0.15
uv run byzcoins sync ikmk_winterthur --from-start --limit 100 --workers 2 --delay 0.15
uv run byzcoins sync ikmk_vienna --from-start --limit 500 --workers 3 --delay 0.15
uv run byzcoins sync numid --from-start --limit 1500 --workers 4 --delay 0.15

# Post-1204 successor-state & Latin Empire passes (+171 museum coins: Trebizond, Magnesia, Nicaea, Thessalonica, Constantinople)
uv run byzcoins sync ikmk --from-start --query "Trapezunt" --limit 300 --workers 4 --delay 0.15
uv run byzcoins sync numid --from-start --query "Trapezunt" --limit 100 --workers 4 --delay 0.15
uv run byzcoins sync numid --from-start --query "Nikaia" --limit 300 --workers 4 --delay 0.15
uv run byzcoins sync numid --from-start --query "Lateinisches Kaiserreich" --limit 100 --workers 4 --delay 0.15
uv run byzcoins sync numid --from-start --query "Epirus" --limit 300 --workers 4 --delay 0.15
uv run byzcoins sync ikmk_vienna --from-start --query "Nikaia" --limit 100 --workers 3 --delay 0.15
```

### 3c. Nomisma.org Linked Open Data SPARQL (~20 seconds)

```bash
uv run byzcoins sync nomisma_lod --from-start --limit 500 --delay 0.2
```

### 3d. *(Optional — Local Machine)* Bibliothèque nationale de France (BnF)
Run locally where `catalogue.bnf.fr` / `gallica.bnf.fr` resolve cleanly:

```bash
uv run byzcoins sync bnf --limit 2000 --delay 0.5
# Or import locally saved SRU 1.2 XML files offline:
# uv run byzcoins import-bnf path/to/bnf_sru.xml
```

---

## Step 4 — Harvest Auction & Reference Archives (~60 minutes, Optional for Fast Rebuild)

### 4a. Classical Numismatic Group (CNG) — All `7,395` Clean Byzantine Lots (~17 minutes)
Strictly honors CNG's `robots.txt` (`Crawl-delay: 10`, up to 96 lots per page across 97 pages):

```bash
uv run byzcoins sync cng --from-start --limit 10000 --delay 10.2
```

### 4b. Wildwinds Byzantine Reference — All `87 / 87` Rulers (`1,887` coins, ~45 minutes)
Strictly honors Wildwinds' `robots.txt` (`Crawl-delay: 30`; fetches only `/coins/byz/<ruler>/i.html`):

```bash
# Run in resumable 15-ruler waves (or increase --max-rulers 90 for a single unattended run)
uv run byzcoins sync wildwinds --limit 5000 --max-rulers 90 --delay 30.2
```

### 4c. *(Optional)* eBay Buy Browse API & Personal Commercial Exports

```bash
# eBay (requires free eBay Developer OAuth2 credentials)
export EBAY_CLIENT_ID="your-app-id"
export EBAY_CLIENT_SECRET="your-cert-id"
uv run byzcoins sync ebay --limit 500

# VCoins / MA-Shops / ACSearch / Sixbid / Biddr CSV or JSON exports
uv run byzcoins import-commercial path/to/export.csv --source vcoins --source-type retail
```

---

## Step 5 — Offline Hygiene, Enrichment, Deduplication & Optional Image Hashing (~30 seconds)

```bash
# 1. Re-parse archived CNG lots offline to apply latest single-coin & Æ filters (safe & idempotent)
uv run byzcoins reparse cng

# 2. Run 4-pass offline enrichment:
#    Pass 1: Sear (SB) catalog typology lookup
#    Pass 2: Re-reconcile unmapped rulers against latest emperors.yaml (85 rulers)
#    Pass 3: Attribute unattributed Class A–N Anonymous Folles to Constantinople (DOC III.2)
#    Pass 4: Extract canonical Byzantine officina letters (A–I) into extra_json
uv run byzcoins enrich

# 3. (Optional) Download 400px WebP thumbnails & compute 64-bit pHashes for visual dedupe
# uv run byzcoins fetch-images --limit 500

# 4. Run 3-tier cross-source deduplication (URL/accession -> catalog+metrology -> pHash+metrology)
uv run byzcoins dedupe
```

---

## Step 6 — QA Audit, Analytics Benchmarks & Dashboard Export (~15 seconds)

```bash
# Inspect row counts, disk footprint, field completeness, and anomalies
uv run byzcoins stats
uv run byzcoins qa

# Print aoristic mint-share & 3-way source-class bias tables
uv run byzcoins analyze --metal ALL
uv run byzcoins analyze --metal AV
uv run byzcoins analyze --metal AE

# Rebuild the precomputed JSON + self-contained interactive HTML dashboard
uv run byzcoins export-dashboard
cp data/exports/mint_volume_dashboard.html docs/index.html

# Final verification
uv run pytest -v
```

Open [`data/exports/mint_volume_dashboard.html`](../data/exports/mint_volume_dashboard.html) (or [`docs/index.html`](index.html)) directly in any browser — no web server required.

---

## Updating Incrementally Later

To pull newly cataloged coins or re-parse after editing curated YAML files (`data/curated/`):

```bash
# After editing data/curated/*.yaml (zero network calls):
uv run byzcoins seed
uv run byzcoins reparse ans_mantis
uv run byzcoins reparse ikmk
uv run byzcoins reparse numid
uv run byzcoins reparse cng
uv run byzcoins reparse nomismata
uv run byzcoins enrich && uv run byzcoins dedupe && uv run byzcoins export-dashboard
```
