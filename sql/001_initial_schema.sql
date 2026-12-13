-- Byzantine Coin Research Corpus — Normalized Operational Schema (v1)
-- Designed for SQLite 3.35+ with WAL mode and foreign_keys = ON.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- ============================================================================
-- 1. Curated Reference Registry: Mints, Aliases, Operating Periods, Emperors
-- ============================================================================

CREATE TABLE IF NOT EXISTS mints (
    mint_id TEXT PRIMARY KEY,              -- canonical slug, e.g. 'constantinople', 'antioch'
    name TEXT NOT NULL,                    -- primary English scholarly name
    ancient_names_json TEXT NOT NULL DEFAULT '[]', -- JSON list of Greek/Latin historical names
    region TEXT NOT NULL,                  -- Capital & Anatolia | Balkans & Black Sea | Levant & Egypt | North Africa & Spain | Italy & Sicily | Aegean & Cyprus
    modern_country TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    principal INTEGER NOT NULL DEFAULT 0 CHECK (principal IN (0, 1)),
    nomisma_uri TEXT,
    pleiades_uri TEXT,
    wikidata_qid TEXT,
    mintmarks_json TEXT NOT NULL DEFAULT '[]', -- JSON list of canonical exergue marks
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mint_aliases (
    alias TEXT PRIMARY KEY,                -- lowercased normalized alias / spelling variant
    mint_id TEXT NOT NULL REFERENCES mints(mint_id) ON DELETE CASCADE,
    alias_type TEXT NOT NULL DEFAULT 'name' CHECK (alias_type IN ('name', 'historical', 'mintmark', 'dealer_variant'))
);

CREATE INDEX IF NOT EXISTS idx_mint_aliases_mint_id ON mint_aliases(mint_id);

CREATE TABLE IF NOT EXISTS mint_periods (
    period_id TEXT PRIMARY KEY,            -- e.g. 'thessalonica_1_early', 'thessalonica_2_komnenian'
    mint_id TEXT NOT NULL REFERENCES mints(mint_id) ON DELETE CASCADE,
    start_year INTEGER NOT NULL,           -- CE year (inclusive)
    end_year INTEGER NOT NULL,             -- CE year (inclusive)
    date_precision TEXT NOT NULL DEFAULT 'exact' CHECK (date_precision IN ('exact', 'circa', 'decade', 'reign')),
    authority_group TEXT NOT NULL DEFAULT 'imperial' CHECK (
        authority_group IN ('imperial', 'successor_state', 'usurper_autonomous', 'latin_imitative')
    ),
    authority_label TEXT NOT NULL DEFAULT 'Byzantine Empire',
    metals_json TEXT NOT NULL DEFAULT '[]', -- JSON list: AV, AR, AE, EL, BI
    officina_count INTEGER,                 -- max known officinae in this span (NULL if unknown/N/A)
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (
        status IN ('confirmed', 'probable', 'disputed', 'mobile_emergency', 'dismissed')
    ),
    citations_json TEXT NOT NULL DEFAULT '[]', -- JSON list of scholarly refs (DOC, Hendy 1985, MIB, Sear)
    notes TEXT NOT NULL DEFAULT '',
    CHECK (start_year <= end_year)
);

CREATE INDEX IF NOT EXISTS idx_mint_periods_mint_years ON mint_periods(mint_id, start_year, end_year);
CREATE INDEX IF NOT EXISTS idx_mint_periods_authority ON mint_periods(authority_group, status);

CREATE TABLE IF NOT EXISTS emperors (
    ruler_id TEXT PRIMARY KEY,             -- e.g. 'anastasius_i', 'justinian_i'
    name TEXT NOT NULL,
    dynasty TEXT NOT NULL,
    reign_start INTEGER NOT NULL,
    reign_end INTEGER NOT NULL,
    authority_group TEXT NOT NULL DEFAULT 'imperial' CHECK (
        authority_group IN ('imperial', 'successor_state', 'usurper_autonomous', 'latin_imitative')
    ),
    nomisma_uri TEXT,
    notes TEXT NOT NULL DEFAULT '',
    CHECK (reign_start <= reign_end)
);

CREATE INDEX IF NOT EXISTS idx_emperors_reign ON emperors(reign_start, reign_end);

CREATE TABLE IF NOT EXISTS historical_events (
    event_id TEXT PRIMARY KEY,
    year INTEGER NOT NULL,
    end_year INTEGER,
    label TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('monetary_reform', 'territorial_gain', 'territorial_loss', 'political_shock')),
    description TEXT NOT NULL DEFAULT ''
);

