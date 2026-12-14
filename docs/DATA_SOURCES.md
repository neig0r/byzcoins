# Data Sources & Coverage Inventory

This document catalogs every curated, museum, archaeological, and commercial data source used by **`byzcoins`** — including sources already ingested, connectors built for local/authenticated execution, and evaluated sources that were **not fetched** (with exact technical, access, or legal reasons).

---

## 1. Curated Reference Registries (Version-Controlled in `data/curated/`)

These hand-curated scholarly registries anchor all mint reconciliation, ruler disambiguation, chronological anomaly checks, and Sear catalog enrichment:

| File | Scope | Primary Scholarly Authorities |
|---|---|---|
| [`data/curated/mints.yaml`](../data/curated/mints.yaml) | **34** Byzantine mints across 6 geographic regions, **248** multilingual aliases & exergue mintmarks, lat/lon coordinates, Nomisma/Pleiades/Wikidata URIs | DOC I–V (Grierson / Bellinger), MIB (Hahn), Hendy (*Studies in the Byzantine Monetary Economy*), Nomisma.org |
| [`data/curated/mint_periods.yaml`](../data/curated/mint_periods.yaml) | **47** discontinuous operating spans (`498–1461 CE`), metals, officinae, authority groups (`imperial`, `successor_state`, `usurper_autonomous`, `latin_imitative`), certainty statuses | DOC, MIB, Hendy, Sear (*Byzantine Coins and Their Values*) |
| [`data/curated/emperors.yaml`](../data/curated/emperors.yaml) | **85** imperial rulers, co-emperors, usurpers, successor-state rulers (Nicaea, Thessalonica, Epiros, Trebizond), Latin Empire, and Class A–N Anonymous Folles | DOC, ODB (*Oxford Dictionary of Byzantium*) |
| [`data/curated/historical_events.yaml`](../data/curated/historical_events.yaml) | **13** monetary reforms and geopolitical shocks (`498–1453 CE`) overlaid on the timeline | DOC, Hendy |
| [`data/curated/sear_catalog.yaml`](../data/curated/sear_catalog.yaml) | Curated Sear (`SB 1–2571`) ruler ranges and high-volume exact type mappings | David R. Sear (*Byzantine Coins and Their Values*, 2nd ed.) |

---

## 2. Currently Ingested Live Sources (`37,854` Clean Records · `64,738` Physical Coins)

> Snapshot reflected in [`data/exports/mint_dashboard_data.json`](../data/exports/mint_dashboard_data.json) and [`docs/index.html`](index.html) (`36,506` dated deduplicated clusters / `61,235` dated physical coins in `498–1461 CE`).

