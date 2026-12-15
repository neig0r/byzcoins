"""Typer CLI for the byzcoins incremental research corpus."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from byzcoins.analytics import compute_aoristic_series, compute_era_benchmarks, load_deduplicated_specimens
from byzcoins.config import ProjectPaths
from byzcoins.connectors.ans_mantis import reparse_ans_mantis, sync_ans_mantis
from byzcoins.connectors.bnf import import_bnf_sru_xml, sync_bnf
from byzcoins.connectors.cng import reparse_cng, sync_cng
from byzcoins.connectors.commercial import import_commercial_file
from byzcoins.connectors.ebay import sync_ebay
from byzcoins.connectors.excavation import import_excavation_path
from byzcoins.connectors.flame_csv import import_flame_csv, import_flame_xlsx
from byzcoins.connectors.ikmk import IKMK_PORTALS, reparse_ikmk, sync_ikmk
from byzcoins.connectors.met_museum import import_met_csv
from byzcoins.connectors.nomisma_sparql import sync_nomisma_sparql
from byzcoins.connectors.nomismata import import_nomismata_zenodo, reparse_nomismata_mints
from byzcoins.connectors.sardis import sync_sardis
from byzcoins.connectors.wildwinds import import_wildwinds_txt, sync_wildwinds
from byzcoins.db import init_databases, open_db
from byzcoins.dedupe import run_deduplication
from byzcoins.enrich import enrich_corpus_from_sear
from byzcoins.export_dashboard import export_dashboard
from byzcoins.export_timeline import export_timeline_html, export_timeline_json
from byzcoins.images import fetch_missing_images
from byzcoins.qa import build_qa_report
from byzcoins.reconcile import resolve_mint, resolve_ruler
from byzcoins.seed import seed_curated_database
from byzcoins.validate import validate_database

app = typer.Typer(
    name="byzcoins",
    help="Incremental local-first research corpus & timeline toolkit for Byzantine mints and coinage.",
    no_args_is_help=True,
)
console = Console()


def _paths(root: Path | None) -> ProjectPaths:
    return ProjectPaths.from_root(root)


@app.command("init-db")
def cmd_init_db(
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Initialize coins.sqlite and raw_archive.sqlite schemas idempotently."""
    paths = _paths(root)
    res = init_databases(paths)
    console.print(f"[green]Initialized databases in[/green] {paths.storage_dir}")
    console.print(f"  coins.sqlite migrated: {res['coins_db_migrated']}")
    console.print(f"  raw_archive.sqlite migrated: {res['raw_archive_migrated']}")