-- ============================================================================
-- 2. Incremental Ingestion Tracking (Ready for Phase 2+ Collectors)
-- ============================================================================

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,            -- e.g. 'ans_mantis', 'ikmk', 'doaks', 'nomismata', 'flame', 'wildwinds'
    name TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('museum', 'excavation', 'hoard', 'auction', 'retail', 'reference')),
    base_url TEXT,
    license TEXT,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'completed', 'failed', 'partial')),
    records_fetched INTEGER NOT NULL DEFAULT 0,
    records_inserted INTEGER NOT NULL DEFAULT 0,
    records_updated INTEGER NOT NULL DEFAULT 0,
    records_unchanged INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_ingestion_runs_source ON ingestion_runs(source_id, started_at DESC);

CREATE TABLE IF NOT EXISTS source_watermarks (
    source_id TEXT PRIMARY KEY REFERENCES sources(source_id) ON DELETE CASCADE,
    cursor_value TEXT,
    last_modified_http TEXT,
    last_successful_run_id INTEGER REFERENCES ingestion_runs(run_id),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- ============================================================================
-- 3. Detailed Specimen Records, Catalog Refs, Images & Deduplication Clusters
-- ============================================================================

CREATE TABLE IF NOT EXISTS specimen_clusters (
    cluster_id TEXT PRIMARY KEY,
    canonical_coin_id INTEGER,
    match_method TEXT NOT NULL CHECK (match_method IN ('singleton', 'accession_exact', 'lot_exact', 'metrology_phash', 'manual')),
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS coin_records (
    coin_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    source_record_id TEXT NOT NULL,
    source_url TEXT,
    raw_payload_sha256 TEXT,               -- foreign pointer into raw_archive.sqlite
    cluster_id TEXT REFERENCES specimen_clusters(cluster_id),

    -- Provenance & market metadata
    institution_or_dealer TEXT,
    accession_or_lot_no TEXT,
    sale_date TEXT,
    price_amount REAL,
    price_currency TEXT,
    price_usd REAL,
    listing_status TEXT,
    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    -- Numismatic attribution
    mint_id TEXT REFERENCES mints(mint_id),
    mint_raw TEXT,
    mint_certainty TEXT NOT NULL DEFAULT 'unknown' CHECK (
        mint_certainty IN ('confirmed', 'probable', 'uncertain', 'inferred_from_ref', 'unattributed', 'unknown')
    ),
    officina TEXT,
    ruler_id TEXT REFERENCES emperors(ruler_id),
    ruler_raw TEXT,
    co_rulers_json TEXT NOT NULL DEFAULT '[]',
    authority_group TEXT NOT NULL DEFAULT 'imperial',
    denomination TEXT,
    metal TEXT CHECK (metal IN ('AV', 'AR', 'AE', 'EL', 'BI', 'PB', 'UNKNOWN') OR metal IS NULL),

    -- Chronology
    date_from INTEGER,
    date_to INTEGER,
    regnal_year INTEGER,
    indiction_year INTEGER,
    date_certainty TEXT NOT NULL DEFAULT 'unknown' CHECK (
        date_certainty IN ('exact_year', 'reign', 'circa', 'inferred_from_ref', 'unknown')
    ),

    -- Metrology & iconography
    weight_g REAL,
    diameter_mm REAL,
    die_axis_deg INTEGER,
    obverse_legend TEXT,
    obverse_desc TEXT,
    reverse_legend TEXT,
    reverse_desc TEXT,
    mintmark_raw TEXT,
    overstrike_notes TEXT,
    countermarks TEXT,
    grade TEXT,

    -- Archaeological provenance (when known)
    findspot_name TEXT,
    findspot_lat REAL,
    findspot_lon REAL,
    hoard_id TEXT,

    -- Catch-all structured metadata
    extra_json TEXT NOT NULL DEFAULT '{}',

    UNIQUE (source_id, source_record_id),
    CHECK (date_from IS NULL OR date_to IS NULL OR date_from <= date_to)
);

CREATE INDEX IF NOT EXISTS idx_coins_mint_dates ON coin_records(mint_id, date_from, date_to);
CREATE INDEX IF NOT EXISTS idx_coins_metal_source ON coin_records(metal, source_id);
CREATE INDEX IF NOT EXISTS idx_coins_ruler ON coin_records(ruler_id);
CREATE INDEX IF NOT EXISTS idx_coins_cluster ON coin_records(cluster_id);

CREATE TABLE IF NOT EXISTS coin_catalog_refs (
    coin_id INTEGER NOT NULL REFERENCES coin_records(coin_id) ON DELETE CASCADE,
    catalog TEXT NOT NULL,                 -- DOC, SB, MIB, BMC, BN, CLBC, Ratto, etc.
    reference_no TEXT NOT NULL,            -- normalized number, e.g. '163', 'I 37a'
    raw_citation TEXT,
    PRIMARY KEY (coin_id, catalog, reference_no)
);

CREATE INDEX IF NOT EXISTS idx_catalog_refs_lookup ON coin_catalog_refs(catalog, reference_no);

CREATE TABLE IF NOT EXISTS coin_images (
    image_id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin_id INTEGER NOT NULL REFERENCES coin_records(coin_id) ON DELETE CASCADE,
    side TEXT NOT NULL DEFAULT 'both' CHECK (side IN ('obv', 'rev', 'both', 'edge', 'detail')),
    image_url TEXT,
    local_thumb_path TEXT,
    image_sha256 TEXT,
    phash TEXT,
    width_px INTEGER,
    height_px INTEGER
);

CREATE INDEX IF NOT EXISTS idx_coin_images_coin ON coin_images(coin_id);
CREATE INDEX IF NOT EXISTS idx_coin_images_phash ON coin_images(phash);

-- Full-text search across legends, descriptions, and raw strings
CREATE VIRTUAL TABLE IF NOT EXISTS coin_records_fts USING fts5(
    mint_raw,
    ruler_raw,
    denomination,
    obverse_legend,
    obverse_desc,
    reverse_legend,
    reverse_desc,
    mintmark_raw,
    content='coin_records',
    content_rowid='coin_id'
);

CREATE TRIGGER IF NOT EXISTS coin_records_ai AFTER INSERT ON coin_records BEGIN
    INSERT INTO coin_records_fts(
        rowid, mint_raw, ruler_raw, denomination,
        obverse_legend, obverse_desc, reverse_legend, reverse_desc, mintmark_raw
    ) VALUES (
        new.coin_id, new.mint_raw, new.ruler_raw, new.denomination,
        new.obverse_legend, new.obverse_desc, new.reverse_legend, new.reverse_desc, new.mintmark_raw
    );
END;

CREATE TRIGGER IF NOT EXISTS coin_records_ad AFTER DELETE ON coin_records BEGIN
    INSERT INTO coin_records_fts(
        coin_records_fts, rowid, mint_raw, ruler_raw, denomination,
        obverse_legend, obverse_desc, reverse_legend, reverse_desc, mintmark_raw
    ) VALUES (
        'delete', old.coin_id, old.mint_raw, old.ruler_raw, old.denomination,
        old.obverse_legend, old.obverse_desc, old.reverse_legend, old.reverse_desc, old.mintmark_raw
    );
END;

CREATE TRIGGER IF NOT EXISTS coin_records_au AFTER UPDATE ON coin_records BEGIN
    INSERT INTO coin_records_fts(
        coin_records_fts, rowid, mint_raw, ruler_raw, denomination,
        obverse_legend, obverse_desc, reverse_legend, reverse_desc, mintmark_raw
    ) VALUES (
        'delete', old.coin_id, old.mint_raw, old.ruler_raw, old.denomination,
        old.obverse_legend, old.obverse_desc, old.reverse_legend, old.reverse_desc, old.mintmark_raw
    );
    INSERT INTO coin_records_fts(
        rowid, mint_raw, ruler_raw, denomination,
        obverse_legend, obverse_desc, reverse_legend, reverse_desc, mintmark_raw
    ) VALUES (
        new.coin_id, new.mint_raw, new.ruler_raw, new.denomination,
        new.obverse_legend, new.obverse_desc, new.reverse_legend, new.reverse_desc, new.mintmark_raw
    );
END;
