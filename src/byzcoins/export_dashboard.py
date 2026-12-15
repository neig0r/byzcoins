"""Phase 4 interactive Byzantine Minting Volume, Lifespan & Geography Dashboard exporter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from byzcoins.analytics import build_analytics_bundle
from byzcoins.config import ProjectPaths
from byzcoins.export_timeline import build_timeline_payload


def build_dashboard_payload(paths: ProjectPaths) -> dict[str, Any]:
    """Combine curated timeline metadata with Phase 4 aoristic volume-share analytics."""
    timeline = build_timeline_payload(paths)
    analytics = build_analytics_bundle(paths)

    # Compact emperor list for crosshair lookup
    emperors_compact = [
        {
            "name": e["name"],
            "reign_start": e["reign_start"],
            "reign_end": e["reign_end"],
        }
        for e in timeline["emperors"]
    ]

    return {
        "meta": timeline["meta"],
        "mints": timeline["mints"],
        "emperors": emperors_compact,
        "events": timeline["events"],
        "analytics": analytics,
    }


def _pack_for_html(payload: dict[str, Any]) -> dict[str, Any]:
    """Losslessly compact the dashboard payload for lean standalone HTML embedding.

    Keeps full JSON exports human-readable while shrinking the inline HTML blob ~7x
    via integer mint indices, sparse non-empty bins, and client-side 'all' summation.
    """
    analytics = payload["analytics"]
    mint_names: dict[str, str] = analytics["mint_names"]
    mids = sorted(mint_names.keys())
    mid2i = {m: i for i, m in enumerate(mids)}

    compact_series: dict[str, Any] = {}
    all_ci: dict[str, dict[str, dict[str, list[float]]]] = {}

    for key, ser in analytics["series"].items():
        sc, met, wm, _bs = key.split("|")
        if sc == "all":
            if wm == "phys" and met in ("ALL", "AV", "AE"):
                cimap: dict[str, dict[str, list[float]]] = {}
                for b in ser["bins"]:
                    if b.get("ci95"):
                        cimap[str(b["start"])] = {
                            str(mid2i[m]): v for m, v in b["ci95"].items() if m in mid2i
                        }
                if cimap:
                    all_ci[met] = cimap
            continue

        # Museum & commercial records all have physical_count == 1 (phys == rec)
        if sc in ("museum", "commercial") and wm == "rec":
            phys_ser = analytics["series"].get(f"{sc}|{met}|phys|10")
            if phys_ser and phys_ser["total_physical_coins"] == phys_ser["total_clusters"]:
                continue

        sparse_bins: list[list[Any]] = []
        for b in ser["bins"]:
            if b["n_clusters"] == 0:
                continue
            by_y = b["end"] - b["start"] + 1
            wmap = {
                str(mid2i[m]): round(v * by_y, 2)
                for m, v in b["densities"].items()
                if v > 0 and m in mid2i
            }
            ci = (
                {str(mid2i[m]): v for m, v in b["ci95"].items() if m in mid2i}
                if b.get("ci95")
                else None
            )
            row: list[Any] = [b["start"], b["n_clusters"], wmap]
            if ci:
                row.append(ci)
            sparse_bins.append(row)

        compact_series[f"{sc}|{met}|{wm}"] = [
            ser["total_clusters"],
            ser["total_physical_coins"],
            sparse_bins,
        ]

    mints_slim = [
        {
            "mint_id": m["mint_id"],
            "name": m["name"],
            "region": m["region"],
            "modern_country": m["modern_country"],
            "latitude": m["latitude"],
            "longitude": m["longitude"],
            "principal": m["principal"],
            "notes": m["notes"],
            "periods": [
                {
                    "start_year": p["start_year"],
                    "end_year": p["end_year"],
                    "status": p["status"],
                }
                for p in m["periods"]
            ],
        }
        for m in payload["mints"]
    ]

    samples_slim = {
        mid: rows[:5] for mid, rows in analytics["sample_specimens"].items()
    }

    # Compact circulation flow packing: cells as [label, lat, lon, phys, groups],
    # edges as [mint_idx, cell_idx, bin50, metal_idx, phys, groups]
    circ = analytics.get("circulation") or {}
    metal_codes = ["AE", "AV", "AR", "EL_BI", "OTHER"]
    metal2i = {m: i for i, m in enumerate(metal_codes)}
    circ_cells = [
        [c["label"], c["lat"], c["lon"], c["phys"], c["groups"]]
        for c in circ.get("cells", [])
    ]
    circ_edges = [
        [
            mid2i[e["mint_id"]],
            e["cell_idx"],
            e["bin50"],
            metal2i.get(e["metal"], 4),
            e["phys"],
            e["groups"],
        ]
        for e in circ.get("edges", [])
        if e["mint_id"] in mid2i
    ]
    circ_packed = {
        "summary": circ.get("summary", {}),
        "metals": metal_codes,
        "cells": circ_cells,
        "edges": circ_edges,
    }

    # Compact metrology packing: bins per class as
    # [start, end, n, w_med, w_p25, w_p75, d_n, d_med, d_p25, d_p75, top_ruler, top_denom]
    met = analytics.get("metrology") or {}
    met_series_packed: dict[str, list[list[Any]]] = {}
    for cid, bins in (met.get("series") or {}).items():
        met_series_packed[cid] = [
            [
                b["start"],
                b["end"],
                b["n"],
                b["w_med"],
                b["w_p25"],
                b["w_p75"],
                b["d_n"],
                b["d_med"],
                b["d_p25"],
                b["d_p75"],
                b["top_ruler"],
                b["top_denom"],
            ]
            for b in bins
        ]
    met_mint_packed: dict[str, dict[str, list[list[Any]]]] = {}
    for cid, mdict in (met.get("mint_series") or {}).items():
        cm: dict[str, list[list[Any]]] = {}
        for mid, mbins in mdict.items():
            if mid not in mid2i:
                continue
            cm[str(mid2i[mid])] = [
                [b["start"], b["end"], b["n"], b["w_med"], b["d_n"], b["d_med"]]
                for b in mbins
            ]
        met_mint_packed[cid] = cm

    met_ruler_packed: dict[str, list[list[Any]]] = {}
    for cid, rlist in (met.get("by_ruler") or {}).items():
        met_ruler_packed[cid] = [
            [
                r["ruler_id"],
                r["name"],
                r["start"],
                r["end"],
                r["n"],
                r["w_med"],
                r["w_p25"],
                r["w_p75"],
                r["d_n"],
                r["d_med"],
                r["delta_pct"],
                r["top_denom"],
            ]
            for r in rlist
        ]

    met_packed = {
        "bin_size": met.get("bin_size", 20),
        "total_weighed": met.get("total_weighed", 0),
        "classes": met.get("classes", []),
        "series": met_series_packed,
        "mint_series": met_mint_packed,
        "by_ruler": met_ruler_packed,
        "standards": met.get("standards", {}),
        "reforms": met.get("reforms", []),
    }

    return {
        "meta": payload["meta"],
        "mints": mints_slim,
        "emperors": payload["emperors"],
        "events": payload["events"],
        "mids": mids,
        "mint_names": [mint_names[m] for m in mids],
        "corpus_summary": analytics["corpus_summary"],
        "cseries": compact_series,
        "all_ci": all_ci,
        "circulation": circ_packed,
        "metrology": met_packed,
        "sample_specimens": samples_slim,
    }


def render_dashboard_html(payload: dict[str, Any]) -> str:
    """Render a self-contained interactive Minting Share + Lifespan + Map + Metrology dashboard HTML."""
    packed = _pack_for_html(payload)
    embedded = json.dumps(packed, separators=(",", ":"), ensure_ascii=False).replace(
        "</", "<\\/"
    )
    return _DASHBOARD_HTML_TEMPLATE.replace("__DASHBOARD_DATA_JSON__", embedded)


def export_dashboard(
    paths: ProjectPaths,
    *,
    html_out: Path | None = None,
    json_out: Path | None = None,
) -> tuple[Path, Path]:
    payload = build_dashboard_payload(paths)
    j_target = json_out or (paths.exports_dir / "mint_dashboard_data.json")
    h_target = html_out or (paths.exports_dir / "mint_volume_dashboard.html")
    j_target.parent.mkdir(parents=True, exist_ok=True)
    h_target.parent.mkdir(parents=True, exist_ok=True)
    j_target.write_text(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
    )
    h_target.write_text(render_dashboard_html(payload), encoding="utf-8")
    return h_target, j_target


_DASHBOARD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Byzantine Minting Volume, Circulation &amp; Metrology Dashboard (498–1461 CE)</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    .gantt-bar, .map-dot, .flow-arc, .find-dot { transition: opacity 120ms ease, filter 120ms ease; cursor: pointer; }
    .gantt-bar:hover, .map-dot:hover, .find-dot:hover { filter: brightness(1.18); }
    .flow-arc:hover { stroke-opacity: 0.98 !important; filter: brightness(1.15); }
    .mint-row:hover .row-bg { fill: var(--accent); opacity: 0.14; }
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased min-h-screen">
  <div class="max-w-7xl mx-auto px-4 sm:px-6 py-5 space-y-4">
    <!-- Header -->
    <header class="flex flex-col lg:flex-row lg:items-end justify-between gap-3 pb-3 border-b border-[var(--border)]">
      <div class="min-w-0">
        <h1 class="text-xl sm:text-2xl font-semibold tracking-tight text-[var(--foreground)]">
          Byzantine Minting Volume, Circulation &amp; Metrology (498–1461 CE)
        </h1>
        <p class="text-xs text-[var(--muted-foreground)] mt-1">
          Aoristic share estimation, geocoded mint&rarr;findspot circulation flows, &amp; weight/diameter debasement across Archaeological Finds (FLAME, NOMISMATA, Greek &amp; Sardis Excavations), Museums (ANS MANTIS, IKMK, NUMiD, Met), &amp; Auctions/Ref (CNG, Wildwinds)
        </p>
      </div>
      <div class="flex flex-wrap gap-2 text-xs" id="kpi-strip"></div>
    </header>

    <!-- Controls Bar -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-3 text-xs">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <!-- Source Class -->
        <div class="flex flex-wrap items-center gap-1.5">
          <span class="text-[var(--muted-foreground)] font-medium mr-1">Source Class:</span>
          <button data-src="all" class="src-btn px-2.5 py-1 rounded border border-[var(--border)] font-medium">All Combined</button>
          <button data-src="archaeological" class="src-btn px-2.5 py-1 rounded border border-[var(--border)]">Archaeological (FLAME + NOMISMATA + Excav.)</button>
          <button data-src="museum" class="src-btn px-2.5 py-1 rounded border border-[var(--border)]">Museums (ANS + IKMK + NUMiD + Met)</button>
          <button data-src="commercial" class="src-btn px-2.5 py-1 rounded border border-[var(--border)]">Auctions / Ref (CNG + WW)</button>
        </div>

        <!-- Era Zoom -->
        <div class="flex flex-wrap items-center gap-1.5">
          <span class="text-[var(--muted-foreground)] font-medium mr-1">Era:</span>
          <button data-zoom="498,1461" class="zoom-btn px-2 py-1 rounded border border-[var(--border)]">498–1461</button>
          <button data-zoom="498,755" class="zoom-btn px-2 py-1 rounded border border-[var(--border)]">498–755</button>
          <button data-zoom="750,1100" class="zoom-btn px-2 py-1 rounded border border-[var(--border)]">750–1100</button>
          <button data-zoom="1080,1461" class="zoom-btn px-2 py-1 rounded border border-[var(--border)]">1080–1461</button>
        </div>
      </div>

      <div class="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 pt-2 border-t border-[var(--card-border)]">
        <div class="flex flex-wrap items-center gap-3">
          <label class="inline-flex items-center gap-1.5">
            <span class="text-[var(--muted-foreground)] font-medium">Metal:</span>
            <select id="metal-select" class="text-xs px-2 py-1 rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]">
              <option value="ALL">All Metals</option>
              <option value="AE">Copper / Bronze (AE)</option>
              <option value="AV">Gold (AV)</option>
              <option value="AR">Silver (AR)</option>
              <option value="EL_BI">Electrum &amp; Billon (EL/BI)</option>
            </select>
          </label>

          <label class="inline-flex items-center gap-1.5">
            <span class="text-[var(--muted-foreground)] font-medium">Y-Axis:</span>
            <select id="ymode-select" class="text-xs px-2 py-1 rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]">
              <option value="share">100% Mint Share (%)</option>
              <option value="density">Absolute Aoristic Density (coins/yr)</option>
            </select>
          </label>

          <label class="inline-flex items-center gap-1.5">
            <span class="text-[var(--muted-foreground)] font-medium">Weighting:</span>
            <select id="weight-select" class="text-xs px-2 py-1 rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]">
              <option value="phys">Physical Coin Count (incl. hoard qty)</option>
              <option value="rec">Unique Sightings / Groups (1 per cluster)</option>
            </select>
          </label>
        </div>

        <label class="inline-flex items-center gap-1.5 cursor-pointer">
          <input id="unattrib-cb" type="checkbox" class="accent-[var(--primary)]" checked />
          Include Unattributed / Uncertain band
        </label>
      </div>
    </section>

    <!-- Panel 1: Synchronized Minting Share Stacked Area + Sample Size N Strip -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
        <div class="flex flex-wrap items-center gap-3">
          <span class="font-semibold text-[var(--foreground)]">Estimated Minting Volume Share (10-Year Aoristic Bins)</span>
          <span id="share-readout" class="font-mono text-[var(--muted-foreground)]">Hover chart to inspect decade shares, 95% CIs &amp; sample size</span>
        </div>
        <div id="share-legend" class="flex flex-wrap items-center gap-2.5 text-xs"></div>
      </div>
      <div class="w-full overflow-x-auto">
        <div id="share-svg-wrap" class="min-w-[820px]"></div>
      </div>
    </section>

    <!-- Middle Row: Geographic Map (Mint Share + Findspot Circulation Flows) + Source-Class Bias Comparison -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
      <!-- Panel 2: Mediterranean Mint & Findspot Circulation Map -->
      <section class="lg:col-span-7 bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
          <div class="flex items-center gap-2">
            <span id="map-title" class="font-semibold text-[var(--foreground)]">Geographic Distribution &amp; Circulation Flows</span>
          </div>
          <div class="flex flex-wrap items-center gap-1.5">
            <button data-map-mode="flows" class="map-mode-btn px-2 py-0.5 rounded border border-[var(--border)] font-medium">Findspots &amp; Flows</button>
            <button data-map-mode="share" class="map-mode-btn px-2 py-0.5 rounded border border-[var(--border)]">Mint Share</button>
          </div>
        </div>
        <div id="map-flow-bar" class="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="text-[var(--muted-foreground)]">Flows:</span>
            <button data-flow-scope="selected" class="flow-scope-btn px-2 py-0.5 rounded border border-[var(--border)]">Selected Mint</button>
            <button data-flow-scope="top5" class="flow-scope-btn px-2 py-0.5 rounded border border-[var(--border)]">Top 5 Mints</button>
          </div>
          <div id="map-reach-kpis" class="flex flex-wrap items-center gap-2 font-mono text-[11px] text-[var(--muted-foreground)]"></div>
        </div>
        <div id="map-svg-wrap" class="w-full overflow-x-auto"></div>
      </section>

      <!-- Panel 3: Source-Class Bias Comparison -->
      <section class="lg:col-span-5 bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
        <div class="flex items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
          <span class="font-semibold text-[var(--foreground)]">Source-Class Comparison (Bias Check)</span>
          <span id="bias-era-label" class="font-mono text-[var(--muted-foreground)]"></span>
        </div>
        <div id="bias-panel" class="space-y-3 text-xs"></div>
      </section>
    </div>

    <!-- Panel 4: Metrology & Debasement / Weight-Standard Explorer -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2.5">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
        <div class="flex flex-wrap items-center gap-3">
          <span class="font-semibold text-[var(--foreground)]">Metrology &amp; Debasement Explorer (20-Year Median &amp; IQR Band)</span>
          <span id="metrology-readout" class="font-mono text-[var(--muted-foreground)]">Hover chart to inspect median weight/diameter, IQR (p25–p75) &amp; reform shifts</span>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <label class="inline-flex items-center gap-1.5 cursor-pointer text-[var(--foreground)]">
            <input id="met-mint-overlay-cb" type="checkbox" class="accent-[var(--primary)]" checked />
            <span id="met-mint-overlay-label">Overlay Selected Mint</span>
          </label>
          <div class="flex items-center gap-1">
            <button data-met-metric="weight" class="met-metric-btn px-2 py-0.5 rounded border border-[var(--border)] font-medium">Weight (g)</button>
            <button data-met-metric="diameter" class="met-metric-btn px-2 py-0.5 rounded border border-[var(--border)]">Diameter (mm)</button>
          </div>
        </div>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div id="metrology-class-pills" class="flex flex-wrap items-center gap-1.5"></div>
        <div id="metrology-summary" class="font-mono text-[11px] text-[var(--muted-foreground)]"></div>
      </div>
      <div class="w-full overflow-x-auto">
        <div id="metrology-svg-wrap" class="min-w-[820px]"></div>
      </div>
      <div id="metrology-scorecard" class="pt-2 border-t border-[var(--card-border)] text-xs"></div>
    </section>

    <!-- Panel 5: Synchronized Mint Lifespan Gantt Swimlanes -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
        <span class="font-semibold text-[var(--foreground)]">Curated Mint Operating Lifespans &amp; Corpus Coverage</span>
        <span class="text-[var(--muted-foreground)]">Click any mint row to inspect detailed coins &amp; circulation flows</span>
      </div>
      <div class="w-full overflow-x-auto">
        <div id="gantt-svg-wrap" class="min-w-[820px]"></div>
      </div>
    </section>

    <!-- Panel 6: Mint & Specimen Detail Inspector -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-4">
      <div id="detail-content" class="text-xs text-[var(--muted-foreground)]"></div>
    </section>
  </div>

  <!-- Floating Tooltip -->
  <div id="tooltip" class="fixed z-50 pointer-events-none hidden max-w-sm bg-[var(--card)] border border-[var(--border)] rounded-md shadow-lg p-2.5 text-xs text-[var(--foreground)]"></div>

  <script>
    const PACKED = __DASHBOARD_DATA_JSON__;

    // Reconstruct full analytics object from compact wire format
    const DATA = (() => {
      const mids = PACKED.mids || [];
      const mintNames = {};
      mids.forEach((m, i) => { mintNames[m] = (PACKED.mint_names || [])[i] || m; });

      const allStarts = [];
      for (let yr = 498; yr <= 1461; yr += 10) allStarts.push(yr);

      function hydrateSingle(sc, met, wm) {
        let entry = PACKED.cseries[`${sc}|${met}|${wm}`];
        if (!entry && wm === "rec") entry = PACKED.cseries[`${sc}|${met}|phys`];
        if (!entry) return { total_clusters: 0, total_physical_coins: 0, bins: [] };
        const [totalClusters, totalPhys, sparse] = entry;
        const byStart = new Map();
        for (const row of sparse) byStart.set(row[0], row);
        const bins = allStarts.map((start) => {
          const end = Math.min(1461, start + 9);
          const spanY = end - start + 1;
          const row = byStart.get(start);
          if (!row) {
            return { start, end, n_clusters: 0, aoristic_total: 0, coins_per_year: 0, shares: {}, densities: {}, ci95: {} };
          }
          const nClusters = row[1];
          const wmap = row[2] || {};
          const rawCi = row[3] || {};
          let totW = 0;
          const densities = {};
          const shares = {};
          for (const [idxStr, w] of Object.entries(wmap)) totW += w;
          for (const [idxStr, w] of Object.entries(wmap)) {
            const m = mids[Number(idxStr)];
            densities[m] = w / spanY;
            shares[m] = totW > 0 ? (100 * w) / totW : 0;
          }
          const ci95 = {};
          for (const [idxStr, bounds] of Object.entries(rawCi)) {
            ci95[mids[Number(idxStr)]] = bounds;
          }
          return {
            start,
            end,
            n_clusters: nClusters,
            aoristic_total: totW,
            coins_per_year: totW / spanY,
            shares,
            densities,
            ci95,
          };
        });
        return { total_clusters: totalClusters, total_physical_coins: totalPhys, bins };
      }

      const series = {};
      const metals = ["ALL", "AV", "AE", "AR", "EL_BI"];
      const wms = ["phys", "rec"];
      const baseClasses = ["archaeological", "museum", "commercial"];
      for (const met of metals) {
        for (const wm of wms) {
          for (const sc of baseClasses) {
            series[`${sc}|${met}|${wm}|10`] = hydrateSingle(sc, met, wm);
          }
          // Aggregate 'all' dynamically from the 3 base source classes
          const parts = baseClasses.map((sc) => series[`${sc}|${met}|${wm}|10`]);
          const ciSrc = wm === "phys" && PACKED.all_ci ? PACKED.all_ci[met] || {} : {};
          const bins = allStarts.map((start, idx) => {
            const end = Math.min(1461, start + 9);
            const spanY = end - start + 1;
            let nClusters = 0;
            let totW = 0;
            const wSum = {};
            for (const p of parts) {
              const b = p.bins[idx];
              if (!b || b.n_clusters === 0) continue;
              nClusters += b.n_clusters;
              for (const [m, d] of Object.entries(b.densities)) {
                const w = d * spanY;
                wSum[m] = (wSum[m] || 0) + w;
                totW += w;
              }
            }
            const densities = {};
            const shares = {};
            for (const [m, w] of Object.entries(wSum)) {
              densities[m] = w / spanY;
              shares[m] = totW > 0 ? (100 * w) / totW : 0;
            }
            const ci95 = {};
            const rawCi = ciSrc[String(start)] || {};
            for (const [idxStr, bounds] of Object.entries(rawCi)) {
              ci95[mids[Number(idxStr)]] = bounds;
            }
            return {
              start,
              end,
              n_clusters: nClusters,
              aoristic_total: totW,
              coins_per_year: totW / spanY,
              shares,
              densities,
              ci95,
            };
          });
          series[`all|${met}|${wm}|10`] = {
            total_clusters: parts.reduce((a, p) => a + p.total_clusters, 0),
            total_physical_coins: parts.reduce((a, p) => a + p.total_physical_coins, 0),
            bins,
          };
        }
      }

      // Hydrate compact circulation flows
      const rawCirc = PACKED.circulation || {};
      const circMetals = rawCirc.metals || ["AE", "AV", "AR", "EL_BI", "OTHER"];
      const circCells = (rawCirc.cells || []).map((c, idx) => ({
        idx,
        label: c[0],
        lat: c[1],
        lon: c[2],
        phys: c[3],
        groups: c[4],
      }));
      const circEdges = (rawCirc.edges || []).map((e) => ({
        mint_id: mids[e[0]] || "unattributed",
        cell_idx: e[1],
        bin50: e[2],
        metal: circMetals[e[3]] || "OTHER",
        phys: e[4],
        groups: e[5],
      }));

      // Hydrate compact metrology series, per-mint overlays & ruler scorecards
      const rawMet = PACKED.metrology || {};
      const metSeries = {};
      for (const [cid, rows] of Object.entries(rawMet.series || {})) {
        metSeries[cid] = rows.map((b) => ({
          start: b[0],
          end: b[1],
          n: b[2],
          w_med: b[3],
          w_p25: b[4],
          w_p75: b[5],
          d_n: b[6],
          d_med: b[7],
          d_p25: b[8],
          d_p75: b[9],
          top_ruler: b[10],
          top_denom: b[11],
        }));
      }
      const metMintSeries = {};
      for (const [cid, mdict] of Object.entries(rawMet.mint_series || {})) {
        const cm = {};
        for (const [idxStr, rows] of Object.entries(mdict || {})) {
          const mid = mids[Number(idxStr)];
          if (!mid) continue;
          cm[mid] = rows.map((b) => ({
            start: b[0],
            end: b[1],
            n: b[2],
            w_med: b[3],
            d_n: b[4],
            d_med: b[5],
          }));
        }
        metMintSeries[cid] = cm;
      }
      const metByRuler = {};
      for (const [cid, rows] of Object.entries(rawMet.by_ruler || {})) {
        metByRuler[cid] = rows.map((r) => ({
          ruler_id: r[0],
          name: r[1],
          start: r[2],
          end: r[3],
          n: r[4],
          w_med: r[5],
          w_p25: r[6],
          w_p75: r[7],
          d_n: r[8],
          d_med: r[9],
          delta_pct: r[10],
          top_denom: r[11],
        }));
      }

      return {
        meta: PACKED.meta,
        mints: PACKED.mints,
        emperors: PACKED.emperors,
        events: PACKED.events,
        analytics: {
          mint_names: mintNames,
          corpus_summary: PACKED.corpus_summary,
          series,
          circulation: {
            summary: rawCirc.summary || {},
            cells: circCells,
            edges: circEdges,
          },
          metrology: {
            bin_size: rawMet.bin_size || 20,
            total_weighed: rawMet.total_weighed || 0,
            classes: rawMet.classes || [],
            series: metSeries,
            mint_series: metMintSeries,
            by_ruler: metByRuler,
            standards: rawMet.standards || {},
            reforms: rawMet.reforms || [],
          },
          sample_specimens: PACKED.sample_specimens,
        },
      };
    })();

    const STATE = {
      sourceClass: "all",
      metal: "ALL",
      weightMode: "phys",
      yMode: "share",
      zoomStart: 498,
      zoomEnd: 1461,
      includeUnattrib: true,
      selectedMintId: "constantinople",
      mapMode: "flows",
      flowScope: "selected",
      metClass: "ae_follis",
      metMetric: "weight",
      metMintOverlay: true,
    };

    function haversineKm(lat1, lon1, lat2, lon2) {
      const R = 6371;
      const toRad = (d) => (d * Math.PI) / 180;
      const p1 = toRad(lat1), p2 = toRad(lat2);
      const dp = toRad(lat2 - lat1), dl = toRad(lon2 - lon1);
      const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
      return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
    }

    // Distinct semantic-friendly palette cycling through host chart variables + high-contrast accents
    const SERIES_COLORS = [
      "var(--chart-1)",
      "var(--chart-2)",
      "var(--chart-3)",
      "var(--chart-4)",
      "var(--chart-5)",
      "var(--chart-6)",
      "var(--primary)",
      "var(--success)",
    ];
    const OTHER_COLOR = "var(--secondary)";
    const UNATTRIB_COLOR = "var(--muted-foreground)";

    const EVENT_COLOR = {
      monetary_reform: "var(--chart-2)",
      territorial_gain: "var(--success)",
      territorial_loss: "var(--error)",
      political_shock: "var(--warning)",
    };

    const MINT_BY_ID = new Map(DATA.mints.map((m) => [m.mint_id, m]));
    const MINT_NAMES = DATA.analytics.mint_names || {};

    function esc(s) {
      return String(s ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function mintName(id) {
      return MINT_NAMES[id] || id;
    }

    function currentSeries() {
      const key = `${STATE.sourceClass}|${STATE.metal}|${STATE.weightMode}|10`;
      return DATA.analytics.series[key];
    }

    function emperorsInYear(year) {
      return DATA.emperors
        .filter((e) => e.reign_start <= year && e.reign_end >= year)
        .map((e) => e.name);
    }

    function positionTooltip(e) {
      const tt = document.getElementById("tooltip");
      tt.classList.remove("hidden");
      const pad = 14;
      const tw = tt.offsetWidth || 260;
      const th = tt.offsetHeight || 120;
      let left = e.clientX + pad;
      let top = e.clientY + pad;
      if (left + tw > window.innerWidth - 10) left = e.clientX - tw - pad;
      if (top + th > window.innerHeight - 10) top = e.clientY - th - pad;
      tt.style.left = `${Math.max(8, left)}px`;
      tt.style.top = `${Math.max(8, top)}px`;
    }

    function computeEraMintTotals(seriesObj) {
      const totals = new Map();
      let grand = 0;
      let clusters = 0;
      for (const b of seriesObj.bins) {
        if (b.end < STATE.zoomStart || b.start > STATE.zoomEnd) continue;
        clusters += b.n_clusters;
        const binYears = b.end - b.start + 1;
        for (const [mid, dens] of Object.entries(b.densities)) {
          if (!STATE.includeUnattrib && mid === "unattributed") continue;
          const w = dens * binYears;
          totals.set(mid, (totals.get(mid) || 0) + w);
          grand += w;
        }
      }
      return { totals, grand, clusters };
    }

    function renderKpis(seriesObj, eraTotals) {
      const activeNamed = [...eraTotals.totals.keys()].filter((k) => k !== "unattributed").length;
      const items = [
        { label: "Dated corpus", value: `${DATA.analytics.corpus_summary.total_dated_physical_coins.toLocaleString()} coins` },
        { label: "In stratum", value: `${seriesObj.total_physical_coins.toLocaleString()} (${seriesObj.total_clusters.toLocaleString()} clusters)` },
        { label: "Era mints", value: `${activeNamed} active` },
      ];
      document.getElementById("kpi-strip").innerHTML = items.map((k) => `
        <div class="bg-[var(--card)] border border-[var(--border)] rounded px-2.5 py-1">
          <span class="text-[var(--muted-foreground)]">${k.label}:</span>
          <span class="font-semibold font-mono ml-1 text-[var(--foreground)]">${k.value}</span>
        </div>
      `).join("");
    }

    function renderShareChart(seriesObj, eraTotals) {
      const container = document.getElementById("share-svg-wrap");
      const width = Math.max(container.clientWidth || 960, 860);
      const leftPad = 188;
      const rightPad = 24;
      const plotW = width - leftPad - rightPad;

      const areaTop = 24;
      const areaH = 215;
      const axisY = areaTop + areaH + 18;
      const nTop = axisY + 14;
      const nH = 44;
      const totalH = nTop + nH + 18;

      // Pick top 7 named mints in the currently zoomed era
      const rankedNamed = [...eraTotals.totals.entries()]
        .filter(([k]) => k !== "unattributed")
        .sort((a, b) => b[1] - a[1]);
      const topMints = rankedNamed.slice(0, 7).map(([k]) => k);
      const hasOther = rankedNamed.length > 7;
      const stackOrder = [...topMints];
      if (hasOther) stackOrder.push("__other__");
      if (STATE.includeUnattrib && (eraTotals.totals.get("unattributed") || 0) > 0) {
        stackOrder.push("unattributed");
      }

      const colorMap = new Map();
      topMints.forEach((m, i) => colorMap.set(m, SERIES_COLORS[i % SERIES_COLORS.length]));
      colorMap.set("__other__", OTHER_COLOR);
      colorMap.set("unattributed", UNATTRIB_COLOR);

      // Legend
      document.getElementById("share-legend").innerHTML = stackOrder.map((m) => {
        const lbl = m === "__other__" ? "Other Mints" : mintName(m);
        const col = colorMap.get(m);
        return `<span class="inline-flex items-center gap-1 cursor-pointer legend-item" data-mint-id="${esc(m)}">
          <span class="inline-block w-2.5 h-2.5 rounded-sm" style="background:${col};opacity:${m === "unattributed" ? 0.55 : 0.9}"></span>
          <span class="text-[var(--foreground)]">${esc(lbl)}</span>
        </span>`;
      }).join("");

      const bins = seriesObj.bins.filter((b) => b.end >= STATE.zoomStart && b.start <= STATE.zoomEnd);
      const xScale = (yr) => {
        const c = Math.max(STATE.zoomStart, Math.min(STATE.zoomEnd, yr));
        return leftPad + ((c - STATE.zoomStart) / Math.max(1, STATE.zoomEnd - STATE.zoomStart)) * plotW;
      };

      // Compute stacked values per bin
      let maxDens = 0.001;
      const binStacks = bins.map((b) => {
        const vals = {};
        let sumVal = 0;
        for (const m of topMints) {
          const v = STATE.yMode === "share" ? (b.shares[m] || 0) : (b.densities[m] || 0);
          vals[m] = v;
          sumVal += v;
        }
        let otherV = 0;
        for (const [mid, rawV] of Object.entries(STATE.yMode === "share" ? b.shares : b.densities)) {
          if (mid === "unattributed" || topMints.includes(mid)) continue;
          otherV += rawV;
        }
        if (hasOther) {
          vals["__other__"] = otherV;
          sumVal += otherV;
        }
        if (STATE.includeUnattrib && stackOrder.includes("unattributed")) {
          const uv = STATE.yMode === "share" ? (b.shares["unattributed"] || 0) : (b.densities["unattributed"] || 0);
          vals["unattributed"] = uv;
          sumVal += uv;
        }
        // Renormalize to 100% if unattributed was excluded in share mode
        if (STATE.yMode === "share" && sumVal > 0) {
          for (const k of stackOrder) vals[k] = (100 * (vals[k] || 0)) / sumVal;
          sumVal = 100;
        }
        if (STATE.yMode === "density" && sumVal > maxDens) maxDens = sumVal;
        return { bin: b, vals, sumVal };
      });

      const yMax = STATE.yMode === "share" ? 100 : maxDens * 1.08;
      const yScale = (v) => areaTop + areaH - (v / Math.max(0.0001, yMax)) * areaH;

      const maxN = Math.max(1, ...bins.map((b) => b.aoristic_total));
      const yNScale = (v) => nTop + nH - (Math.log1p(v) / Math.log1p(maxN)) * (nH - 4);

      const span = STATE.zoomEnd - STATE.zoomStart;
      const step = span <= 300 ? 25 : span <= 500 ? 50 : 100;
      const ticks = [];
      for (let t = Math.ceil(STATE.zoomStart / step) * step; t <= STATE.zoomEnd; t += step) ticks.push(t);

      const parts = [];
      parts.push(`<svg id="share-svg" width="${width}" height="${totalH}" viewBox="0 0 ${width} ${totalH}" class="block select-none">`);

      // Y gridlines
      const yTicks = STATE.yMode === "share" ? [0, 25, 50, 75, 100] : [0, yMax * 0.5, yMax];
      for (const yt of yTicks) {
        const y = yScale(yt);
        parts.push(`<line x1="${leftPad}" y1="${y}" x2="${width - rightPad}" y2="${y}" stroke="var(--border)" stroke-opacity="0.45" />`);
        const lbl = STATE.yMode === "share" ? `${yt}%` : yt >= 10 ? Math.round(yt) : yt.toFixed(1);
        parts.push(`<text x="${leftPad - 8}" y="${y + 4}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" class="font-mono">${lbl}</text>`);
      }
      parts.push(`<text x="${leftPad - 8}" y="${areaTop - 6}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" font-weight="600">${STATE.yMode === "share" ? "Mint Share (%)" : "Coins / Year"}</text>`);

      // Stacked bar/column-ribbon per bin (honest to discrete 10y bins & cleanly shows zero-data gaps!)
      for (let i = 0; i < binStacks.length; i++) {
        const { bin, vals, sumVal } = binStacks[i];
        const x1 = xScale(bin.start);
        const x2 = xScale(bin.end + 1);
        const bw = Math.max(2, x2 - x1 - 0.8);
        if (sumVal <= 0) {
          parts.push(`<rect x="${x1.toFixed(1)}" y="${areaTop}" width="${bw.toFixed(1)}" height="${areaH}" fill="var(--border)" fill-opacity="0.14" />`);
        } else {
          let cum = 0;
          for (const m of stackOrder) {
            const v = vals[m] || 0;
            if (v <= 0) continue;
            const yTop = yScale(cum + v);
            const yBot = yScale(cum);
            const h = Math.max(0.6, yBot - yTop);
            const col = colorMap.get(m);
            const op = m === "unattributed" ? 0.45 : m === "__other__" ? 0.65 : 0.9;
            parts.push(`<rect x="${x1.toFixed(1)}" y="${yTop.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${col}" fill-opacity="${op}" />`);
            cum += v;
          }
        }
        // Sample size N bar below axis (log scale)
        if (bin.aoristic_total > 0) {
          const ny = yNScale(bin.aoristic_total);
          const nh = Math.max(2, nTop + nH - ny);
          parts.push(`<rect x="${x1.toFixed(1)}" y="${ny.toFixed(1)}" width="${bw.toFixed(1)}" height="${nh.toFixed(1)}" rx="1" fill="var(--primary)" fill-opacity="0.65" />`);
        }
      }

      // Vertical year ticks & labels
      for (const t of ticks) {
        const x = xScale(t);
        parts.push(`<line x1="${x}" y1="${areaTop}" x2="${x}" y2="${areaTop + areaH}" stroke="var(--background)" stroke-opacity="0.35" stroke-dasharray="2,3" />`);
        parts.push(`<text x="${x}" y="${axisY}" text-anchor="middle" fill="var(--muted-foreground)" font-size="12" class="font-mono">${t}</text>`);
      }

      // Sample size strip label
      parts.push(`<text x="${leftPad - 8}" y="${nTop + 16}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" font-weight="600">Sample Size N</text>`);
      parts.push(`<text x="${leftPad - 8}" y="${nTop + 32}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" class="font-mono">(log scale)</text>`);
      parts.push(`<line x1="${leftPad}" y1="${nTop + nH}" x2="${width - rightPad}" y2="${nTop + nH}" stroke="var(--border)" stroke-opacity="0.6" />`);

      // Historical event vertical markers
      for (const ev of DATA.events) {
        if (ev.year < STATE.zoomStart || ev.year > STATE.zoomEnd) continue;
        const x = xScale(ev.year);
        const col = EVENT_COLOR[ev.category] || "var(--muted-foreground)";
        parts.push(`<line x1="${x}" y1="${areaTop}" x2="${x}" y2="${nTop + nH}" stroke="${col}" stroke-width="1.3" stroke-dasharray="4,3" stroke-opacity="0.75" />`);
        parts.push(`<circle cx="${x}" cy="${areaTop + 5}" r="4" fill="${col}" class="event-dot cursor-pointer" data-event-id="${ev.event_id}" />`);
      }

      // Hover overlay rect + crosshair
      parts.push(`<line id="share-crosshair" x1="0" y1="${areaTop}" x2="0" y2="${nTop + nH}" stroke="var(--foreground)" stroke-opacity="0" stroke-width="1.2" class="pointer-events-none" />`);
      parts.push(`<rect id="share-hit" x="${leftPad}" y="${areaTop}" width="${plotW}" height="${nTop + nH - areaTop}" fill="transparent" class="cursor-crosshair" />`);
      parts.push(`</svg>`);

      container.innerHTML = parts.join("");

      const hit = document.getElementById("share-hit");
      const ch = document.getElementById("share-crosshair");
      const readout = document.getElementById("share-readout");
      const tt = document.getElementById("tooltip");
      const eventMap = new Map(DATA.events.map((e) => [e.event_id, e]));

      document.querySelectorAll(".legend-item").forEach((el) => {
        el.addEventListener("click", () => {
          const mid = el.dataset.mintId;
          if (mid && mid !== "__other__") {
            STATE.selectedMintId = mid;
            renderAll();
          }
        });
      });

      document.querySelectorAll("#share-svg .event-dot").forEach((dot) => {
        dot.addEventListener("mousemove", (e) => {
          const ev = eventMap.get(dot.dataset.eventId);
          if (!ev) return;
          tt.innerHTML = `<div class="font-semibold">${ev.year} CE: ${esc(ev.label)}</div><div class="text-[var(--muted-foreground)] mt-0.5">${esc(ev.description)}</div>`;
          positionTooltip(e);
        });
        dot.addEventListener("mouseleave", () => tt.classList.add("hidden"));
      });

      hit.addEventListener("mousemove", (e) => {
        const rect = document.getElementById("share-svg").getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const yr = Math.round(STATE.zoomStart + ((mx - leftPad) / plotW) * (STATE.zoomEnd - STATE.zoomStart));
        ch.setAttribute("x1", mx);
        ch.setAttribute("x2", mx);
        ch.setAttribute("stroke-opacity", "0.5");

        const entry = binStacks.find((bs) => yr >= bs.bin.start && yr <= bs.bin.end);
        if (!entry) return;
        const b = entry.bin;
        const rulers = emperorsInYear(Math.round((b.start + b.end) / 2)).slice(0, 2).join(" / ") || "—";
        readout.textContent = `${b.start}–${b.end} CE · N=${Math.round(b.aoristic_total).toLocaleString()} (${b.n_clusters} clusters) · ${rulers}`;

        const rows = stackOrder
          .map((m) => ({ m, v: entry.vals[m] || 0 }))
          .filter((x) => x.v > 0.2)
          .sort((a, b2) => b2.v - a.v)
          .slice(0, 6);

        const rowsHtml = rows.length
          ? rows.map(({ m, v }) => {
              const lbl = m === "__other__" ? "Other Mints" : mintName(m);
              const ci = b.ci95 && b.ci95[m] && STATE.yMode === "share" ? ` <span class="text-[var(--muted-foreground)]">[${b.ci95[m][0]}–${b.ci95[m][1]}%]</span>` : "";
              const valStr = STATE.yMode === "share" ? `${v.toFixed(1)}%${ci}` : `${v.toFixed(2)}/yr`;
              return `<div class="flex items-center justify-between gap-3">
                <span class="inline-flex items-center gap-1.5"><span class="w-2 h-2 rounded-sm inline-block" style="background:${colorMap.get(m)}"></span>${esc(lbl)}</span>
                <span class="font-mono">${valStr}</span>
              </div>`;
            }).join("")
          : `<div class="text-[var(--muted-foreground)]">No dated coins in this decade for selected stratum.</div>`;

        tt.innerHTML = `
          <div class="font-semibold border-b border-[var(--card-border)] pb-1 mb-1">${b.start}–${b.end} CE <span class="font-normal text-[var(--muted-foreground)]">(${esc(rulers)})</span></div>
          <div class="space-y-0.5">${rowsHtml}</div>
          <div class="mt-1.5 pt-1 border-t border-[var(--card-border)] font-mono text-[var(--muted-foreground)]">
            Effective N: ${b.aoristic_total.toFixed(1)} coins (${b.n_clusters} clusters)
          </div>
        `;
        positionTooltip(e);
      });

      hit.addEventListener("mouseleave", () => {
        ch.setAttribute("stroke-opacity", "0");
        tt.classList.add("hidden");
      });
    }

    function renderMap(eraTotals) {
      const wrap = document.getElementById("map-svg-wrap");
      const flowBar = document.getElementById("map-flow-bar");
      const reachEl = document.getElementById("map-reach-kpis");
      const titleEl = document.getElementById("map-title");

      const W = 600, H = 315;
      // Expanded Euro-Mediterranean-Black Sea bounds capturing 99.2% of geocoded physical coins
      const minLon = -8, maxLon = 46, minLat = 28, maxLat = 52;
      const px = (lon) => ((lon - minLon) / (maxLon - minLon)) * W;
      const py = (lat) => H - ((lat - minLat) / (maxLat - minLat)) * H;
      const inBox = (lat, lon) => lon >= minLon && lon <= maxLon && lat >= minLat && lat <= maxLat;

      // Simplified Europe + Mediterranean + Black Sea + Anatolia + Levant + North Africa polygons
      const coasts = [
        // Iberia + France + Central/Eastern Europe + Italy + Balkans + Greece + Crimea + Caucasus
        "M -8,36.5 L -5.6,36 L -1,37.4 L 3.2,42.3 L 6.8,43.4 L 9,44.4 L 12.5,41.9 L 15.8,38.1 L 18.4,40.1 L 16,41.8 L 12.4,44.5 L 13.7,45.6 L 16.5,43.5 L 19.4,41.2 L 20.8,39 L 22.5,36.8 L 24,38 L 22.9,40.6 L 26.5,40.9 L 28.9,41.1 L 27.8,43.2 L 30.5,46.2 L 33.5,44.6 L 36.5,45.2 L 41.2,41.8 L 46,41.8 L 46,52 L -8,52 Z",
        // Anatolia + Levant
        "M 26.2,40 L 29,41.1 L 35,42 L 41.5,41.2 L 46,39.5 L 46,28 L 35.2,28 L 34.4,31.3 L 35.3,33.3 L 36.1,36.6 L 33.9,36.2 L 30.5,36.5 L 27.1,38.4 L 26.2,40 Z",
        // North Africa
        "M -8,35.8 L -5.5,35.8 L 0,35.8 L 6.5,36.9 L 10.5,37 L 11,33.5 L 15,32.2 L 20,32.1 L 25,31.6 L 30,31.2 L 32.5,31.2 L 34.4,31.3 L 34.4,28 L -8,28 Z",
        // Sicily
        "M 12.5,37.8 L 15.6,38.2 L 15.1,36.7 L 12.5,37.8 Z",
        // Sardinia & Corsica
        "M 8.2,41.1 L 9.8,41.1 L 9.5,38.9 L 8.3,39.1 Z",
        "M 8.6,42.9 L 9.5,42.7 L 9.4,41.4 L 8.7,41.6 Z",
        // Crete
        "M 23.6,35.4 L 26.2,35.2 L 25.4,34.9 L 23.6,35.2 Z",
        // Cyprus
        "M 32.3,35.1 L 34.6,35.6 L 33.8,34.7 L 32.3,35.1 Z",
      ];

      const parts = [];
      parts.push(`<svg viewBox="0 0 ${W} ${H}" class="w-full h-auto rounded border border-[var(--card-border)] bg-[var(--background)]">`);
      // Subtle graticule lines
      for (const glat of [30, 35, 40, 45, 50]) {
        const y = py(glat).toFixed(1);
        parts.push(`<line x1="0" y1="${y}" x2="${W}" y2="${y}" stroke="var(--border)" stroke-opacity="0.2" stroke-dasharray="2,4" />`);
      }
      for (const glon of [0, 10, 20, 30, 40]) {
        const x = px(glon).toFixed(1);
        parts.push(`<line x1="${x}" y1="0" x2="${x}" y2="${H}" stroke="var(--border)" stroke-opacity="0.2" stroke-dasharray="2,4" />`);
      }
      for (const path of coasts) {
        const d = path.replace(/(-?\\d+(?:\\.\\d+)?),(-?\\d+(?:\\.\\d+)?)/g, (_, lo, la) => `${px(Number(lo)).toFixed(1)},${py(Number(la)).toFixed(1)}`);
        parts.push(`<path d="${d}" fill="var(--secondary)" fill-opacity="0.26" stroke="var(--border)" stroke-width="0.9" />`);
      }

      const tt = document.getElementById("tooltip");

      if (STATE.mapMode === "share") {
        flowBar.classList.add("hidden");
        titleEl.textContent = "Geographic Mint Share Distribution (Selected Era & Stratum)";
        const maxShare = Math.max(1, ...DATA.mints.map((m) => eraTotals.grand > 0 ? (100 * (eraTotals.totals.get(m.mint_id) || 0)) / eraTotals.grand : 0));

        const mappedMints = DATA.mints
          .filter((m) => m.latitude != null && m.longitude != null)
          .map((m) => {
            const w = eraTotals.totals.get(m.mint_id) || 0;
            const share = eraTotals.grand > 0 ? (100 * w) / eraTotals.grand : 0;
            return { m, w, share };
          })
          .sort((a, b) => b.share - a.share);

        for (const { m, w, share } of mappedMints) {
          const cx = px(m.longitude);
          const cy = py(m.latitude);
          const isSel = m.mint_id === STATE.selectedMintId;
          const r = share > 0 ? Math.max(4, Math.sqrt(share / maxShare) * 20) : 2.5;
          const fill = share > 0 ? "var(--chart-1)" : "var(--muted-foreground)";
          const op = share > 0 ? (isSel ? 0.95 : 0.72) : 0.3;
          parts.push(
            `<circle class="map-dot" data-mint-id="${m.mint_id}" data-share="${share.toFixed(1)}" data-w="${w.toFixed(1)}" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${fill}" fill-opacity="${op}" stroke="${isSel ? "var(--foreground)" : "var(--background)"}" stroke-width="${isSel ? 2 : 1}" />`
          );
          if (share >= 5 || isSel) {
            parts.push(`<text x="${(cx + r + 3).toFixed(1)}" y="${(cy + 4).toFixed(1)}" fill="var(--foreground)" font-size="11" font-weight="${isSel ? "700" : "500"}" class="pointer-events-none">${esc(m.name.split(" ")[0])}${share >= 1 ? ` ${share.toFixed(0)}%` : ""}</text>`);
          }
        }
        parts.push(`</svg>`);
        wrap.innerHTML = parts.join("");

        wrap.querySelectorAll(".map-dot").forEach((el) => {
          el.addEventListener("mousemove", (e) => {
            const m = MINT_BY_ID.get(el.dataset.mintId);
            if (!m) return;
            tt.innerHTML = `
              <div class="font-semibold">${esc(m.name)} (${esc(m.region)})</div>
              <div class="font-mono mt-0.5">Era share: ${el.dataset.share}% (aoristic N=${el.dataset.w})</div>
              <div class="text-[var(--muted-foreground)] mt-0.5">Click to inspect detailed coins &amp; flows</div>
            `;
            positionTooltip(e);
          });
          el.addEventListener("mouseleave", () => tt.classList.add("hidden"));
          el.addEventListener("click", () => {
            STATE.selectedMintId = el.dataset.mintId;
            renderAll();
          });
        });
        return;
      }

      // === Findspots & Mint->Findspot Flow Lines Mode ===
      flowBar.classList.remove("hidden");
      const circ = DATA.analytics.circulation || { cells: [], edges: [] };
      const cells = circ.cells || [];
      const edges = circ.edges || [];

      const selMint = MINT_BY_ID.get(STATE.selectedMintId);
      const isSelectedOrigin = STATE.flowScope === "selected" && selMint && selMint.latitude != null;
      titleEl.textContent = isSelectedOrigin
        ? `Findspot Circulation & Flows from ${selMint.name} (${STATE.zoomStart}–${STATE.zoomEnd} CE)`
        : `Findspot Circulation & Top-Mint Flows (${STATE.zoomStart}–${STATE.zoomEnd} CE)`;

      // Filter edges by active Era [zoomStart..zoomEnd] and Metal
      const cellTotals = new Map();       // cell_idx -> { phys, groups, byMint: Map }
      const flowByPair = new Map();       // "mint_id|cell_idx" -> { mint_id, cell_idx, phys, groups }
      const mintFlowTotals = new Map();   // mint_id -> phys
      let totalEraPhys = 0;
      let beyondFramePhys = 0;

      for (const e of edges) {
        const bStart = e.bin50;
        const bEnd = e.bin50 + 49;
        if (bEnd < STATE.zoomStart || bStart > STATE.zoomEnd) continue;
        if (STATE.metal !== "ALL" && e.metal !== STATE.metal) continue;
        const val = STATE.weightMode === "phys" ? e.phys : e.groups;
        totalEraPhys += val;

        const cell = cells[e.cell_idx];
        if (!cell) continue;
        if (!inBox(cell.lat, cell.lon)) beyondFramePhys += val;

        let ct = cellTotals.get(e.cell_idx);
        if (!ct) {
          ct = { phys: 0, groups: 0, byMint: new Map() };
          cellTotals.set(e.cell_idx, ct);
        }
        ct.phys += e.phys;
        ct.groups += e.groups;
        ct.byMint.set(e.mint_id, (ct.byMint.get(e.mint_id) || 0) + val);

        if (e.mint_id !== "unattributed") {
          mintFlowTotals.set(e.mint_id, (mintFlowTotals.get(e.mint_id) || 0) + val);
          const pk = `${e.mint_id}|${e.cell_idx}`;
          let fp = flowByPair.get(pk);
          if (!fp) {
            fp = { mint_id: e.mint_id, cell_idx: e.cell_idx, phys: 0, groups: 0, val: 0 };
            flowByPair.set(pk, fp);
          }
          fp.phys += e.phys;
          fp.groups += e.groups;
          fp.val += val;
        }
      }

      // Determine active origin mints & color assignments
      const topOriginMints = [...mintFlowTotals.entries()]
        .filter(([mid]) => {
          const m = MINT_BY_ID.get(mid);
          return m && m.latitude != null && m.longitude != null;
        })
        .sort((a, b) => b[1] - a[1])
        .slice(0, 5)
        .map(([mid]) => mid);

      const activeOrigins = isSelectedOrigin ? [STATE.selectedMintId] : topOriginMints;
      const originColor = new Map();
      activeOrigins.forEach((mid, i) => {
        originColor.set(mid, isSelectedOrigin ? "var(--chart-2)" : SERIES_COLORS[i % SERIES_COLORS.length]);
      });

      // Collect flows for active origin mints & compute live reach distance stats
      const activeFlows = [];
      const distPairs = [];
      let activeFlowTotal = 0;
      let activeFlowLocal = 0;
      for (const fp of flowByPair.values()) {
        if (!originColor.has(fp.mint_id)) continue;
        const m = MINT_BY_ID.get(fp.mint_id);
        const c = cells[fp.cell_idx];
        if (!m || !c) continue;
        const distKm = haversineKm(m.latitude, m.longitude, c.lat, c.lon);
        activeFlowTotal += fp.val;
        if (distKm <= 250) activeFlowLocal += fp.val;
        distPairs.push({ d: distKm, w: fp.val });
        if (inBox(c.lat, c.lon) && inBox(m.latitude, m.longitude)) {
          activeFlows.push({ ...fp, m, c, distKm });
        }
      }

      distPairs.sort((a, b) => a.d - b.d);
      let medKm = 0, p90Km = 0;
      if (activeFlowTotal > 0) {
        let cum = 0, gotMed = false;
        for (const dp of distPairs) {
          cum += dp.w;
          if (!gotMed && cum >= 0.5 * activeFlowTotal) { medKm = dp.d; gotMed = true; }
          if (cum >= 0.9 * activeFlowTotal) { p90Km = dp.d; break; }
        }
      }
      const localPct = activeFlowTotal > 0 ? (100 * activeFlowLocal) / activeFlowTotal : 0;

      // Update Reach KPI strip
      if (totalEraPhys === 0) {
        reachEl.innerHTML = `<span>No geocoded finds in ${STATE.zoomStart}–${STATE.zoomEnd} CE for ${STATE.metal}</span>`;
      } else if (activeFlowTotal > 0) {
        const extraBadge = beyondFramePhys > 0 ? `<span>+${beyondFramePhys.toLocaleString()} beyond map</span>` : "";
        reachEl.innerHTML = `
          <span>Flows: <strong class="text-[var(--foreground)]">${activeFlowTotal.toLocaleString()}</strong></span>
          <span>&middot;</span>
          <span>Median: <strong class="text-[var(--foreground)]">${Math.round(medKm).toLocaleString()} km</strong></span>
          <span>&middot;</span>
          <span>90th: <strong class="text-[var(--foreground)]">${Math.round(p90Km).toLocaleString()} km</strong></span>
          <span>&middot;</span>
          <span>&le;250km: <strong class="text-[var(--foreground)]">${localPct.toFixed(0)}%</strong></span>
          ${extraBadge ? `<span>&middot;</span>${extraBadge}` : ""}
        `;
      } else {
        reachEl.innerHTML = `<span>${totalEraPhys.toLocaleString()} geocoded finds in era &middot; 0 attributed flows from ${esc(mintName(STATE.selectedMintId))}</span>`;
      }

      // Layer 1: Background findspot cluster dots (all geocoded finds in era & metal)
      const maxCellVal = Math.max(1, ...[...cellTotals.values()].map((ct) => STATE.weightMode === "phys" ? ct.phys : ct.groups));
      const bgCells = [...cellTotals.entries()]
        .map(([idx, ct]) => ({ idx, ct, c: cells[idx], v: STATE.weightMode === "phys" ? ct.phys : ct.groups }))
        .filter((x) => x.c && inBox(x.c.lat, x.c.lon))
        .sort((a, b) => b.v - a.v);

      const destCellSet = new Set();
      activeFlows.sort((a, b) => b.val - a.val);
      const drawnFlows = activeFlows.slice(0, isSelectedOrigin ? 40 : 32);
      for (const f of drawnFlows) destCellSet.add(f.cell_idx);

      for (const { idx, c, v } of bgCells) {
        const cx = px(c.lon), cy = py(c.lat);
        const r = Math.max(2.0, Math.min(11.5, Math.sqrt(v / maxCellVal) * 11.5));
        const isDest = destCellSet.has(idx);
        const fill = isDest ? "var(--chart-1)" : "var(--muted-foreground)";
        const op = isDest ? 0.72 : 0.28;
        parts.push(
          `<circle class="find-dot" data-cell-idx="${idx}" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${fill}" fill-opacity="${op}" stroke="${isDest ? "var(--background)" : "none"}" stroke-width="0.7" />`
        );
      }

      // Layer 2: Curved Quadratic Bezier Mint -> Findspot Flow Arcs (draw smallest first, biggest on top)
      const maxFlowVal = Math.max(1, ...drawnFlows.map((f) => f.val));
      const flowsBackToFront = [...drawnFlows].reverse();
      for (let i = 0; i < flowsBackToFront.length; i++) {
        const f = flowsBackToFront[i];
        const x1 = px(f.m.longitude), y1 = py(f.m.latitude);
        const x2 = px(f.c.lon), y2 = py(f.c.lat);
        const dx = x2 - x1, dy = y2 - y1;
        const segLen = Math.hypot(dx, dy);
        if (segLen < 3) continue; // Local find right at mint — shown by node itself

        // Bow arc cleanly perpendicular (preferring upward/northward arc curvature)
        const bend = Math.min(52, Math.max(12, segLen * 0.24));
        let nx = -dy / segLen, ny = dx / segLen;
        if (ny > 0) { nx = -nx; ny = -ny; }
        const cx = (x1 + x2) / 2 + nx * bend;
        const cy = (y1 + y2) / 2 + ny * bend;

        const sw = 1.0 + (Math.log1p(f.val) / Math.log1p(maxFlowVal)) * 3.6;
        const op = 0.28 + (Math.log1p(f.val) / Math.log1p(maxFlowVal)) * 0.56;
        const col = originColor.get(f.mint_id) || "var(--chart-2)";
        parts.push(
          `<path class="flow-arc" data-mint-id="${f.mint_id}" data-cell-idx="${f.cell_idx}" data-phys="${f.phys}" data-groups="${f.groups}" data-km="${Math.round(f.distKm)}" d="M ${x1.toFixed(1)},${y1.toFixed(1)} Q ${cx.toFixed(1)},${cy.toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}" fill="none" stroke="${col}" stroke-width="${sw.toFixed(2)}" stroke-linecap="round" stroke-opacity="${op.toFixed(2)}" />`
        );
      }

      // Layer 3: Clickable Mint Origin Nodes (all principal/active mints so user can click any mint directly on map!)
      for (const m of DATA.mints) {
        if (m.latitude == null || m.longitude == null || !inBox(m.latitude, m.longitude)) continue;
        const mFlow = mintFlowTotals.get(m.mint_id) || 0;
        const isOrigin = originColor.has(m.mint_id);
        const isSel = m.mint_id === STATE.selectedMintId;
        if (!isOrigin && !isSel && mFlow === 0 && !m.principal) continue;
        const cx = px(m.longitude), cy = py(m.latitude);
        if (isOrigin || isSel) {
          const col = originColor.get(m.mint_id) || "var(--primary)";
          parts.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${isSel ? 8.5 : 6.5}" fill="${col}" fill-opacity="0.22" class="pointer-events-none" />`);
          parts.push(`<circle class="map-dot" data-mint-id="${m.mint_id}" data-flow="${mFlow}" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${isSel ? 5.2 : 4.2}" fill="${col}" stroke="var(--foreground)" stroke-width="${isSel ? 1.8 : 1.2}" />`);
          parts.push(`<text x="${(cx + 7).toFixed(1)}" y="${(cy + 3.5).toFixed(1)}" fill="var(--foreground)" font-size="11" font-weight="700" class="pointer-events-none">${esc(m.name.split(" ")[0])}</text>`);
        } else {
          parts.push(`<circle class="map-dot" data-mint-id="${m.mint_id}" data-flow="${mFlow}" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.0" fill="var(--background)" stroke="var(--foreground)" stroke-opacity="0.55" stroke-width="1" />`);
        }
      }

      // Compact inline legend in bottom-left of SVG
      parts.push(`<g transform="translate(8, ${H - 22})" class="pointer-events-none">`);
      parts.push(`<rect x="0" y="0" width="295" height="17" rx="3" fill="var(--card)" fill-opacity="0.88" stroke="var(--border)" stroke-width="0.6" />`);
      parts.push(`<circle cx="11" cy="8.5" r="3.5" fill="var(--chart-2)" stroke="var(--foreground)" stroke-width="1" /><text x="19" y="12" fill="var(--foreground)" font-size="10">Mint origin</text>`);
      parts.push(`<line x1="76" y1="8.5" x2="94" y2="8.5" stroke="var(--chart-2)" stroke-width="2.2" /><text x="99" y="12" fill="var(--foreground)" font-size="10">Flow arc</text>`);
      parts.push(`<circle cx="152" cy="8.5" r="3.8" fill="var(--chart-1)" fill-opacity="0.75" /><text x="160" y="12" fill="var(--foreground)" font-size="10">Findspot cluster (click mints)</text>`);
      parts.push(`</g>`);

      parts.push(`</svg>`);
      wrap.innerHTML = parts.join("");

      // Hover & click handlers for findspot dots, flow arcs, and mint origins
      wrap.querySelectorAll(".find-dot").forEach((el) => {
        el.addEventListener("mousemove", (e) => {
          const idx = Number(el.dataset.cellIdx);
          const c = cells[idx];
          const ct = cellTotals.get(idx);
          if (!c || !ct) return;
          const topMints = [...ct.byMint.entries()]
            .sort((a, b) => b[1] - a[1])
            .slice(0, 4)
            .map(([mid, v]) => `<div class="flex justify-between gap-3"><span>${esc(mintName(mid))}</span><span class="font-mono">${v.toLocaleString()}</span></div>`)
            .join("");
          tt.innerHTML = `
            <div class="font-semibold border-b border-[var(--card-border)] pb-1 mb-1">${esc(c.label)}</div>
            <div class="font-mono text-[var(--muted-foreground)] mb-1">${c.lat.toFixed(2)}&deg;N, ${c.lon.toFixed(2)}&deg;E &middot; ${ct.phys.toLocaleString()} coins (${ct.groups} groups)</div>
            <div class="space-y-0.5">${topMints}</div>
          `;
          positionTooltip(e);
        });
        el.addEventListener("mouseleave", () => tt.classList.add("hidden"));
      });

      wrap.querySelectorAll(".flow-arc").forEach((el) => {
        el.addEventListener("mousemove", (e) => {
          const mid = el.dataset.mintId;
          const c = cells[Number(el.dataset.cellIdx)];
          if (!c) return;
          tt.innerHTML = `
            <div class="font-semibold">${esc(mintName(mid))} &rarr; ${esc(c.label)}</div>
            <div class="font-mono mt-0.5">${Number(el.dataset.phys).toLocaleString()} physical coins (${el.dataset.groups} groups)</div>
            <div class="font-mono text-[var(--muted-foreground)] mt-0.5">Great-circle distance: ${Number(el.dataset.km).toLocaleString()} km</div>
          `;
          positionTooltip(e);
        });
        el.addEventListener("mouseleave", () => tt.classList.add("hidden"));
        el.addEventListener("click", () => {
          STATE.selectedMintId = el.dataset.mintId;
          STATE.flowScope = "selected";
          renderAll();
        });
      });

      wrap.querySelectorAll(".map-dot").forEach((el) => {
        el.addEventListener("mousemove", (e) => {
          const m = MINT_BY_ID.get(el.dataset.mintId);
          if (!m) return;
          tt.innerHTML = `
            <div class="font-semibold">${esc(m.name)} (${esc(m.region)})</div>
            <div class="font-mono mt-0.5">Geocoded outflow in era: ${Number(el.dataset.flow).toLocaleString()}</div>
            <div class="text-[var(--muted-foreground)] mt-0.5">Click to focus flows from this mint</div>
          `;
          positionTooltip(e);
        });
        el.addEventListener("mouseleave", () => tt.classList.add("hidden"));
        el.addEventListener("click", () => {
          STATE.selectedMintId = el.dataset.mintId;
          STATE.flowScope = "selected";
          renderAll();
        });
      });
    }

    function renderBiasComparison() {
      document.getElementById("bias-era-label").textContent = `${STATE.zoomStart}–${STATE.zoomEnd} CE · ${STATE.metal}`;
      const classes = [
        { id: "archaeological", label: "Archaeological (FLAME + NOMISMATA + Excav.)", col: "var(--chart-1)" },
        { id: "museum", label: "Museums (ANS + IKMK + NUMiD + Met)", col: "var(--chart-2)" },
        { id: "commercial", label: "Auctions & Ref (CNG + Wildwinds)", col: "var(--chart-3)" },
      ];

      const html = classes.map((cl) => {
        const ser = DATA.analytics.series[`${cl.id}|${STATE.metal}|${STATE.weightMode}|10`];
        const { totals, grand } = computeEraMintTotals(ser);
        const top = [...totals.entries()]
          .filter(([k]) => STATE.includeUnattrib || k !== "unattributed")
          .sort((a, b) => b[1] - a[1])
          .slice(0, 4);

        const barsHtml = grand > 0
          ? top.map(([mid, w]) => {
              const pct = (100 * w) / grand;
              return `
                <div class="space-y-0.5 cursor-pointer bias-mint-row" data-mint-id="${esc(mid)}">
                  <div class="flex justify-between">
                    <span class="text-[var(--foreground)]">${esc(mintName(mid))}</span>
                    <span class="font-mono text-[var(--muted-foreground)]">${pct.toFixed(1)}%</span>
                  </div>
                  <div class="w-full h-1.5 rounded bg-[var(--background)] overflow-hidden">
                    <div class="h-full rounded" style="width:${Math.min(100, pct).toFixed(1)}%;background:${cl.col}"></div>
                  </div>
                </div>
              `;
            }).join("")
          : `<div class="text-[var(--muted-foreground)] italic">No dated specimens in ${STATE.zoomStart}–${STATE.zoomEnd} CE for ${STATE.metal}.</div>`;

        return `
          <div class="p-2.5 rounded border border-[var(--card-border)] bg-[var(--background)]/40 space-y-1.5">
            <div class="flex items-center justify-between">
              <span class="font-semibold text-[var(--foreground)]">${cl.label}</span>
              <span class="font-mono text-[var(--muted-foreground)]">N=${Math.round(grand).toLocaleString()}</span>
            </div>
            ${barsHtml}
          </div>
        `;
      }).join("");

      const panel = document.getElementById("bias-panel");
      panel.innerHTML = html;
      panel.querySelectorAll(".bias-mint-row").forEach((el) => {
        el.addEventListener("click", () => {
          STATE.selectedMintId = el.dataset.mintId;
          renderAll();
        });
      });
    }

    function renderMetrology() {
      const met = DATA.analytics.metrology || { classes: [], series: {}, mint_series: {}, by_ruler: {}, standards: {}, reforms: [] };
      const pillsEl = document.getElementById("metrology-class-pills");
      const summaryEl = document.getElementById("metrology-summary");
      const container = document.getElementById("metrology-svg-wrap");
      const scorecardEl = document.getElementById("metrology-scorecard");
      const readout = document.getElementById("metrology-readout");
      const overlayLbl = document.getElementById("met-mint-overlay-label");

      const classes = met.classes || [];
      if (!classes.length) {
        container.innerHTML = `<div class="text-xs text-[var(--muted-foreground)] py-4">No weighed specimens available for metrology analysis.</div>`;
        scorecardEl.innerHTML = "";
        return;
      }

      if (!classes.some((c) => c.id === STATE.metClass)) {
        STATE.metClass = classes[0].id;
      }

      const shortLabel = {
        ae_follis: "Bronze Follis",
        av_standard: "Gold Standard",
        ar_silver: "Silver",
        el_bi_trachy: "EL/BI Trachy",
        av_fractional: "Gold Frac.",
        ae_small: "Bronze Small",
      };

      pillsEl.innerHTML = classes.map((c) => {
        const active = c.id === STATE.metClass;
        const cls = active
          ? "bg-[var(--primary)] text-[var(--primary-foreground)]"
          : "bg-[var(--background)] text-[var(--foreground)]";
        return `<button data-met-class="${c.id}" class="met-class-btn px-2 py-0.5 rounded border border-[var(--border)] ${cls}">
          ${esc(shortLabel[c.id] || c.label)} <span class="font-mono opacity-75">(${c.n_weighed.toLocaleString()})</span>
        </button>`;
      }).join("");

      pillsEl.querySelectorAll(".met-class-btn").forEach((b) => {
        b.addEventListener("click", () => {
          STATE.metClass = b.dataset.metClass;
          renderMetrology();
        });
      });

      const activeClassMeta = classes.find((c) => c.id === STATE.metClass) || classes[0];
      const allBins = met.series[STATE.metClass] || [];
      const isWeight = STATE.metMetric === "weight";
      const unit = isWeight ? "g" : "mm";

      const bins = allBins.filter((b) => {
        if (b.end < STATE.zoomStart || b.start > STATE.zoomEnd) return false;
        return isWeight ? b.w_med != null : (b.d_n > 0 && b.d_med != null);
      });

      // Selected-mint overlay bins
      const mintMap = (met.mint_series && met.mint_series[STATE.metClass]) || {};
      const selMintBinsRaw = STATE.metMintOverlay && STATE.selectedMintId && STATE.selectedMintId !== "unattributed"
        ? (mintMap[STATE.selectedMintId] || [])
        : [];
      const selMintBins = selMintBinsRaw.filter((b) => {
        if (b.end < STATE.zoomStart || b.start > STATE.zoomEnd) return false;
        return isWeight ? b.w_med != null : (b.d_n > 0 && b.d_med != null);
      });
      const selMintCount = selMintBins.reduce((a, b) => a + (isWeight ? b.n : b.d_n), 0);
      if (overlayLbl) {
        const mn = mintName(STATE.selectedMintId);
        overlayLbl.textContent = selMintBins.length
          ? `Overlay ${mn} (${selMintCount.toLocaleString()})`
          : `Overlay ${mn} (no data)`;
      }

      const eraCount = bins.reduce((a, b) => a + (isWeight ? b.n : b.d_n), 0);
      summaryEl.textContent = `${activeClassMeta.label} · ${eraCount.toLocaleString()} measured in ${STATE.zoomStart}–${STATE.zoomEnd} CE`;

      const width = Math.max(container.clientWidth || 960, 860);
      const leftPad = 188;
      const rightPad = 24;
      const plotW = width - leftPad - rightPad;

      const areaTop = 26;
      const areaH = 180;
      const axisY = areaTop + areaH + 17;
      const nTop = axisY + 12;
      const nH = 34;
      const totalH = nTop + nH + 16;

      const xScale = (yr) => {
        const c = Math.max(STATE.zoomStart, Math.min(STATE.zoomEnd, yr));
        return leftPad + ((c - STATE.zoomStart) / Math.max(1, STATE.zoomEnd - STATE.zoomStart)) * plotW;
      };

      if (!bins.length) {
        container.innerHTML = `<div class="text-xs text-[var(--muted-foreground)] py-6 text-center">No ${isWeight ? "weight" : "diameter"} measurements for ${esc(activeClassMeta.label)} in ${STATE.zoomStart}–${STATE.zoomEnd} CE.</div>`;
        scorecardEl.innerHTML = "";
        return;
      }

      const stds = isWeight ? ((met.standards && met.standards[STATE.metClass]) || []) : [];
      const valsHi = [
        ...bins.map((b) => isWeight ? b.w_p75 : b.d_p75),
        ...selMintBins.map((b) => isWeight ? b.w_med : b.d_med),
        ...stds.map((s) => s.g),
      ];
      const valsLo = [
        ...bins.map((b) => isWeight ? b.w_p25 : b.d_p25),
        ...selMintBins.map((b) => isWeight ? b.w_med : b.d_med),
      ];
      const rawMax = Math.max(...valsHi);
      const rawMin = Math.min(...valsLo);
      const yMin = (STATE.metClass === "av_standard" && isWeight) ? Math.max(0, Math.floor((rawMin - 0.4) * 2) / 2) : 0;
      const yMax = Math.max(yMin + 1, rawMax * 1.12);
      const yScale = (v) => areaTop + areaH - ((v - yMin) / Math.max(0.001, yMax - yMin)) * areaH;

      const maxN = Math.max(1, ...bins.map((b) => isWeight ? b.n : b.d_n));
      const yNScale = (v) => nTop + nH - (Math.log1p(v) / Math.log1p(maxN)) * (nH - 4);

      const span = STATE.zoomEnd - STATE.zoomStart;
      const step = span <= 300 ? 25 : span <= 500 ? 50 : 100;
      const ticks = [];
      for (let t = Math.ceil(STATE.zoomStart / step) * step; t <= STATE.zoomEnd; t += step) ticks.push(t);

      const lineCol = STATE.metClass.startsWith("av") ? "var(--chart-2)" : STATE.metClass === "ar_silver" ? "var(--chart-3)" : STATE.metClass === "el_bi_trachy" ? "var(--chart-4)" : "var(--chart-1)";
      const overlayCol = "var(--chart-5)";

      const parts = [];
      parts.push(`<svg id="met-svg" width="${width}" height="${totalH}" viewBox="0 0 ${width} ${totalH}" class="block select-none">`);

      // Ruler highlight band (activated on scorecard hover)
      parts.push(`<rect id="met-ruler-band" x="0" y="${areaTop}" width="0" height="${areaH}" fill="var(--primary)" fill-opacity="0" class="pointer-events-none" />`);

      // Y gridlines
      const ySteps = 4;
      for (let i = 0; i <= ySteps; i++) {
        const yv = yMin + ((yMax - yMin) * i) / ySteps;
        const y = yScale(yv);
        parts.push(`<line x1="${leftPad}" y1="${y.toFixed(1)}" x2="${width - rightPad}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-opacity="0.45" />`);
        const lbl = yMax - yMin < 5 ? yv.toFixed(1) : Math.round(yv);
        parts.push(`<text x="${leftPad - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" class="font-mono">${lbl}${unit}</text>`);
      }
      parts.push(`<text x="${leftPad - 8}" y="${areaTop - 7}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" font-weight="600">${isWeight ? "Median Weight (g)" : "Median Diam. (mm)"}</text>`);

      // Theoretical weight-standard reference lines
      for (const std of stds) {
        if (std.g < yMin || std.g > yMax) continue;
        const sy = yScale(std.g);
        parts.push(`<line x1="${leftPad}" y1="${sy.toFixed(1)}" x2="${width - rightPad}" y2="${sy.toFixed(1)}" stroke="var(--muted-foreground)" stroke-opacity="0.55" stroke-width="1" stroke-dasharray="3,4" />`);
        parts.push(`<text x="${(width - rightPad - 4).toFixed(1)}" y="${(sy - 3).toFixed(1)}" text-anchor="end" fill="var(--muted-foreground)" font-size="10" class="font-mono pointer-events-none">${esc(std.label)}</text>`);
      }

      // Vertical year gridlines & labels
      for (const t of ticks) {
        const x = xScale(t);
        parts.push(`<line x1="${x.toFixed(1)}" y1="${areaTop}" x2="${x.toFixed(1)}" y2="${areaTop + areaH}" stroke="var(--border)" stroke-opacity="0.3" stroke-dasharray="2,3" />`);
        parts.push(`<text x="${x.toFixed(1)}" y="${axisY}" text-anchor="middle" fill="var(--muted-foreground)" font-size="12" class="font-mono">${t}</text>`);
      }

      // Segment consecutive bins cleanly (break line/band across gaps > 60 years)
      const splitSegments = (arr) => {
        const segs = [];
        let cur = [];
        for (const b of arr) {
          if (cur.length && b.start - cur[cur.length - 1].start > 60) {
            segs.push(cur);
            cur = [];
          }
          cur.push(b);
        }
        if (cur.length) segs.push(cur);
        return segs;
      };

      // Draw Imperial IQR (p25-p75) shaded ribbons & median polylines
      for (const seg of splitSegments(bins)) {
        if (seg.length >= 2) {
          const upper = seg.map((b) => `${xScale((b.start + b.end) / 2).toFixed(1)},${yScale(isWeight ? b.w_p75 : b.d_p75).toFixed(1)}`);
          const lower = [...seg].reverse().map((b) => `${xScale((b.start + b.end) / 2).toFixed(1)},${yScale(isWeight ? b.w_p25 : b.d_p25).toFixed(1)}`);
          parts.push(`<polygon points="${upper.concat(lower).join(" ")}" fill="${lineCol}" fill-opacity="0.18" />`);

          const medPts = seg.map((b) => `${xScale((b.start + b.end) / 2).toFixed(1)},${yScale(isWeight ? b.w_med : b.d_med).toFixed(1)}`).join(" ");
          parts.push(`<polyline points="${medPts}" fill="none" stroke="${lineCol}" stroke-width="2.3" stroke-linejoin="round" stroke-linecap="round" />`);
        }
      }

      // Draw per-bin IQR whiskers, median points, and sample size bars
      for (const b of bins) {
        const midX = xScale((b.start + b.end) / 2);
        const medV = isWeight ? b.w_med : b.d_med;
        const p25 = isWeight ? b.w_p25 : b.d_p25;
        const p75 = isWeight ? b.w_p75 : b.d_p75;
        const cnt = isWeight ? b.n : b.d_n;
        const cy = yScale(medV);
        parts.push(`<line x1="${midX.toFixed(1)}" y1="${yScale(p75).toFixed(1)}" x2="${midX.toFixed(1)}" y2="${yScale(p25).toFixed(1)}" stroke="${lineCol}" stroke-opacity="0.45" stroke-width="1.2" />`);
        const r = Math.max(2.6, Math.min(5.2, 2.2 + Math.log1p(cnt) * 0.48));
        const isSmallN = cnt < 5;
        parts.push(`<circle cx="${midX.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${isSmallN ? "var(--background)" : lineCol}" stroke="${lineCol}" stroke-width="1.6" />`);

        const x1 = xScale(b.start), x2 = xScale(b.end + 1);
        const bw = Math.max(3, x2 - x1 - 1.2);
        const ny = yNScale(cnt);
        const nh = Math.max(2, nTop + nH - ny);
        parts.push(`<rect x="${x1.toFixed(1)}" y="${ny.toFixed(1)}" width="${bw.toFixed(1)}" height="${nh.toFixed(1)}" rx="1" fill="${lineCol}" fill-opacity="0.58" />`);
      }

      // Draw Selected-Mint dashed overlay curve & diamond points (when toggled & populated)
      const selMintByStart = new Map(selMintBins.map((b) => [b.start, b]));
      if (selMintBins.length) {
        for (const seg of splitSegments(selMintBins)) {
          if (seg.length >= 2) {
            const pts = seg.map((b) => `${xScale((b.start + b.end) / 2).toFixed(1)},${yScale(isWeight ? b.w_med : b.d_med).toFixed(1)}`).join(" ");
            parts.push(`<polyline points="${pts}" fill="none" stroke="${overlayCol}" stroke-width="2.0" stroke-dasharray="5,3" stroke-linejoin="round" />`);
          }
        }
        for (const b of selMintBins) {
          const midX = xScale((b.start + b.end) / 2);
          const cy = yScale(isWeight ? b.w_med : b.d_med);
          parts.push(`<rect x="${(midX - 3.2).toFixed(1)}" y="${(cy - 3.2).toFixed(1)}" width="6.4" height="6.4" transform="rotate(45 ${midX.toFixed(1)} ${cy.toFixed(1)})" fill="${overlayCol}" stroke="var(--background)" stroke-width="0.9" />`);
        }
      }

      // Inline legend top-left inside plot
      parts.push(`<g transform="translate(${leftPad + 8}, ${areaTop - 16})" class="pointer-events-none">`);
      parts.push(`<line x1="0" y1="6" x2="16" y2="6" stroke="${lineCol}" stroke-width="2.3" /><text x="20" y="9.5" fill="var(--foreground)" font-size="10">Imperial Median &amp; IQR</text>`);
      if (selMintBins.length) {
        parts.push(`<line x1="148" y1="6" x2="166" y2="6" stroke="${overlayCol}" stroke-width="2" stroke-dasharray="4,2" /><text x="171" y="9.5" fill="${overlayCol}" font-size="10" font-weight="600">${esc(mintName(STATE.selectedMintId))} Median</text>`);
      }
      parts.push(`</g>`);

      // Sample size strip label
      parts.push(`<text x="${leftPad - 8}" y="${nTop + 13}" text-anchor="end" fill="var(--muted-foreground)" font-size="11" font-weight="600">Measured N</text>`);
      parts.push(`<text x="${leftPad - 8}" y="${nTop + 26}" text-anchor="end" fill="var(--muted-foreground)" font-size="11" class="font-mono">(log scale)</text>`);
      parts.push(`<line x1="${leftPad}" y1="${nTop + nH}" x2="${width - rightPad}" y2="${nTop + nH}" stroke="var(--border)" stroke-opacity="0.6" />`);

      // Monetary Reform vertical callout lines
      const reforms = (met.reforms || []).filter((rf) =>
        rf.year >= STATE.zoomStart && rf.year <= STATE.zoomEnd && (!rf.classes || rf.classes.includes(STATE.metClass))
      );
      for (let i = 0; i < reforms.length; i++) {
        const rf = reforms[i];
        const rx = xScale(rf.year);
        parts.push(`<line x1="${rx.toFixed(1)}" y1="${areaTop}" x2="${rx.toFixed(1)}" y2="${nTop + nH}" stroke="var(--warning)" stroke-width="1.3" stroke-dasharray="4,3" stroke-opacity="0.82" />`);
        parts.push(`<circle cx="${rx.toFixed(1)}" cy="${areaTop + 5}" r="4" fill="var(--warning)" class="met-reform-dot cursor-pointer" data-reform-idx="${i}" />`);
        parts.push(`<text x="${(rx + 4).toFixed(1)}" y="${areaTop + 11}" fill="var(--warning)" font-size="10" font-weight="600" class="pointer-events-none">${rf.year}</text>`);
      }

      // Crosshair & hit overlay
      parts.push(`<line id="met-crosshair" x1="0" y1="${areaTop}" x2="0" y2="${nTop + nH}" stroke="var(--foreground)" stroke-opacity="0" stroke-width="1.2" class="pointer-events-none" />`);
      parts.push(`<rect id="met-hit" x="${leftPad}" y="${areaTop}" width="${plotW}" height="${nTop + nH - areaTop}" fill="transparent" class="cursor-crosshair" />`);
      parts.push(`</svg>`);
      container.innerHTML = parts.join("");

      const tt = document.getElementById("tooltip");
      container.querySelectorAll(".met-reform-dot").forEach((dot) => {
        dot.addEventListener("mousemove", (e) => {
          const rf = reforms[Number(dot.dataset.reformIdx)];
          if (!rf) return;
          tt.innerHTML = `<div class="font-semibold">${rf.year} CE: ${esc(rf.label)}</div><div class="text-[var(--muted-foreground)] mt-0.5">${esc(rf.desc)}</div>`;
          positionTooltip(e);
        });
        dot.addEventListener("mouseleave", () => tt.classList.add("hidden"));
      });

      const hit = document.getElementById("met-hit");
      const ch = document.getElementById("met-crosshair");
      hit.addEventListener("mousemove", (e) => {
        const rect = document.getElementById("met-svg").getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const yr = STATE.zoomStart + ((mx - leftPad) / plotW) * (STATE.zoomEnd - STATE.zoomStart);
        let best = null, bestDist = Infinity;
        for (const b of bins) {
          const mid = (b.start + b.end) / 2;
          const dist = Math.abs(yr - mid);
          if (dist < bestDist) { bestDist = dist; best = b; }
        }
        if (!best || bestDist > 30) {
          ch.setAttribute("stroke-opacity", "0");
          tt.classList.add("hidden");
          return;
        }
        const bx = xScale((best.start + best.end) / 2);
        ch.setAttribute("x1", bx);
        ch.setAttribute("x2", bx);
        ch.setAttribute("stroke-opacity", "0.55");

        const mbin = selMintByStart.get(best.start);
        const mintLine = mbin
          ? `<div style="color:${overlayCol}">${esc(mintName(STATE.selectedMintId))}: <span class="font-mono font-semibold">${isWeight ? mbin.w_med.toFixed(2) + " g" : (mbin.d_med != null ? mbin.d_med.toFixed(1) + " mm" : "—")}</span> <span class="font-mono opacity-80">(n=${isWeight ? mbin.n : mbin.d_n})</span></div>`
          : "";
        const diamLine = best.d_n > 0
          ? `<div>Diameter: <span class="font-mono font-semibold">${best.d_med.toFixed(1)} mm</span> <span class="font-mono text-[var(--muted-foreground)]">[IQR ${best.d_p25.toFixed(1)}–${best.d_p75.toFixed(1)} mm, n=${best.d_n}]</span></div>`
          : `<div class="text-[var(--muted-foreground)]">Diameter: no measurements in bin</div>`;

        readout.textContent = `${best.start}–${best.end} CE · Weight ${best.w_med.toFixed(2)}g [${best.w_p25.toFixed(2)}–${best.w_p75.toFixed(2)}g]${best.d_n > 0 ? ` · Diam ${best.d_med.toFixed(1)}mm` : ""} · N=${best.n} · ${best.top_ruler}`;

        tt.innerHTML = `
          <div class="font-semibold border-b border-[var(--card-border)] pb-1 mb-1">${best.start}–${best.end} CE <span class="font-normal text-[var(--muted-foreground)]">(${esc(best.top_ruler)})</span></div>
          <div class="space-y-0.5">
            <div>Imperial Wt: <span class="font-mono font-semibold">${best.w_med.toFixed(2)} g</span> <span class="font-mono text-[var(--muted-foreground)]">[IQR ${best.w_p25.toFixed(2)}–${best.w_p75.toFixed(2)} g]</span></div>
            ${mintLine}
            ${diamLine}
            <div class="text-[var(--muted-foreground)]">Top denom: ${esc(best.top_denom)} &middot; N=${best.n} weighed</div>
          </div>
        `;
        positionTooltip(e);
      });
      hit.addEventListener("mouseleave", () => {
        ch.setAttribute("stroke-opacity", "0");
        tt.classList.add("hidden");
      });

      // === Ruler-Level Debasement Scorecard ===
      const rulersAll = (met.by_ruler && met.by_ruler[STATE.metClass]) || [];
      const eraRulers = rulersAll.filter((r) => r.end >= STATE.zoomStart && r.start <= STATE.zoomEnd);
      if (!eraRulers.length) {
        scorecardEl.innerHTML = "";
        return;
      }
      const refG = activeClassMeta.ref_g;
      const refLbl = refG ? `vs ${refG.toFixed(2)}g std` : "vs median";
      const rowsHtml = eraRulers.map((r) => {
        const dSign = r.delta_pct > 0 ? "+" : "";
        const dCol = r.delta_pct <= -15 ? "text-[var(--error)]" : r.delta_pct <= -5 ? "text-[var(--warning)]" : "text-[var(--success)]";
        return `
          <tr class="border-t border-[var(--card-border)] hover:bg-[var(--secondary)]/25 cursor-pointer met-ruler-row" data-rstart="${r.start}" data-rend="${r.end}">
            <td class="py-1 pr-3 font-mono text-[var(--muted-foreground)] whitespace-nowrap">${r.start}–${r.end}</td>
            <td class="py-1 pr-3 font-medium text-[var(--foreground)] whitespace-nowrap">${esc(r.name)}</td>
            <td class="py-1 pr-3 text-[var(--muted-foreground)] whitespace-nowrap">${esc(r.top_denom)}</td>
            <td class="py-1 pr-3 font-mono font-semibold text-right whitespace-nowrap">${r.w_med.toFixed(2)} g</td>
            <td class="py-1 pr-3 font-mono text-[var(--muted-foreground)] text-right whitespace-nowrap">[${r.w_p25.toFixed(2)}–${r.w_p75.toFixed(2)}]</td>
            <td class="py-1 pr-3 font-mono text-right whitespace-nowrap">${r.d_med != null ? r.d_med.toFixed(1) + " mm" : "—"}</td>
            <td class="py-1 pr-3 font-mono font-semibold text-right whitespace-nowrap ${dCol}">${dSign}${r.delta_pct.toFixed(1)}%</td>
            <td class="py-1 font-mono text-[var(--muted-foreground)] text-right whitespace-nowrap">${r.n.toLocaleString()}</td>
          </tr>
        `;
      }).join("");

      scorecardEl.innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-2 mb-1.5">
          <span class="font-semibold text-[var(--foreground)]">Ruler-Level Metrology &amp; Debasement Scorecard (${eraRulers.length} rulers in ${STATE.zoomStart}–${STATE.zoomEnd} CE)</span>
          <span class="text-[var(--muted-foreground)]">Hover any reign to highlight its span on the chart above</span>
        </div>
        <div class="overflow-x-auto max-h-52 overflow-y-auto rounded border border-[var(--card-border)]">
          <table class="w-full text-left text-xs border-collapse">
            <thead class="sticky top-0 bg-[var(--card)] border-b border-[var(--border)]">
              <tr class="text-[var(--muted-foreground)]">
                <th class="py-1.5 px-2 font-medium">Reign</th>
                <th class="py-1.5 pr-3 font-medium">Emperor / Authority</th>
                <th class="py-1.5 pr-3 font-medium">Top Denomination</th>
                <th class="py-1.5 pr-3 font-medium text-right">Median Wt</th>
                <th class="py-1.5 pr-3 font-medium text-right">IQR (p25–p75)</th>
                <th class="py-1.5 pr-3 font-medium text-right">Diam.</th>
                <th class="py-1.5 pr-3 font-medium text-right">${esc(refLbl)}</th>
                <th class="py-1.5 px-2 font-medium text-right">N</th>
              </tr>
            </thead>
            <tbody class="[&>tr>td:first-child]:pl-2 [&>tr>td:last-child]:pr-2">${rowsHtml}</tbody>
          </table>
        </div>
      `;

      const band = document.getElementById("met-ruler-band");
      scorecardEl.querySelectorAll(".met-ruler-row").forEach((tr) => {
        tr.addEventListener("mouseenter", () => {
          const rs = Number(tr.dataset.rstart), re = Number(tr.dataset.rend);
          const x1 = xScale(Math.max(STATE.zoomStart, rs));
          const x2 = xScale(Math.min(STATE.zoomEnd, re));
          band.setAttribute("x", x1.toFixed(1));
          band.setAttribute("width", Math.max(4, x2 - x1).toFixed(1));
          band.setAttribute("fill-opacity", "0.14");
        });
        tr.addEventListener("mouseleave", () => {
          band.setAttribute("fill-opacity", "0");
        });
      });
    }

    function renderGantt(eraTotals) {
      const container = document.getElementById("gantt-svg-wrap");
      const width = Math.max(container.clientWidth || 960, 860);
      const leftPad = 188;
      const rightPad = 24;
      const plotW = width - leftPad - rightPad;
      const rowH = 22;
      const groupH = 22;

      const xScale = (yr) => {
        const c = Math.max(STATE.zoomStart, Math.min(STATE.zoomEnd, yr));
        return leftPad + ((c - STATE.zoomStart) / Math.max(1, STATE.zoomEnd - STATE.zoomStart)) * plotW;
      };

      const visibleMints = DATA.mints.filter((m) =>
        m.periods.some((p) => p.status !== "dismissed" && p.end_year >= STATE.zoomStart && p.start_year <= STATE.zoomEnd)
      );

      const rows = [];
      let y = 24;
      for (const region of DATA.meta.region_order) {
        const list = visibleMints.filter((m) => m.region === region);
        if (!list.length) continue;
        rows.push({ type: "group", region, count: list.length, y });
        y += groupH;
        for (const m of list) {
          rows.push({ type: "mint", mint: m, y });
          y += rowH;
        }
        y += 4;
      }
      const totalH = Math.max(y + 12, 120);

      const span = STATE.zoomEnd - STATE.zoomStart;
      const step = span <= 300 ? 25 : span <= 500 ? 50 : 100;
      const ticks = [];
      for (let t = Math.ceil(STATE.zoomStart / step) * step; t <= STATE.zoomEnd; t += step) ticks.push(t);

      const parts = [];
      parts.push(`<svg id="gantt-svg" width="${width}" height="${totalH}" viewBox="0 0 ${width} ${totalH}" class="block select-none">`);
      for (const t of ticks) {
        const x = xScale(t);
        parts.push(`<line x1="${x}" y1="16" x2="${x}" y2="${totalH - 6}" stroke="var(--border)" stroke-opacity="0.45" stroke-dasharray="2,3" />`);
        parts.push(`<text x="${x}" y="12" text-anchor="middle" fill="var(--muted-foreground)" font-size="12" class="font-mono">${t}</text>`);
      }

      for (const r of rows) {
        if (r.type === "group") {
          parts.push(`<rect x="0" y="${r.y}" width="${width}" height="${groupH - 2}" rx="3" fill="var(--secondary)" fill-opacity="0.3" />`);
          parts.push(`<text x="8" y="${r.y + 15}" fill="var(--foreground)" font-size="12" font-weight="600">${esc(r.region)} (${r.count})</text>`);
        } else {
          const m = r.mint;
          const isSel = m.mint_id === STATE.selectedMintId;
          const share = eraTotals.grand > 0 ? (100 * (eraTotals.totals.get(m.mint_id) || 0)) / eraTotals.grand : 0;
          parts.push(`<g class="mint-row cursor-pointer" data-mint-id="${m.mint_id}">`);
          parts.push(`<rect class="row-bg" x="0" y="${r.y}" width="${width}" height="${rowH}" fill="${isSel ? "var(--primary)" : "transparent"}" opacity="${isSel ? "0.12" : "0"}" />`);
          const shareTag = share >= 0.5 ? ` (${share.toFixed(0)}%)` : "";
          parts.push(`<text x="${leftPad - 8}" y="${r.y + 15}" text-anchor="end" fill="${isSel ? "var(--primary)" : "var(--foreground)"}" font-size="12" font-weight="${m.principal || isSel ? "600" : "400"}">${esc((m.principal ? "★ " : "") + m.name + shareTag)}</text>`);
          for (const p of m.periods) {
            if (p.status === "dismissed" || p.end_year < STATE.zoomStart || p.start_year > STATE.zoomEnd) continue;
            const x1 = xScale(p.start_year);
            const x2 = xScale(p.end_year);
            const bw = Math.max(4, x2 - x1);
            const col = share > 0 ? "var(--chart-1)" : "var(--muted-foreground)";
            const op = share > 0 ? (0.45 + Math.min(0.5, share / 40)) : 0.35;
            parts.push(`<rect class="gantt-bar" x="${x1.toFixed(1)}" y="${r.y + 4}" width="${bw.toFixed(1)}" height="${rowH - 8}" rx="3" fill="${col}" fill-opacity="${op.toFixed(2)}" />`);
          }
          parts.push(`</g>`);
        }
      }
      parts.push(`</svg>`);
      container.innerHTML = parts.join("");

      container.querySelectorAll(".mint-row").forEach((el) => {
        el.addEventListener("click", () => {
          STATE.selectedMintId = el.dataset.mintId;
          renderAll();
        });
      });
    }

    function renderDetail(eraTotals) {
      const mid = STATE.selectedMintId;
      const mint = MINT_BY_ID.get(mid);
      const el = document.getElementById("detail-content");
      const samples = DATA.analytics.sample_specimens[mid] || [];
      const eraW = eraTotals.totals.get(mid) || 0;
      const eraPct = eraTotals.grand > 0 ? (100 * eraW) / eraTotals.grand : 0;

      const sampleRows = samples.length
        ? samples.map((s) => `
          <tr class="border-t border-[var(--card-border)]">
            <td class="py-1.5 pr-3 font-mono whitespace-nowrap">${s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener" class="text-[var(--link)] hover:underline">${esc(s.source_id)}:${esc(s.record_id)}</a>` : `${esc(s.source_id)}:${esc(s.record_id)}`}</td>
            <td class="py-1.5 pr-3">${esc(s.ruler)}</td>
            <td class="py-1.5 pr-3 font-mono">${esc(s.dates)}</td>
            <td class="py-1.5 pr-3 font-mono">${esc(s.metal)}</td>
            <td class="py-1.5 pr-3">${esc(s.denomination)}</td>
            <td class="py-1.5 pr-3 font-mono">${s.weight_g != null ? s.weight_g.toFixed(2) + "g" : (s.qty > 1 ? "qty=" + s.qty : "—")}</td>
            <td class="py-1.5 pr-3 font-mono">${s.price_usd != null ? "$" + s.price_usd : (s.findspot ? esc(s.findspot) : "—")}</td>
            <td class="py-1.5 text-[var(--muted-foreground)]">${esc(s.refs || "—")}</td>
          </tr>
        `).join("")
        : `<tr><td colspan="8" class="py-2 text-[var(--muted-foreground)]">No specimens archived for this mint yet.</td></tr>`;

      const headerHtml = mint
        ? `
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 class="text-base font-semibold text-[var(--foreground)]">
                ${mint.principal ? "★ " : ""}${esc(mint.name)}
                <span class="text-xs font-normal text-[var(--muted-foreground)] ml-1">(${esc(mint.region)} &middot; ${esc(mint.modern_country)})</span>
              </h2>
              <p class="text-xs text-[var(--muted-foreground)] mt-0.5">${esc(mint.notes)}</p>
            </div>
            <div class="text-right font-mono text-xs">
              <div class="font-semibold text-[var(--foreground)]">Selected Era Share: ${eraPct.toFixed(1)}%</div>
              <div class="text-[var(--muted-foreground)]">Aoristic N = ${eraW.toFixed(1)}</div>
            </div>
          </div>
        `
        : `<h2 class="text-base font-semibold text-[var(--foreground)]">Unattributed / Uncertain Mint (${eraPct.toFixed(1)}% in selected era)</h2>`;

      el.innerHTML = `
        <div class="space-y-3">
          ${headerHtml}
          <div>
            <div class="font-semibold text-[var(--foreground)] mb-1.5">Representative Archived Specimens (${samples.length} shown from local SQLite)</div>
            <div class="overflow-x-auto">
              <table class="w-full text-left text-xs border-collapse">
                <thead>
                  <tr class="text-[var(--muted-foreground)] border-b border-[var(--border)]">
                    <th class="py-1.5 pr-3 font-medium">Source:ID</th>
                    <th class="py-1.5 pr-3 font-medium">Ruler</th>
                    <th class="py-1.5 pr-3 font-medium">Dates</th>
                    <th class="py-1.5 pr-3 font-medium">Metal</th>
                    <th class="py-1.5 pr-3 font-medium">Denomination</th>
                    <th class="py-1.5 pr-3 font-medium">Wt / Qty</th>
                    <th class="py-1.5 pr-3 font-medium">Price / Findspot</th>
                    <th class="py-1.5 font-medium">Catalog Refs</th>
                  </tr>
                </thead>
                <tbody>${sampleRows}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;
    }

    function updateButtons() {
      const setActive = (selector, pred) => {
        document.querySelectorAll(selector).forEach((b) => {
          const active = pred(b);
          b.classList.toggle("bg-[var(--primary)]", active);
          b.classList.toggle("text-[var(--primary-foreground)]", active);
          b.classList.toggle("bg-[var(--background)]", !active);
          b.classList.toggle("text-[var(--foreground)]", !active);
        });
      };
      setActive(".src-btn", (b) => b.dataset.src === STATE.sourceClass);
      setActive(".zoom-btn", (b) => {
        const [s, e] = b.dataset.zoom.split(",").map(Number);
        return s === STATE.zoomStart && e === STATE.zoomEnd;
      });
      setActive(".map-mode-btn", (b) => b.dataset.mapMode === STATE.mapMode);
      setActive(".flow-scope-btn", (b) => b.dataset.flowScope === STATE.flowScope);
      setActive(".met-metric-btn", (b) => b.dataset.metMetric === STATE.metMetric);
    }

    function renderAll() {
      updateButtons();
      const ser = currentSeries();
      const eraTotals = computeEraMintTotals(ser);
      renderKpis(ser, eraTotals);
      renderShareChart(ser, eraTotals);
      renderMap(eraTotals);
      renderBiasComparison();
      renderMetrology();
      renderGantt(eraTotals);
      renderDetail(eraTotals);
    }

    document.querySelectorAll(".src-btn").forEach((b) => {
      b.addEventListener("click", () => { STATE.sourceClass = b.dataset.src; renderAll(); });
    });
    document.querySelectorAll(".zoom-btn").forEach((b) => {
      b.addEventListener("click", () => {
        const [s, e] = b.dataset.zoom.split(",").map(Number);
        STATE.zoomStart = s; STATE.zoomEnd = e; renderAll();
      });
    });
    document.querySelectorAll(".map-mode-btn").forEach((b) => {
      b.addEventListener("click", () => { STATE.mapMode = b.dataset.mapMode; renderAll(); });
    });
    document.querySelectorAll(".flow-scope-btn").forEach((b) => {
      b.addEventListener("click", () => { STATE.flowScope = b.dataset.flowScope; renderAll(); });
    });
    document.querySelectorAll(".met-metric-btn").forEach((b) => {
      b.addEventListener("click", () => {
        STATE.metMetric = b.dataset.metMetric;
        updateButtons();
        renderMetrology();
      });
    });
    document.getElementById("met-mint-overlay-cb").addEventListener("change", (e) => {
      STATE.metMintOverlay = e.target.checked;
      renderMetrology();
    });
    document.getElementById("metal-select").addEventListener("change", (e) => { STATE.metal = e.target.value; renderAll(); });
    document.getElementById("ymode-select").addEventListener("change", (e) => { STATE.yMode = e.target.value; renderAll(); });
    document.getElementById("weight-select").addEventListener("change", (e) => { STATE.weightMode = e.target.value; renderAll(); });
    document.getElementById("unattrib-cb").addEventListener("change", (e) => { STATE.includeUnattrib = e.target.checked; renderAll(); });

    window.addEventListener("resize", renderAll);
    window.addEventListener("themechange", renderAll);

    renderAll();
  </script>
</body>
</html>
"""