| `source_id` | Source & Connector | Class | Clean Records | Physical Coins | Mint Mapped | Ruler Mapped | Access Method & Compliance | Coverage & Known Biases |
|---|---|---|---:|---:|---:|---:|---|---|
| **`flame`** | **Princeton FLAME** (`FLAME-database-May-2024.xlsx`) · [`flame_csv.py`](../src/byzcoins/connectors/flame_csv.py) | Archaeological / Hoard | 13,687 | 40,571 | 96% | 97% | Official open workbook from `github.com/leemordechai/FLAME` (filtered to `Dynasty_ID = 4`, Eastern Roman Empire) | Gold-standard Mediterranean circulation data with lat/lon findspots; **ends c. 750 CE** (zero Middle/Late Byzantine coverage). |
| **`ans_mantis`** | **American Numismatic Society (MANTIS)** · [`ans_mantis.py`](../src/byzcoins/connectors/ans_mantis.py) | Museum | 13,285 | 13,285 | 93% | 98% | Official Atom feed + bulk REST `apis/getNuds` (25 NUDS XMLs/request); ODbL metadata, Public Domain pre-1925 images | **100%** of ANS Byzantine Coin holdings (`498–1453 CE`). Over-weights Antioch bronze (`~24%` in 6th c.) due to Antioch excavation holdings. |
| **`cng`** | **Classical Numismatic Group (CNG)** · [`cng.py`](../src/byzcoins/connectors/cng.py) | Commercial / Auction | 7,395 | 7,395 | 99% | 94% | Embedded `viewVars` JSON lots across all 97 pages; honors `robots.txt` (`Crawl-delay: 10`). Offline `reparse cng` purged `828` non-coin/non-Byzantine noise lots. | **100%** of CNG Byzantine single-coin archive (`99.7%` metal, `99.3%` weight, `94.9%` catalog refs). Collector/auction selection skews toward high-grade gold, rare mints, and Late Byzantine issues. |
| **`wildwinds`** | **Wildwinds Byzantine Reference** · [`wildwinds.py`](../src/byzcoins/connectors/wildwinds.py) | Reference / Auction | 1,887 | 1,887 | 92% | 95% | Per-ruler `/coins/byz/<ruler>/i.html` tables across all **87 / 87** rulers; strictly honors `robots.txt` (`Crawl-delay: 30`; avoids `t.html`, `cgi`, `bigpic`, `/coins/sear/`). | Broad typological coverage indexed by Sear (`SB`) numbers all the way to Constantine XI (`1453 CE`); over-represents rare types relative to common folles. |
| **`numid`** | **NUMiD German University Coin Cabinets** · [`ikmk.py`](../src/byzcoins/connectors/ikmk.py) | Museum | 974 | 974 | 96% | 91% | Federated search on `numid.online` across `"Byzanz"` + post-1204 successor queries (`"Trapezunt"`, `"Nikaia"`, `"Lateinisches Kaiserreich"`, `"Epirus"`, `"Thessalonike"`) + canonical JSON-IKMK (`download=json_ext`). | 100% of Byzantine & successor-state results across 40+ German university cabinets (Freiburg, Köln, Marburg, Bochum, Frankfurt, Münster, etc.); high photography & metrology completeness. |
| **`ikmk`** | **Münzkabinett Berlin (IKMK)** · [`ikmk.py`](../src/byzcoins/connectors/ikmk.py) | Museum | 525 | 525 | 89% | 76% | `ikmk.smb.museum` sequential traversal across `"Byzanz"` (85 pages) + post-1204 successor queries (`"Trapezunt"` +145, `"Nikaia"`, `"Thessalonica"`, `"Epirus"`, `"Lateinisches Kaiserreich"`) + canonical JSON-IKMK (`download=json_ext`); CC BY-SA 4.0 / Public Domain. | 100% of Byzantine & Empire of Trebizond results (pre-491 CE Roman, lead seals, and Georgian/foreign imitations filtered out). |
| **`ikmk_vienna`** | **Kunsthistorisches Museum Wien (IKMK)** · [`ikmk.py`](../src/byzcoins/connectors/ikmk.py) | Museum | 51 | 51 | 88% | 82% | `www.ikmk.at` sequential traversal across `"Byzanz"` (35 pages) + `"Nikaia"` (+2) & `"Epirus"` + canonical JSON-IKMK (`download=json_ext`). | 100% of Byzantine & Nicaean results (pre-491 CE Late Roman coins filtered out). |
| **`met_museum`** | **The Metropolitan Museum of Art** · [`met_museum.py`](../src/byzcoins/connectors/met_museum.py) | Museum | 35 | 35 | 31% | 69% | Official CC0 Open Access bulk CSV (`metmuseum/openaccess` via Git LFS, 503,588 objects filtered locally). | 100% of Byzantine-era coins in the Met CC0 CSV (`100%` dated/metal, `91.4%` diameter; jewelry/pendants/weights excluded). |
| **`ikmk_winterthur`** | **Münzkabinett Winterthur (IKMK)** · [`ikmk.py`](../src/byzcoins/connectors/ikmk.py) | Museum | 11 | 11 | 100% | 82% | `www.ikmk-win.ch` across `"Byzanz"`, `"Nikaia"`, and `"Epirus"` + canonical JSON-IKMK (`download=json_ext`). | 100% of Byzantine-era results. |
| **`nomisma_lod`** | **Nomisma.org Linked Open Data Cloud** · [`nomisma_sparql.py`](../src/byzcoins/connectors/nomisma_sparql.py) | Museum / LOD | 4 | 4 | 100% | 100% | Open SPARQL endpoint (`https://nomisma.org/query`) across curated Byzantine ruler URIs. | Nomisma currently focuses on Greek/Roman type corpora (OCRE/PELLA); very few Byzantine specimens are linked yet pending the Princeton–Dumbarton Oaks Byzantine typology project. |

