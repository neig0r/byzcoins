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
        "sample_specimens": samples_slim,
    }


def render_dashboard_html(payload: dict[str, Any]) -> str:
    """Render a self-contained interactive Minting Share + Lifespan + Map dashboard HTML."""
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
  <title>Byzantine Minting Volume &amp; Lifespan Dashboard (498–1461 CE)</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    .gantt-bar, .map-dot { transition: opacity 120ms ease, filter 120ms ease; cursor: pointer; }
    .gantt-bar:hover, .map-dot:hover { filter: brightness(1.15); }
    .mint-row:hover .row-bg { fill: var(--accent); opacity: 0.14; }
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased min-h-screen">
  <div class="max-w-7xl mx-auto px-4 sm:px-6 py-5 space-y-4">
    <!-- Header -->
    <header class="flex flex-col lg:flex-row lg:items-end justify-between gap-3 pb-3 border-b border-[var(--border)]">
      <div class="min-w-0">
        <h1 class="text-xl sm:text-2xl font-semibold tracking-tight text-[var(--foreground)]">
          Byzantine Minting Volume &amp; Operating Lifespans (498–1461 CE)
        </h1>
        <p class="text-xs text-[var(--muted-foreground)] mt-1">
          Aoristic temporal share estimation across Archaeological Finds (FLAME), Museums (ANS MANTIS, IKMK Berlin, Nomisma), &amp; Commercial/Auction Archives (CNG, Wildwinds)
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
          <button data-src="archaeological" class="src-btn px-2.5 py-1 rounded border border-[var(--border)]">Archaeological (FLAME)</button>
          <button data-src="museum" class="src-btn px-2.5 py-1 rounded border border-[var(--border)]">Museums (ANS + IKMK)</button>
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

    <!-- Middle Row: Geographic Map + Source-Class Bias Comparison -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
      <!-- Panel 2: Mediterranean Mint Map -->
      <section class="lg:col-span-7 bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
        <div class="flex items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
          <span class="font-semibold text-[var(--foreground)]">Geographic Share Distribution (Selected Era &amp; Stratum)</span>
          <span class="text-[var(--muted-foreground)]">Bubble area ∝ estimated % share &middot; Click to inspect</span>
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

    <!-- Panel 4: Synchronized Mint Lifespan Gantt Swimlanes -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
        <span class="font-semibold text-[var(--foreground)]">Curated Mint Operating Lifespans &amp; Corpus Coverage</span>
        <span class="text-[var(--muted-foreground)]">Click any mint row to inspect detailed coins &amp; citations below</span>
      </div>
      <div class="w-full overflow-x-auto">
        <div id="gantt-svg-wrap" class="min-w-[820px]"></div>
      </div>
    </section>

    <!-- Panel 5: Mint & Specimen Detail Inspector -->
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

      return {
        meta: PACKED.meta,
        mints: PACKED.mints,
        emperors: PACKED.emperors,
        events: PACKED.events,
        analytics: {
          mint_names: mintNames,
          corpus_summary: PACKED.corpus_summary,
          series,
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
    };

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
      const W = 580, H = 290;
      const minLon = -6, maxLon = 43, minLat = 29, maxLat = 47;
      const px = (lon) => ((lon - minLon) / (maxLon - minLon)) * W;
      const py = (lat) => H - ((lat - minLat) / (maxLat - minLat)) * H;

      // Simplified Mediterranean / Black Sea landmass reference polygons for clean geographic orientation
      const coasts = [
        // Iberia + France + Italy + Balkans + Greece
        "M -6,36 L -1,37 L 3,42 L 7,43.5 L 9,44.4 L 12.5,41.9 L 15.8,38.1 L 18.4,40.1 L 16,41.8 L 12.4,44.5 L 13.7,45.6 L 16.5,43.5 L 19.4,41.2 L 20.8,39 L 22.5,36.8 L 24,38 L 22.9,40.6 L 26.5,40.9 L 28.9,41.1 L 27.8,43.2 L 30.5,46 L 33.5,44.6 L 36.5,45.2 L 41,42 L 43,42 L 43,47 L -6,47 Z",
        // Anatolia + Levant
        "M 26.2,40 L 29,41.1 L 35,42 L 41.5,41.2 L 43,39 L 43,31 L 34.5,31.2 L 35.2,33 L 36.1,36.6 L 33.9,36.2 L 30.5,36.5 L 27.1,38.4 L 26.2,40 Z",
        // North Africa
        "M -6,35.8 L 0,35.8 L 6.5,36.9 L 10.5,37 L 11,33.5 L 15,32.2 L 20,32.1 L 25,31.6 L 30,31.2 L 32.5,31.2 L 34.5,31.2 L 34.5,29 L -6,29 Z",
        // Sicily
        "M 12.5,37.8 L 15.6,38.2 L 15.1,36.7 L 12.5,37.8 Z",
        // Sardinia
        "M 8.2,41.1 L 9.8,41.1 L 9.5,38.9 L 8.3,39.1 Z",
        // Cyprus
        "M 32.3,35.1 L 34.6,35.6 L 33.8,34.7 L 32.3,35.1 Z",
      ];

      const parts = [];
      parts.push(`<svg viewBox="0 0 ${W} ${H}" class="w-full h-auto rounded border border-[var(--card-border)] bg-[var(--background)]">`);
      for (const path of coasts) {
        const d = path.replace(/(-?\\d+(?:\\.\\d+)?),(-?\\d+(?:\\.\\d+)?)/g, (_, lo, la) => `${px(Number(lo)).toFixed(1)},${py(Number(la)).toFixed(1)}`);
        parts.push(`<path d="${d}" fill="var(--secondary)" fill-opacity="0.28" stroke="var(--border)" stroke-width="0.9" />`);
      }

      const maxShare = Math.max(1, ...DATA.mints.map((m) => eraTotals.grand > 0 ? (100 * (eraTotals.totals.get(m.mint_id) || 0)) / eraTotals.grand : 0));

      // Draw mints sorted so smaller bubbles sit above huge ones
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
          parts.push(`<text x="${(cx + r + 3).toFixed(1)}" y="${(cy + 4).toFixed(1)}" fill="var(--foreground)" font-size="12" font-weight="${isSel ? "700" : "500"}" class="pointer-events-none">${esc(m.name.split(" ")[0])}${share >= 1 ? ` ${share.toFixed(0)}%` : ""}</text>`);
        }
      }
      parts.push(`</svg>`);
      wrap.innerHTML = parts.join("");

      const tt = document.getElementById("tooltip");
      wrap.querySelectorAll(".map-dot").forEach((el) => {
        el.addEventListener("mousemove", (e) => {
          const m = MINT_BY_ID.get(el.dataset.mintId);
          if (!m) return;
          tt.innerHTML = `
            <div class="font-semibold">${esc(m.name)} (${esc(m.region)})</div>
            <div class="font-mono mt-0.5">Era share: ${el.dataset.share}% (aoristic N=${el.dataset.w})</div>
            <div class="text-[var(--muted-foreground)] mt-0.5">Click to inspect detailed coins</div>
          `;
          positionTooltip(e);
        });
        el.addEventListener("mouseleave", () => tt.classList.add("hidden"));
        el.addEventListener("click", () => {
          STATE.selectedMintId = el.dataset.mintId;
          renderAll();
        });
      });
    }

    function renderBiasComparison() {
      document.getElementById("bias-era-label").textContent = `${STATE.zoomStart}–${STATE.zoomEnd} CE · ${STATE.metal}`;
      const classes = [
        { id: "archaeological", label: "Archaeological Finds (FLAME)", col: "var(--chart-1)" },
        { id: "museum", label: "Museums (ANS MANTIS + IKMK)", col: "var(--chart-2)" },
        { id: "commercial", label: "Auctions & Ref (CNG + Wildwinds)", col: "var(--chart-3)" },
      ];

      const html = classes.map((cl) => {
        const ser = DATA.analytics.series[`${cl.id}|${STATE.metal}|${STATE.weightMode}|10`];
        const { totals, grand, clusters } = computeEraMintTotals(ser);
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
      document.querySelectorAll(".src-btn").forEach((b) => {
        const active = b.dataset.src === STATE.sourceClass;
        b.classList.toggle("bg-[var(--primary)]", active);
        b.classList.toggle("text-[var(--primary-foreground)]", active);
        b.classList.toggle("bg-[var(--background)]", !active);
        b.classList.toggle("text-[var(--foreground)]", !active);
      });
      document.querySelectorAll(".zoom-btn").forEach((b) => {
        const [s, e] = b.dataset.zoom.split(",").map(Number);
        const active = s === STATE.zoomStart && e === STATE.zoomEnd;
        b.classList.toggle("bg-[var(--primary)]", active);
        b.classList.toggle("text-[var(--primary-foreground)]", active);
        b.classList.toggle("bg-[var(--background)]", !active);
        b.classList.toggle("text-[var(--foreground)]", !active);
      });
    }

    function renderAll() {
      updateButtons();
      const ser = currentSeries();
      const eraTotals = computeEraMintTotals(ser);
      renderKpis(ser, eraTotals);
      renderShareChart(ser, eraTotals);
      renderMap(eraTotals);
      renderBiasComparison();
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