@app.command("seed")
def cmd_seed(
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Seed or update curated Byzantine mints, periods, emperors, events, and source registry."""
    paths = _paths(root)
    counts = seed_curated_database(paths)
    table = Table(title="Curated Seed Summary")
    table.add_column("Table", style="cyan")
    table.add_column("Rows Upserted", justify="right", style="green")
    for key, val in counts.items():
        table.add_row(key, str(val))
    console.print(table)


@app.command("validate")
def cmd_validate(
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Validate curated YAML and SQLite referential/chronological integrity."""
    paths = _paths(root)
    report = validate_database(paths)
    if report.warnings:
        console.print(f"[yellow]Warnings ({len(report.warnings)}):[/yellow]")
        for w in report.warnings:
            console.print(f"  - {w}")
    if report.errors:
        console.print(f"[red]Errors ({len(report.errors)}):[/red]")
        for e in report.errors:
            console.print(f"  - {e}")
        raise typer.Exit(code=1)
    console.print("[green]Validation passed with 0 errors.[/green]")


@app.command("stats")
def cmd_stats(
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Show current local database row counts and file sizes."""
    paths = _paths(root)
    if not paths.coins_db.exists():
        console.print("[red]Database not initialized. Run `byzcoins seed` first.[/red]")
        raise typer.Exit(code=1)

    with open_db(paths.coins_db) as conn:
        tables = [
            "mints",
            "mint_aliases",
            "mint_periods",
            "emperors",
            "historical_events",
            "sources",
            "ingestion_runs",
            "coin_records",
            "coin_catalog_refs",
            "coin_images",
            "specimen_clusters",
        ]
        t = Table(title="Byzantine Coin Corpus Stats")
        t.add_column("Table", style="cyan")
        t.add_column("Count", justify="right", style="bold")
        for tbl in tables:
            cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            t.add_row(tbl, f"{cnt:,}")
        console.print(t)

    coins_kb = paths.coins_db.stat().st_size / 1024
    raw_kb = (
        paths.raw_archive_db.stat().st_size / 1024 if paths.raw_archive_db.exists() else 0.0
    )
    raw_cnt = 0
    if paths.raw_archive_db.exists():
        with open_db(paths.raw_archive_db) as raw_conn:
            raw_cnt = raw_conn.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0]
    console.print(
        f"Disk footprint: coins.sqlite = {coins_kb:.1f} KB | "
        f"raw_archive.sqlite = {raw_kb:.1f} KB ({raw_cnt:,} unique compressed payloads)"
    )


@app.command("list-mints")
def cmd_list_mints(
    region: Optional[str] = typer.Option(None, help="Filter by geographic region."),
    year: Optional[int] = typer.Option(None, help="Filter to mints active in a specific CE year."),
    authority: Optional[str] = typer.Option(
        None,
        help="Filter by authority_group (imperial, successor_state, usurper_autonomous, latin_imitative).",
    ),
    include_dismissed: bool = typer.Option(False, help="Include dismissed legacy attributions."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """List curated Byzantine mints and their operating periods."""
    paths = _paths(root)
    with open_db(paths.coins_db) as conn:
        sql = """
            SELECT m.mint_id, m.name, m.region, m.principal, m.mintmarks_json,
                   p.start_year, p.end_year, p.metals_json, p.authority_group, p.status
            FROM mints m
            JOIN mint_periods p ON p.mint_id = m.mint_id
            WHERE 1=1
        """
        params: list[object] = []
        if not include_dismissed:
            sql += " AND p.status != 'dismissed'"
        if region:
            sql += " AND lower(m.region) LIKE ?"
            params.append(f"%{region.lower()}%")
        if authority:
            sql += " AND p.authority_group = ?"
            params.append(authority)
        if year is not None:
            sql += " AND p.start_year <= ? AND p.end_year >= ?"
            params.extend([year, year])
        sql += " ORDER BY m.region, m.principal DESC, p.start_year, m.name"
        rows = conn.execute(sql, params).fetchall()

    table = Table(title=f"Byzantine Mint Periods ({len(rows)} matching)")
    table.add_column("Mint", style="bold")
    table.add_column("Region", style="cyan")
    table.add_column("Years", justify="right")
    table.add_column("Metals")
    table.add_column("Authority")
    table.add_column("Status")
    table.add_column("Marks")

    for r in rows:
        label = f"★ {r['name']}" if r["principal"] else r["name"]
        marks = ", ".join(json.loads(r["mintmarks_json"])[:3])
        metals = "/".join(json.loads(r["metals_json"]))
        table.add_row(
            label,
            r["region"],
            f"{r['start_year']}–{r['end_year']}",
            metals,
            r["authority_group"],
            r["status"],
            marks,
        )
    console.print(table)


@app.command("resolve-mint")
def cmd_resolve_mint(
    query: str = typer.Argument(..., help="Raw mint string, exergue mintmark, or Nomisma URI."),
    year: Optional[int] = typer.Option(None, help="Optional coin year (CE) for contextual matching."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Test canonical mint reconciliation against the local registry."""
    paths = _paths(root)
    with open_db(paths.coins_db) as conn:
        match = resolve_mint(conn, query, year=year)
    if match is None:
        console.print(f"[red]No match found for:[/red] {query!r}")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Matched:[/green] {match.mint_name} (`{match.mint_id}`) "
        f"| via={match.match_type} | confidence={match.confidence:.2f}"
        + (
            f" | active_in_{year}={match.period_match}"
            if match.period_match is not None
            else ""
        )
    )


@app.command("resolve-ruler")
def cmd_resolve_ruler(
    query: str = typer.Argument(..., help="Raw ruler name or Nomisma URI."),
    year: Optional[int] = typer.Option(None, help="Optional coin year (CE) for disambiguation."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Test canonical emperor reconciliation against the local registry."""
    paths = _paths(root)
    with open_db(paths.coins_db) as conn:
        nom_uri = query if "nomisma.org/id/" in query.lower() else None
        match = resolve_ruler(conn, "" if nom_uri else query, nomisma_uri=nom_uri, year=year)
    if match is None:
        console.print(f"[red]No ruler match found for:[/red] {query!r}")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Matched:[/green] {match.ruler_name} (`{match.ruler_id}`) "
        f"| via={match.match_type} | confidence={match.confidence:.2f}"
    )


@app.command("sync")
def cmd_sync(
    source: str = typer.Argument(
        ...,
        help="Source to sync incrementally: ans_mantis | ikmk | ikmk_vienna | ikmk_winterthur | numid | bnf | nomisma_lod | cng | wildwinds | ebay",
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max records to process in this batch."),
    max_rulers: int = typer.Option(15, "--max-rulers", help="Max ruler pages per batch (wildwinds)."),
    delay: Optional[float] = typer.Option(None, help="Polite delay in seconds (defaults to each source's robots.txt Crawl-delay)."),
    workers: int = typer.Option(1, "--workers", "-w", help="Polite concurrent fetch workers (1–6 ans_mantis; 1–4 ikmk/numid)."),
    resume: bool = typer.Option(True, "--resume/--from-start", help="Resume from saved watermark."),
    start_offset: Optional[int] = typer.Option(None, help="Explicit start offset override (ans_mantis)."),
    refresh: bool = typer.Option(False, help="Re-fetch records already present locally."),
    query: Optional[str] = typer.Option(None, help="Override upstream search query (or ruler filter for wildwinds)."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Incrementally harvest Byzantine coins from open museum, auction, or API sources."""
    paths = _paths(root)
    seed_curated_database(paths)

    def _prog(done: int, total: int, msg: str) -> None:
        if done == 1 or done % 50 == 0 or done == total:
            console.print(f"  [{done}/{total}] {msg}")

    if source == "ans_mantis":
        kwargs = dict(
            limit=limit,
            delay_s=delay if delay is not None else 0.2,
            workers=workers,
            resume=resume,
            start_offset_override=start_offset,
            refresh_existing=refresh,
            on_progress=_prog,
        )
        if query:
            kwargs["query"] = query
        stats = sync_ans_mantis(paths, **kwargs)
    elif source in IKMK_PORTALS:
        kwargs = dict(
            portal=source,
            limit=limit,
            delay_s=delay if delay is not None else 0.2,
            workers=workers,
            resume=resume,
            refresh_existing=refresh,
            on_progress=_prog,
        )
        if query:
            kwargs["query"] = query
        stats = sync_ikmk(paths, **kwargs)
    elif source == "bnf":
        kwargs = dict(
            limit=limit,
            delay_s=delay if delay is not None else 0.5,
            resume=resume,
            refresh_existing=refresh,
            on_progress=_prog,
        )
        if query:
            kwargs["query"] = query
        stats = sync_bnf(paths, **kwargs)
    elif source == "nomisma_lod":
        stats = sync_nomisma_sparql(
            paths,
            limit=limit,
            delay_s=delay if delay is not None else 0.3,
            resume=resume,
            on_progress=_prog,
        )
    elif source == "cng":
        kwargs = dict(
            limit=limit,
            delay_s=delay if delay is not None else 10.5,
            resume=resume,
            refresh_existing=refresh,
            on_progress=_prog,
        )
        if query:
            kwargs["query"] = query
        stats = sync_cng(paths, **kwargs)
    elif source == "wildwinds":
        kwargs = dict(
            limit=limit,
            max_rulers=max_rulers,
            delay_s=delay if delay is not None else 30.5,
            resume=resume,
            refresh_existing=refresh,
            on_progress=_prog,
        )
        if query:
            kwargs["ruler_filter"] = query
        stats = sync_wildwinds(paths, **kwargs)
    elif source == "ebay":
        kwargs = dict(
            limit=limit,
            delay_s=delay if delay is not None else 0.25,
            resume=resume,
            refresh_existing=refresh,
            on_progress=_prog,
        )
        if query:
            kwargs["query"] = query
        stats = sync_ebay(paths, **kwargs)
    elif source == "sardis_m13":
        stats = sync_sardis(
            paths,
            limit=limit,
            delay_s=delay if delay is not None else 0.2,
            workers=workers,
            resume=resume,
            on_progress=_prog,
        )
    else:
        console.print(
            "[red]Unknown sync source "
            f"'{source}'. Choose: ans_mantis, {', '.join(sorted(IKMK_PORTALS))}, bnf, nomisma_lod, sardis_m13, cng, wildwinds, ebay.[/red]"
        )
        raise typer.Exit(code=1)

    t = Table(title=f"Incremental Sync Summary: {source} (run #{stats.run_id})")
    t.add_column("Metric", style="cyan")
    t.add_column("Value", justify="right", style="bold")
    t.add_row("Records processed", str(stats.records_fetched))
    t.add_row("Inserted", f"[green]{stats.records_inserted}[/green]")
    t.add_row("Updated", f"[yellow]{stats.records_updated}[/yellow]")
    t.add_row("Unchanged / skipped", str(stats.records_unchanged))
    t.add_row("Errors", f"[red]{stats.errors}[/red]" if stats.errors else "0")
    t.add_row("Saved watermark cursor", str(stats.cursor_end or "—"))
    console.print(t)


@app.command("import-flame")
def cmd_import_flame(
    input_path: Path = typer.Argument(..., help="Path to FLAME .xlsx workbook or CoinGroups .csv file."),
    hoards: Optional[Path] = typer.Option(None, help="Optional FLAME Hoards CSV (for CSV mode)."),
    mints: Optional[Path] = typer.Option(None, help="Optional FLAME Mints CSV (for CSV mode)."),
    source_id: str = typer.Option("flame", help="Source ID tag (e.g., flame or nomismata)."),
    all_eras: bool = typer.Option(False, help="Do not filter to Byzantine / 491–1465 CE."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Import a local FLAME Excel workbook (.xlsx) or archaeological CSV dataset incrementally."""
    paths = _paths(root)
    seed_curated_database(paths)
    if input_path.suffix.lower() in (".xlsx", ".xlsm"):
        stats = import_flame_xlsx(
            paths,
            xlsx_path=input_path,
            source_id=source_id,
            byzantine_only=not all_eras,
        )
    else:
        stats = import_flame_csv(
            paths,
            coin_groups_csv=input_path,
            hoards_csv=hoards,
            mints_csv=mints,
            source_id=source_id,
            byzantine_era_only=not all_eras,
        )
    console.print(
        f"[green]Import complete (run #{stats.run_id}):[/green] "
        f"fetched={stats.records_fetched:,}, inserted={stats.records_inserted:,}, "
        f"updated={stats.records_updated:,}, unchanged={stats.records_unchanged:,}, errors={stats.errors}"
    )


@app.command("import-excavation")
def cmd_import_excavation(
    input_path: Path = typer.Argument(..., help="Path to an excavation summary/specimen CSV file or directory of CSVs."),
    source_id: str = typer.Option("excavation_csv", help="Source ID tag (e.g., excavation_corinth, excavation_agora, nomismata)."),
    source_name: Optional[str] = typer.Option(None, help="Optional human-readable source name."),
    min_year: int = typer.Option(750, help="Minimum end year (CE) to ingest (default 750 avoids double-counting FLAME 498–750 CE)."),
    max_year: int = typer.Option(1465, help="Maximum start year (CE) to ingest."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Import published archaeological excavation coin CSVs (specimen-level or summary-table quantities)."""
    paths = _paths(root)
    seed_curated_database(paths)
    results = import_excavation_path(
        paths,
        input_path=input_path,
        source_id=source_id,
        source_name=source_name,
        min_year=min_year,
        max_year=max_year,
    )
    for fpath, st in results:
        console.print(
            f"[green]Excavation import ({fpath.name}, run #{st.run_id}):[/green] "
            f"rows={st.records_fetched:,}, inserted={st.records_inserted:,}, "
            f"updated={st.records_updated:,}, skipped/unchanged={st.records_unchanged:,}, errors={st.errors}"
        )


@app.command("import-nomismata")
def cmd_import_nomismata(
    zip_path: Path = typer.Argument(..., help="Path to NOMISMATA Zenodo ZIP archive (DOI: 10.5281/zenodo.17989014)."),
    min_year: int = typer.Option(750, help="Minimum end year (CE) to ingest (default 750 avoids double-counting FLAME 498–750 CE)."),
    max_year: int = typer.Option(1465, help="Maximum start year (CE) to ingest."),
    exclude_thompson_agora: bool = typer.Option(
        True,
        "--exclude-thompson-agora/--include-thompson-agora",
        help="Skip Thompson 1954 Agora II rows to avoid duplicating data/curated/excavations/ (which has modern DOC IV mints).",
    ),
    exclude_evans_sardis: bool = typer.Option(
        True,
        "--exclude-evans-sardis/--include-evans-sardis",
        help="Skip DeRose Evans 2018 Sardis M13 rows to avoid duplicating sardis_m13.",
    ),
    include_bulgarian_imitative: bool = typer.Option(
        False,
        help="Also include Bulgarian imitative coinage (non-imperial imitations).",
    ),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Import geocoded archaeological Byzantine coin finds from a NOMISMATA Zenodo CC-BY-4.0 ZIP release."""
    paths = _paths(root)
    seed_curated_database(paths)
    stats = import_nomismata_zenodo(
        paths,
        zip_path=zip_path,
        min_year=min_year,
        max_year=max_year,
        exclude_thompson_agora=exclude_thompson_agora,
        exclude_evans_sardis=exclude_evans_sardis,
        include_bulgarian_imitative=include_bulgarian_imitative,
    )
    console.print(
        f"[green]NOMISMATA import complete (run #{stats.run_id}):[/green] "
        f"groups={stats.records_fetched:,}, inserted={stats.records_inserted:,}, "
        f"updated={stats.records_updated:,}, unchanged={stats.records_unchanged:,}, errors={stats.errors}"
    )
    if stats.cursor_end:
        console.print(f"  Summary: {stats.cursor_end}")


@app.command("import-commercial")
def cmd_import_commercial(
    input_path: Path = typer.Argument(..., help="Path to commercial shop/auction CSV, JSON, or JSONL file."),
    source_id: str = typer.Option("commercial_import", help="Source ID (e.g., vcoins, ma_shops, cng, numisbids)."),
    source_type: str = typer.Option("auction", help="Source type: auction | retail | reference"),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Import commercial coin shop or auction archive exports with prose parsing & Sear enrichment."""
    paths = _paths(root)
    seed_curated_database(paths)
    stats = import_commercial_file(
        paths, input_path=input_path, source_id=source_id, source_type=source_type
    )
    console.print(
        f"[green]Commercial import complete (run #{stats.run_id}):[/green] "
        f"fetched={stats.records_fetched:,}, inserted={stats.records_inserted:,}, "
        f"updated={stats.records_updated:,}, unchanged={stats.records_unchanged:,}, errors={stats.errors}"
    )


@app.command("import-wildwinds")
def cmd_import_wildwinds(
    txt_path: Path = typer.Argument(..., help="Path to Wildwinds Byzantine .txt catalog file."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Import a local Wildwinds Byzantine text catalog dump incrementally."""
    paths = _paths(root)
    seed_curated_database(paths)
    stats = import_wildwinds_txt(paths, txt_path=txt_path)
    console.print(
        f"[green]Wildwinds import complete (run #{stats.run_id}):[/green] "
        f"fetched={stats.records_fetched:,}, inserted={stats.records_inserted:,}, "
        f"updated={stats.records_updated:,}, unchanged={stats.records_unchanged:,}, errors={stats.errors}"
    )


@app.command("import-met")
def cmd_import_met(
    csv_path: Path = typer.Argument(..., help="Path to Met Open Access MetObjects.csv file."),
    all_eras: bool = typer.Option(False, help="Do not restrict to 491–1465 CE."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Filter and import Byzantine coins from the Met Museum Open Access CC0 CSV."""
    paths = _paths(root)
    seed_curated_database(paths)
    stats = import_met_csv(paths, csv_path=csv_path, byzantine_era_only=not all_eras)
    console.print(
        f"[green]Met Museum import complete (run #{stats.run_id}):[/green] "
        f"fetched={stats.records_fetched:,}, inserted={stats.records_inserted:,}, "
        f"updated={stats.records_updated:,}, unchanged={stats.records_unchanged:,}, errors={stats.errors}"
    )


@app.command("import-bnf")
def cmd_import_bnf(
    xml_path: Path = typer.Argument(..., help="Path to a saved BnF SRU 1.2 XML response file."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Import Byzantine coins from a locally saved BnF Catalogue Général / Gallica SRU XML file."""
    paths = _paths(root)
    seed_curated_database(paths)
    stats = import_bnf_sru_xml(paths, xml_path=xml_path)
    console.print(
        f"[green]BnF SRU XML import complete (run #{stats.run_id}):[/green] "
        f"fetched={stats.records_fetched:,}, inserted={stats.records_inserted:,}, "
        f"updated={stats.records_updated:,}, unchanged={stats.records_unchanged:,}, errors={stats.errors}"
    )


@app.command("enrich")
def cmd_enrich(
    source: Optional[str] = typer.Option(None, help="Restrict Sear SB enrichment to one source_id."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Enrich incomplete coin records from curated Sear (SB) typology references."""
    paths = _paths(root)
    res = enrich_corpus_from_sear(paths, source_id=source)
    t = Table(title="Sear (SB) Reference Enrichment Summary")
    t.add_column("Metric", style="cyan")
    t.add_column("Count", justify="right", style="bold")
    for k, v in res.items():
        t.add_row(k, f"{v:,}")
    console.print(t)


@app.command("fetch-images")
def cmd_fetch_images(
    source: Optional[str] = typer.Option(None, help="Restrict image caching to one source_id."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max images to cache as 400px WebP + pHash."),
    delay: float = typer.Option(0.15, help="Polite delay in seconds between downloads."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Cache remote coin photos locally as SHA-256 deduplicated 400px WebP thumbnails and compute pHashes."""
    paths = _paths(root)

    def _prog(done: int, total: int, msg: str) -> None:
        if done == 1 or done % 20 == 0 or done == total:
            console.print(f"  [{done}/{total}] {msg}")

    res = fetch_missing_images(
        paths, source_id=source, limit=limit, delay_s=delay, on_progress=_prog
    )
    console.print(
        f"[green]Image caching complete:[/green] processed={res['processed']}, "
        f"cached={res['cached']}, errors={res['errors']}"
    )


@app.command("dedupe")
def cmd_dedupe(
    dry_run: bool = typer.Option(False, help="Preview clusters without writing to SQLite."),
    weight_tol: float = typer.Option(0.06, help="Weight tolerance in grams for resale matching."),
    diameter_tol: float = typer.Option(0.6, help="Diameter tolerance in mm for resale matching."),
    phash_max_dist: int = typer.Option(8, help="Max 64-bit pHash Hamming distance for resale matching."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Run 3-tier cross-source & commercial resale deduplication (accession, lot/SHA, metrology+pHash)."""
    paths = _paths(root)
    res = run_deduplication(
        paths,
        weight_tol_g=weight_tol,
        diameter_tol_mm=diameter_tol,
        phash_max_dist=phash_max_dist,
        dry_run=dry_run,
    )
    t = Table(title="Deduplication Summary" + (" (DRY RUN)" if dry_run else ""))
    t.add_column("Metric", style="cyan")
    t.add_column("Value", justify="right", style="bold")
    t.add_row("Total coin records", f"{res.total_coins:,}")
    t.add_row("Unique physical clusters", f"{res.total_clusters:,}")
    t.add_row("Multi-record clusters", f"{res.merged_clusters:,}")
    t.add_row("Duplicate sightings linked", f"{res.duplicate_records_linked:,}")
    for method, cnt in sorted(res.merges_by_method.items()):
        t.add_row(f"  merges via {method}", f"{cnt:,}")
    console.print(t)

    if res.sample_clusters:
        console.print("[cyan]Sample merged clusters:[/cyan]")
        for cl in res.sample_clusters[:8]:
            console.print(
                f"  - {cl['cluster_id']} ({cl['method']}, conf={cl['confidence']:.2f}, n={cl['size']}): "
                + ", ".join(cl["members"])
            )


@app.command("reparse")
def cmd_reparse(
    source: str = typer.Argument(
        ..., help="Archived source to re-parse offline: ans_mantis | ikmk | ikmk_vienna | ikmk_winterthur | numid | cng | nomismata"
    ),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Re-parse locally archived raw payloads offline without hitting upstream servers."""
    paths = _paths(root)
    if source == "ans_mantis":
        res = reparse_ans_mantis(paths)
    elif source in IKMK_PORTALS:
        res = reparse_ikmk(paths, portal=source)
    elif source == "cng":
        res = reparse_cng(paths)
    elif source == "nomismata":
        res = reparse_nomismata_mints(paths)
    else:
        console.print(
            f"[red]Offline reparse supports: ans_mantis, {', '.join(sorted(IKMK_PORTALS))}, cng, nomismata (got '{source}').[/red]"
        )
        raise typer.Exit(code=1)
    extra_parts = []
    if "purged_noise" in res:
        extra_parts.append(f"purged_noise={res['purged_noise']}")
    if "recovered_physical" in res:
        extra_parts.append(f"recovered_physical={res['recovered_physical']:,}")
    extra_str = (", " + ", ".join(extra_parts)) if extra_parts else ""
    console.print(
        f"[green]Offline reparse ({source}):[/green] reparsed={res['reparsed']:,}{extra_str}, errors={res['errors']}"
    )
    if res.get("by_rule_physical"):
        for rule, cnt in res["by_rule_physical"].items():
            console.print(f"  - {rule}: {cnt:,} coins")


@app.command("qa")
def cmd_qa(
    source: Optional[str] = typer.Option(None, help="Restrict QA report to one source_id."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Run a data quality, attribution coverage, and anomaly audit on ingested coins."""
    paths = _paths(root)
    rep = build_qa_report(paths, source_id=source)

    console.print(f"\n[bold]Corpus QA Audit[/bold] — Total coins: [cyan]{rep.total_coins:,}[/cyan]")
    if rep.total_coins == 0:
        console.print("[yellow]No coin records ingested yet. Run `byzcoins sync ans_mantis --limit 30`.[/yellow]")
        return

    src_t = Table(title="Coverage by Source")
    src_t.add_column("Source", style="cyan")
    src_t.add_column("Type")
    src_t.add_column("Coins", justify="right")
    src_t.add_column("Mint Mapped", justify="right")
    src_t.add_column("Ruler Mapped", justify="right")
    for r in rep.by_source:
        src_t.add_row(
            r["source_id"],
            r["source_type"],
            str(r["cnt"]),
            f"{r['mint_mapped']} ({100.0 * r['mint_mapped'] / r['cnt']:.0f}%)",
            f"{r['ruler_mapped']} ({100.0 * r['ruler_mapped'] / r['cnt']:.0f}%)",
        )
    console.print(src_t)

    cov_t = Table(title="Field Completeness")
    cov_t.add_column("Field", style="cyan")
    cov_t.add_column("Coverage", justify="right", style="green")
    for k, v in rep.coverage.items():
        cov_t.add_row(k, f"{v:.1f}%")
    console.print(cov_t)

    mint_t = Table(title="Top Mints in Local Corpus")
    mint_t.add_column("Mint", style="bold")
    mint_t.add_column("Coins", justify="right")
    for r in rep.top_mints:
        mint_t.add_row(r["mint_name"], str(r["cnt"]))
    console.print(mint_t)

    if rep.unmapped_mints:
        console.print("[yellow]Unmapped raw mint strings:[/yellow]")
        for raw_m, cnt in rep.unmapped_mints:
            console.print(f"  - {raw_m!r}: {cnt}")
    if rep.unmapped_rulers:
        console.print("[yellow]Unmapped raw ruler strings:[/yellow]")
        for raw_r, cnt in rep.unmapped_rulers:
            console.print(f"  - {raw_r!r}: {cnt}")
    if rep.out_of_period_anomalies:
        console.print(
            f"[red]Chronological anomalies ({len(rep.out_of_period_anomalies)} shown):[/red]"
        )
        for a in rep.out_of_period_anomalies[:10]:
            console.print(
                f"  - \\[{a['source_id']}:{a['source_record_id']}] {a['mint_name']} dated "
                f"{a['date_from']}–{a['date_to']} ({a['ruler_raw'] or 'unknown ruler'})"
            )


@app.command("search")
def cmd_search(
    query: str = typer.Argument(..., help="Full-text search across legends, descriptions, mint/ruler text."),
    mint: Optional[str] = typer.Option(None, help="Filter by canonical mint_id."),
    metal: Optional[str] = typer.Option(None, help="Filter by metal (AV, AR, AE, EL, BI)."),
    limit: int = typer.Option(15, "--limit", "-n", help="Max results."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Search locally archived coins using SQLite FTS5."""
    paths = _paths(root)
    with open_db(paths.coins_db) as conn:
        sql = """
            SELECT c.coin_id, c.source_id, c.source_record_id, COALESCE(m.name, c.mint_raw, '—') AS mint_lbl,
                   COALESCE(e.name, c.ruler_raw, '—') AS ruler_lbl,
                   c.metal, c.denomination, c.date_from, c.date_to, c.weight_g
            FROM coin_records_fts f
            JOIN coin_records c ON c.coin_id = f.rowid
            LEFT JOIN mints m ON m.mint_id = c.mint_id
            LEFT JOIN emperors e ON e.ruler_id = c.ruler_id
            WHERE coin_records_fts MATCH ?
        """
        params: list[object] = [query]
        if mint:
            sql += " AND c.mint_id = ?"
            params.append(mint)
        if metal:
            sql += " AND c.metal = ?"
            params.append(metal.upper())
        sql += " ORDER BY bm25(coin_records_fts) LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()

    t = Table(title=f"Coin Search Results ({len(rows)} shown for {query!r})")
    t.add_column("Source:ID", style="cyan")
    t.add_column("Mint")
    t.add_column("Ruler")
    t.add_column("Metal")
    t.add_column("Denomination")
    t.add_column("Dates", justify="right")
    t.add_column("Weight", justify="right")
    for r in rows:
        dates = f"{r['date_from']}–{r['date_to']}" if r["date_from"] is not None else "—"
        wt = f"{r['weight_g']:.2f}g" if r["weight_g"] is not None else "—"
        t.add_row(
            f"{r['source_id']}:{r['source_record_id']}",
            str(r["mint_lbl"]),
            str(r["ruler_lbl"]),
            str(r["metal"] or "—"),
            str(r["denomination"] or "—"),
            dates,
            wt,
        )
    console.print(t)


@app.command("runs")
def cmd_runs(
    limit: int = typer.Option(15, "--limit", "-n", help="Number of recent runs to show."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Show recent incremental ingestion runs and saved source watermarks."""
    paths = _paths(root)
    with open_db(paths.coins_db) as conn:
        runs = conn.execute(
            """
            SELECT run_id, source_id, started_at, status,
                   records_fetched, records_inserted, records_updated, records_unchanged
            FROM ingestion_runs
            ORDER BY run_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        wms = conn.execute(
            "SELECT source_id, cursor_value, updated_at FROM source_watermarks ORDER BY source_id"
        ).fetchall()

    t = Table(title="Recent Ingestion Runs")
    t.add_column("Run", justify="right")
    t.add_column("Source", style="cyan")
    t.add_column("Status")
    t.add_column("Fetched", justify="right")
    t.add_column("Ins/Upd/Skip", justify="right")
    t.add_column("Started")
    for r in runs:
        t.add_row(
            str(r["run_id"]),
            r["source_id"],
            r["status"],
            str(r["records_fetched"]),
            f"{r['records_inserted']}/{r['records_updated']}/{r['records_unchanged']}",
            str(r["started_at"])[:19],
        )
    console.print(t)

    if wms:
        wt = Table(title="Saved Source Watermarks")
        wt.add_column("Source", style="cyan")
        wt.add_column("Cursor")
        wt.add_column("Updated At")
        for w in wms:
            wt.add_row(w["source_id"], str(w["cursor_value"]), str(w["updated_at"])[:19])
        console.print(wt)


@app.command("analyze")
def cmd_analyze(
    metal: str = typer.Option("ALL", help="Metal stratum: ALL | AV | AE | AR | EL_BI"),
    source_class: str = typer.Option("all", help="Source class: all | archaeological | museum | commercial"),
    bin_size: int = typer.Option(10, help="Aoristic time bin size in years (5, 10, 25)."),
    sightings_only: bool = typer.Option(False, help="Weight every cluster/hoard-group as 1 instead of physical count."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Compute aoristic minting-volume shares, era benchmarks, and source-class comparisons."""
    paths = _paths(root)
    with open_db(paths.coins_db) as conn:
        specimens = load_deduplicated_specimens(conn)
        mint_names = {r["mint_id"]: r["name"] for r in conn.execute("SELECT mint_id, name FROM mints").fetchall()}
    mint_names["unattributed"] = "Unattributed"

    series = compute_aoristic_series(
        specimens,
        source_class=source_class,
        metal_group=metal.upper(),
        bin_size=bin_size,
        use_physical_count=not sightings_only,
        bootstrap_reps=100,
    )
    console.print(
        f"\n[bold]Aoristic Minting Volume Analysis[/bold] — "
        f"source_class=[cyan]{source_class}[/cyan] · metal=[cyan]{metal.upper()}[/cyan] · "
        f"clusters=[bold]{series['total_clusters']:,}[/bold] · physical=[bold]{series['total_physical_coins']:,}[/bold]"
    )

    t = Table(title="Overall Top Mints in Stratum (498–1461 CE)")
    t.add_column("Mint", style="bold")
    t.add_column("Aoristic Coins", justify="right")
    t.add_column("Share %", justify="right", style="green")
    tot = sum(series["mint_totals"].values()) or 1.0
    for mid, val in list(series["mint_totals"].items())[:12]:
        t.add_row(mint_names.get(mid, mid), f"{val:,.1f}", f"{100.0 * val / tot:.1f}%")
    console.print(t)

    benches = compute_era_benchmarks(
        specimens, metal_group=metal.upper(), use_physical_count=not sightings_only
    )
    bt = Table(title=f"Historical Era Benchmarks & Source-Class Comparison (Metal={metal.upper()})")
    bt.add_column("Era", style="cyan")
    bt.add_column("Archaeological (FLAME)")
    bt.add_column("Museums (ANS+IKMK)")
    bt.add_column("Auctions/Ref (CNG+WW)")
    for er in benches:
        def _fmt(sc: str) -> str:
            d = er["by_source_class"][sc]
            if d["aoristic_total"] <= 0:
                return "—"
            top2 = ", ".join(
                f"{mint_names.get(x['mint_id'], x['mint_id']).split()[0]} {x['share_pct']:.0f}%"
                for x in d["top_mints"][:3]
            )
            return f"N={d['aoristic_total']:,.0f}: {top2}"
        bt.add_row(
            f"{er['era']}\n({er['start_year']}–{er['end_year']})",
            _fmt("archaeological"),
            _fmt("museum"),
            _fmt("commercial"),
        )
    console.print(bt)


@app.command("export-dashboard")
def cmd_export_dashboard(
    html_out: Optional[Path] = typer.Option(None, help="Output self-contained HTML dashboard path."),
    json_out: Optional[Path] = typer.Option(None, help="Output pre-aggregated JSON bundle path."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Export the Phase 4 interactive Minting Volume Share + Lifespan + Map dashboard."""
    paths = _paths(root)
    h_path, j_path = export_dashboard(paths, html_out=html_out, json_out=json_out)
    console.print(f"[green]Exported Phase 4 dashboard JSON to[/green] {j_path} ({j_path.stat().st_size / 1024:.1f} KB)")
    console.print(f"[green]Exported Phase 4 interactive dashboard HTML to[/green] {h_path} ({h_path.stat().st_size / 1024:.1f} KB)")


@app.command("export-timeline")
def cmd_export_timeline(
    out: Optional[Path] = typer.Option(None, help="Output JSON file path."),
    html: bool = typer.Option(True, "--html/--no-html", help="Also render self-contained HTML timeline."),
    html_out: Optional[Path] = typer.Option(None, help="Output HTML file path."),
    root: Optional[Path] = typer.Option(None, help="Override project root directory."),
) -> None:
    """Export curated mints, periods, emperors, and events to JSON (and HTML) for timeline rendering."""
    paths = _paths(root)
    json_target = export_timeline_json(paths, out_path=out)
    console.print(f"[green]Exported timeline JSON to[/green] {json_target}")
    if html:
        html_target = export_timeline_html(paths, out_path=html_out)
        console.print(f"[green]Exported interactive HTML timeline to[/green] {html_target}")


if __name__ == "__main__":
    app()