---

## 3. Connectors Built & Tested — Not Yet Fetched from the Cloud VM

These connectors are **implemented, unit-tested, and wired into the CLI**, but were not populated during the remote VM run for the specific environmental or credential reasons below:

| `source_id` | Source & Connector | Status | Why Not Fetched Yet | How to Fetch / Import |
|---|---|---|---|---|
| **`bnf`** | **Bibliothèque nationale de France (Cabinet des Médailles)** · [`bnf.py`](../src/byzcoins/connectors/bnf.py) | Connector ready (`byzcoins sync bnf`, `byzcoins import-bnf`) | **VM DNS/network unreachable:** `catalogue.bnf.fr`, `gallica.bnf.fr`, `data.bnf.fr`, and `api.bnf.fr` all returned `[Errno -3] Temporary failure in name resolution` from the remote cloud VM. | Run `uv run byzcoins sync bnf --limit 2000` on a local machine where `*.bnf.fr` resolves, or save SRU 1.2 XML pages locally and run `uv run byzcoins import-bnf <file.xml>`. |
| **`ebay`** | **eBay Active Retail Market (Category 4734)** · [`ebay.py`](../src/byzcoins/connectors/ebay.py) | Connector ready (`byzcoins sync ebay`) | **API credentials required:** `ebay.com/robots.txt` prohibits HTML scraping; the official eBay Buy Browse API (`api.ebay.com/buy/browse/v1/item_summary/search`) requires OAuth2 client credentials (`EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET`), which were not configured. | Register a free eBay Developers app, export `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET`, and run `uv run byzcoins sync ebay --limit 500`. |
| **`commercial_import`** (`vcoins`, `ma_shops`, `acsearch`, `sixbid`, `biddr`, `numisbids`) | **Retail Coin Shops & Multi-House Auction Aggregators** · [`commercial.py`](../src/byzcoins/connectors/commercial.py) | Importer ready (`byzcoins import-commercial`) | **Anti-scraping / Terms of Service restrictions:** `VCoins` disallows search/archive crawling in `robots.txt` and returns HTTP `403` (`awselb/2.0`); commercial aggregators (`ACSearch`, `MA-Shops`, `Sixbid`, `Biddr`) do not offer open unauthenticated bulk scraping APIs. | Export personal research CSV/JSON/JSONL lists where permitted by each platform and run `uv run byzcoins import-commercial <file.csv> --source vcoins --source-type retail`. |

---

## 4. Evaluated Sources Not Fetched / Blocked / Future Candidates

The following high-value numismatic repositories were evaluated during research and deliberately **not fetched** (with documented reasons and potential future paths):

| Source | Category | Why Not Fetched | Possible Future Path |
|---|---|---|---|
| **Dumbarton Oaks Online Catalogue (`doaks.org`)** | Museum (~12,000 Byzantine coins; DOC & Whittemore collections) | **Blocked (HTTP 403 Forbidden):** Both `robots.txt` and catalog endpoints return `403 Forbidden` to automated HTTP clients (WAF/bot protection). No public bulk download or API is currently exposed. | Watch for the upcoming **Princeton–Dumbarton Oaks Byzantine LOD / Nomisma** publication, or request an academic data export directly from Dumbarton Oaks. |
| **UK Portable Antiquities Scheme (`finds.org.uk`)** | Archaeological single finds | **Anti-bot gate (Cloudflare):** Automated HTTP clients encounter a Cloudflare verification challenge; deliberately skipped to avoid defeating anti-bot controls. | A researcher can manually download a filtered Byzantine CSV from the PAS web search in a desktop browser and import it locally via a CSV importer. |
| **NOMISMATA (`byzantine.units.it`)** | Archaeological finds (`498–1453 CE`, Univ. of Trieste) | **No public API or bulk export:** Web consultation portal only; reserved as `nomismata` in `sources` for future structured CSV ingestion. | Import via `byzcoins import-flame <file.csv> --source-id nomismata` if an academic dataset export becomes available. |
| **Met Museum REST `/search` API** | Museum | **Retired (`HTTP 410 Gone`):** `collectionapi.metmuseum.org/public/collection/v1/search` was retired on `2026-10-01`. | **Solved:** Replaced by the official CC0 bulk CSV (`metmuseum/openaccess/MetObjects.csv`) via [`met_museum.py`](../src/byzcoins/connectors/met_museum.py). |
| **IKMK.net Central Portal & Additional Partner Cabinets** (Dresden, Munich, Gotha, etc.) | Museum | **`ikmk.net` timed out** during initial probing (`ReadTimeout`). *(Broader successor-state queries `"Trapezunt"`, `"Nikaia"`, `"Thessalonike"`, `"Epirus"`, and `"Lateinisches Kaiserreich"` have already been completed across Berlin, Vienna, Winterthur, and NUMiD, adding `+171` post-1204 museum coins.)* | Add additional individual partner cabinet URLs (e.g., Dresden, Munich, Gotha) to `IKMK_PORTALS` in [`ikmk.py`](../src/byzcoins/connectors/ikmk.py). |
| **Princeton University Numismatic Collection (DPUL/Figgy)** | Museum (~3,000+ Byzantine & Antioch excavation coins) | **Not yet implemented** (prioritized ANS MANTIS, FLAME, IKMK/NUMiD, Met, CNG, and Wildwinds first). | Build a JSON-LD/IIIF connector against Princeton's open DPUL/Figgy API or harvest via Nomisma once Princeton submits its Byzantine holdings. |
| **Harvard Art Museums API** | Museum | **Requires API key** (free registration) and was deferred behind open keyless collections. | Add a REST connector using `HARVARD_ART_API_KEY`. |
| **Post-750 CE Excavation Catalogs** (Corinth, Athenian Agora, Sardis, Amorium, Pergamon, Cherson) | Archaeological (`750–1453 CE`) | **Print/PDF-only publications** (no unified open machine-readable database exists for Middle & Late Byzantine excavation finds). | Transcribe published summary tables into CSV and ingest via `byzcoins import-flame` to fill the post-750 CE archaeological gap. |

---

## 5. Known Methodological Caveats

1. **Source-class bias:** Archaeological hoards (FLAME) reflect regional circulation and burial behavior (5th–8th c.), museums reflect excavation and curatorial acquisition bias (e.g., ANS Antioch bronze), and auction archives (CNG/Wildwinds) over-represent high-grade gold, rare mints, and Late Byzantine collector rarities. Always compare strata separately in the dashboard's **Source-Class Bias Comparison** panel.
2. **Visual deduplication (`pHash`):** While `17,154` image URLs are archived and 3-tier deduplication is live (`byzcoins dedupe`), only a small sample of thumbnails is cached by default to keep disk usage modest. Running `byzcoins fetch-images` before `byzcoins dedupe` enables perceptual-hash visual matching across auction/reference/museum photos.
3. **FLAME upstream URL:** `coinage.princeton.edu` timed out from the cloud VM, so the official May 2024 workbook was fetched from FLAME's official GitHub mirror (`https://github.com/leemordechai/FLAME`).
