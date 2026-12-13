"""Export curated mints, operating periods, emperors, and events to JSON and self-contained HTML."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from byzcoins.config import ProjectPaths
from byzcoins.db import open_db

REGION_ORDER = [
    "Capital & Anatolia",
    "Balkans & Black Sea",
    "Levant & Egypt",
    "Aegean & Cyprus",
    "North Africa & Spain",
    "Italy & Sicily",
]


def build_timeline_payload(paths: ProjectPaths) -> dict[str, Any]:
    """Query SQLite and assemble a structured payload for the Mint Lifespan Gantt Timeline."""
    with open_db(paths.coins_db) as conn:
        mints_rows = conn.execute("SELECT * FROM mints").fetchall()
        period_rows = conn.execute(
            "SELECT * FROM mint_periods ORDER BY start_year ASC, end_year ASC"
        ).fetchall()
        emperor_rows = conn.execute(
            "SELECT * FROM emperors ORDER BY reign_start ASC, reign_end ASC"
        ).fetchall()
        event_rows = conn.execute(
            "SELECT * FROM historical_events ORDER BY year ASC"
        ).fetchall()

    periods_by_mint: dict[str, list[dict[str, Any]]] = {}
    all_periods: list[dict[str, Any]] = []
    for p in period_rows:
        item = {
            "period_id": p["period_id"],
            "mint_id": p["mint_id"],
            "start_year": p["start_year"],
            "end_year": p["end_year"],
            "date_precision": p["date_precision"],
            "authority_group": p["authority_group"],
            "authority_label": p["authority_label"],
            "metals": json.loads(p["metals_json"]),
            "officina_count": p["officina_count"],
            "status": p["status"],
            "citations": json.loads(p["citations_json"]),
            "notes": p["notes"],
        }
        periods_by_mint.setdefault(p["mint_id"], []).append(item)
        all_periods.append(item)

    region_rank = {r: idx for idx, r in enumerate(REGION_ORDER)}
    mints: list[dict[str, Any]] = []
    for m in mints_rows:
        mp = periods_by_mint.get(m["mint_id"], [])
        first_year = min((p["start_year"] for p in mp), default=9999)
        mints.append(
            {
                "mint_id": m["mint_id"],
                "name": m["name"],
                "ancient_names": json.loads(m["ancient_names_json"]),
                "region": m["region"],
                "modern_country": m["modern_country"],
                "latitude": m["latitude"],
                "longitude": m["longitude"],
                "principal": bool(m["principal"]),
                "nomisma_uri": m["nomisma_uri"],
                "pleiades_uri": m["pleiades_uri"],
                "wikidata_qid": m["wikidata_qid"],
                "mintmarks": json.loads(m["mintmarks_json"]),
                "notes": m["notes"],
                "first_year": first_year,
                "periods": mp,
            }
        )

    mints.sort(
        key=lambda x: (
            region_rank.get(x["region"], 99),
            0 if x["principal"] else 1,
            x["first_year"],
            x["name"],
        )
    )

    emperors = [
        {
            "ruler_id": e["ruler_id"],
            "name": e["name"],
            "dynasty": e["dynasty"],
            "reign_start": e["reign_start"],
            "reign_end": e["reign_end"],
            "authority_group": e["authority_group"],
            "nomisma_uri": e["nomisma_uri"],
            "notes": e["notes"],
        }
        for e in emperor_rows
    ]

    events = [
        {
            "event_id": ev["event_id"],
            "year": ev["year"],
            "end_year": ev["end_year"],
            "label": ev["label"],
            "category": ev["category"],
            "description": ev["description"],
        }
        for ev in event_rows
    ]

    active_by_year = []
    for y in range(498, 1462):
        imp_active = {
            p["mint_id"]
            for p in all_periods
            if p["status"] != "dismissed"
            and p["authority_group"] == "imperial"
            and p["start_year"] <= y <= p["end_year"]
        }
        all_active = {
            p["mint_id"]
            for p in all_periods
            if p["status"] != "dismissed"
            and p["start_year"] <= y <= p["end_year"]
        }
        active_by_year.append(
            {"year": y, "imperial": len(imp_active), "all": len(all_active)}
        )

    peak_imperial = max(active_by_year, key=lambda x: x["imperial"])
    peak_all = max(active_by_year, key=lambda x: x["all"])

    return {
        "meta": {
            "min_year": 498,
            "max_year": 1461,
            "mint_count": len(mints),
            "period_count": len(all_periods),
            "emperor_count": len(emperors),
            "event_count": len(events),
            "region_order": REGION_ORDER,
            "peak_imperial_active": peak_imperial,
            "peak_all_active": peak_all,
        },
        "mints": mints,
        "emperors": emperors,
        "events": events,
    }


def render_timeline_html(payload: dict[str, Any]) -> str:
    """Render a self-contained interactive Mint Lifespan Gantt Timeline HTML page."""
    embedded_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace(
        "</", "<\\/"
    )
    return _HTML_TEMPLATE.replace("__TIMELINE_DATA_JSON__", embedded_json)


def export_timeline_json(paths: ProjectPaths, out_path: Path | None = None) -> Path:
    payload = build_timeline_payload(paths)
    target = out_path or (paths.exports_dir / "mint_timeline_data.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return target


def export_timeline_html(paths: ProjectPaths, out_path: Path | None = None) -> Path:
    payload = build_timeline_payload(paths)
    target = out_path or (paths.exports_dir / "mint_timeline.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_timeline_html(payload), encoding="utf-8")
    return target


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Byzantine Mints Lifespan Timeline (498–1461 CE)</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    .gantt-bar { transition: opacity 120ms ease, filter 120ms ease; cursor: pointer; }
    .gantt-bar:hover { filter: brightness(1.12); }
    .mint-row:hover .row-bg { fill: var(--accent); opacity: 0.14; }
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased min-h-screen">
  <div class="max-w-7xl mx-auto px-4 sm:px-6 py-5 space-y-4">
    <!-- Header -->
    <header class="flex flex-col sm:flex-row sm:items-end justify-between gap-3 pb-3 border-b border-[var(--border)]">
      <div class="min-w-0">
        <h1 class="text-xl sm:text-2xl font-semibold tracking-tight text-[var(--foreground)]">
          Byzantine Mint Centers &amp; Operating Lifespans (498–1461 CE)
        </h1>
        <p class="text-xs text-[var(--muted-foreground)] mt-1">
          Phase 1 Curated Registry (DOC, Hendy 1985, Grierson, MIB, Sear) &middot; Click any mint bar to inspect citations, mintmarks, and periods
        </p>
      </div>
      <div class="flex flex-wrap gap-2 text-xs" id="kpi-strip"></div>
    </header>

    <!-- Controls Card -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <!-- Era Zoom Presets -->
        <div class="flex flex-wrap items-center gap-1.5 text-xs">
          <span class="text-[var(--muted-foreground)] mr-1 font-medium">Era:</span>
          <button data-zoom="498,1461" class="zoom-btn px-2.5 py-1 rounded border border-[var(--border)] font-medium">Full (498–1461)</button>
          <button data-zoom="498,755" class="zoom-btn px-2.5 py-1 rounded border border-[var(--border)]">Early Peak &amp; Crisis (498–755)</button>
          <button data-zoom="750,1100" class="zoom-btn px-2.5 py-1 rounded border border-[var(--border)]">Middle Contraction (750–1100)</button>
          <button data-zoom="1080,1461" class="zoom-btn px-2.5 py-1 rounded border border-[var(--border)]">Komnenian &amp; Late (1080–1461)</button>
        </div>
        <!-- Search -->
        <div class="flex items-center gap-2 min-w-0">
          <input
            id="search-input"
            type="search"
            placeholder="Filter mint or mark (e.g. THEUP, SCL)..."
            class="text-xs px-2.5 py-1.5 rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)] placeholder:text-[var(--placeholder)] w-56 max-w-full focus:outline-none focus:ring-1 focus:ring-[var(--primary)]"
          />
        </div>
      </div>

      <div class="flex flex-wrap items-center justify-between gap-x-5 gap-y-2 pt-2 border-t border-[var(--card-border)] text-xs">
        <!-- Authority filters -->
        <div class="flex flex-wrap items-center gap-3">
          <span class="text-[var(--muted-foreground)] font-medium">Authority:</span>
          <label class="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" class="auth-cb accent-[var(--primary)]" value="imperial" checked />
            <span class="inline-block w-2.5 h-2.5 rounded-sm" style="background: var(--chart-1)"></span>
            Imperial
          </label>
          <label class="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" class="auth-cb accent-[var(--primary)]" value="successor_state" checked />
            <span class="inline-block w-2.5 h-2.5 rounded-sm" style="background: var(--chart-2)"></span>
            Successor States
          </label>
          <label class="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" class="auth-cb accent-[var(--primary)]" value="usurper_autonomous" checked />
            <span class="inline-block w-2.5 h-2.5 rounded-sm" style="background: var(--chart-3)"></span>
            Autonomous / Usurper
          </label>
          <label class="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" class="auth-cb accent-[var(--primary)]" value="latin_imitative" checked />
            <span class="inline-block w-2.5 h-2.5 rounded-sm" style="background: var(--chart-4)"></span>
            Latin Imitative
          </label>
        </div>

        <!-- Metal & Status filters -->
        <div class="flex flex-wrap items-center gap-3">
          <label class="inline-flex items-center gap-1.5">
            <span class="text-[var(--muted-foreground)] font-medium">Metal:</span>
            <select id="metal-select" class="text-xs px-2 py-1 rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]">
              <option value="ALL">All Metals</option>
              <option value="AV">Gold (AV)</option>
              <option value="AR">Silver (AR)</option>
              <option value="AE">Copper / Bronze (AE)</option>
              <option value="EL">Electrum (EL)</option>
              <option value="BI">Billon (BI)</option>
            </select>
          </label>
          <label class="inline-flex items-center gap-1.5 cursor-pointer">
            <input id="dismissed-cb" type="checkbox" class="accent-[var(--primary)]" />
            Show dismissed legacy attributions
          </label>
        </div>
      </div>
    </section>

    <!-- Synchronized Timeline Card -->
    <section class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-3 sm:p-4 space-y-2">
      <!-- Live Scrubber Readout -->
      <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[var(--card-border)] text-xs">
        <div class="flex flex-wrap items-center gap-3">
          <span class="font-semibold text-[var(--foreground)]">Synchronized Active Count &amp; Mint Lifespans</span>
          <span id="scrubber-readout" class="font-mono text-[var(--muted-foreground)]">Hover timeline to inspect a year</span>
        </div>
        <div class="flex flex-wrap items-center gap-3 text-[var(--muted-foreground)]">
          <span class="inline-flex items-center gap-1"><span class="inline-block w-3 h-2.5 rounded-sm" style="background: var(--chart-1)"></span>Confirmed</span>
          <span class="inline-flex items-center gap-1"><span class="inline-block w-3 h-2.5 rounded-sm border border-[var(--warning)]" style="background: var(--chart-5)"></span>Emergency/Mobile</span>
          <span class="inline-flex items-center gap-1"><span class="inline-block w-3 h-2.5 rounded-sm border border-[var(--muted-foreground)] opacity-60"></span>Probable/Disputed</span>
        </div>
      </div>

      <!-- Scrollable SVG container for narrow viewports -->
      <div class="w-full overflow-x-auto relative" id="chart-scroll">
        <div id="timeline-svg-wrap" class="min-w-[820px]"></div>
      </div>
    </section>

    <!-- Selected Mint Detail Panel -->
    <section id="detail-panel" class="bg-[var(--card)] border border-[var(--border)] rounded-lg p-4">
      <div id="detail-content" class="text-xs text-[var(--muted-foreground)]">
        Click any mint row or operating bar above to inspect its ancient names, Nomisma URI, coordinates, canonical exergue mintmarks, and scholarly period citations.
      </div>
    </section>
  </div>

  <!-- Floating Tooltip -->
  <div id="tooltip" class="fixed z-50 pointer-events-none hidden max-w-xs bg-[var(--card)] border border-[var(--border)] rounded-md shadow-lg p-2.5 text-xs text-[var(--foreground)]"></div>

  <script>
    const DATA = __TIMELINE_DATA_JSON__;

    const STATE = {
      zoomStart: 498,
      zoomEnd: 1461,
      authorities: new Set(["imperial", "successor_state", "usurper_autonomous", "latin_imitative"]),
      metal: "ALL",
      showDismissed: false,
      search: "",
      selectedMintId: "constantinople",
      hoverYear: null,
    };

    const AUTH_COLOR = {
      imperial: "var(--chart-1)",
      successor_state: "var(--chart-2)",
      usurper_autonomous: "var(--chart-3)",
      latin_imitative: "var(--chart-4)",
    };

    const EVENT_COLOR = {
      monetary_reform: "var(--chart-2)",
      territorial_gain: "var(--success)",
      territorial_loss: "var(--error)",
      political_shock: "var(--warning)",
    };

    function escapeHtml(str) {
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function periodMatches(p) {
      if (!STATE.showDismissed && p.status === "dismissed") return false;
      if (!STATE.authorities.has(p.authority_group)) return false;
      if (STATE.metal !== "ALL" && !p.metals.includes(STATE.metal)) return false;
      if (p.end_year < STATE.zoomStart || p.start_year > STATE.zoomEnd) return false;
      return true;
    }

    function getFilteredMints() {
      const q = STATE.search.trim().toLowerCase();
      const out = [];
      for (const m of DATA.mints) {
        const matchedPeriods = m.periods.filter(periodMatches);
        if (matchedPeriods.length === 0) continue;
        if (q) {
          const hay = [
            m.name,
            m.mint_id,
            m.region,
            m.modern_country,
            ...(m.ancient_names || []),
            ...(m.mintmarks || []),
          ].join(" ").toLowerCase();
          if (!hay.includes(q)) continue;
        }
        out.push({ ...m, filteredPeriods: matchedPeriods });
      }
      return out;
    }

    function computeActiveSeries(mints) {
      const series = [];
      for (let y = STATE.zoomStart; y <= STATE.zoomEnd; y++) {
        let count = 0;
        for (const m of mints) {
          if (m.filteredPeriods.some((p) => p.status !== "dismissed" && p.start_year <= y && p.end_year >= y)) {
            count++;
          }
        }
        series.push({ year: y, count });
      }
      return series;
    }

    function emperorsInYear(year) {
      return DATA.emperors
        .filter((e) => e.reign_start <= year && e.reign_end >= year)
        .map((e) => e.name);
    }

    function renderKpis(mints, series) {
      const totalPeriods = mints.reduce((acc, m) => acc + m.filteredPeriods.length, 0);
      const peak = series.reduce((best, cur) => (cur.count > best.count ? cur : best), { year: STATE.zoomStart, count: 0 });
      const kpiHtml = [
        { label: "Mints shown", value: `${mints.length} / ${DATA.meta.mint_count}` },
        { label: "Active spans", value: `${totalPeriods}` },
        { label: "Peak simultaneous", value: `${peak.count} (${peak.year} CE)` },
      ].map((k) => `
        <div class="bg-[var(--card)] border border-[var(--border)] rounded px-2.5 py-1">
          <span class="text-[var(--muted-foreground)]">${k.label}:</span>
          <span class="font-semibold font-mono ml-1 text-[var(--foreground)]">${k.value}</span>
        </div>
      `).join("");
      document.getElementById("kpi-strip").innerHTML = kpiHtml;
    }

    function renderTimeline() {
      const mints = getFilteredMints();
      const series = computeActiveSeries(mints);
      renderKpis(mints, series);

      const container = document.getElementById("timeline-svg-wrap");
      const width = Math.max(container.clientWidth || 960, 860);
      const leftPad = 188;
      const rightPad = 24;
      const plotW = width - leftPad - rightPad;

      const areaTop = 26;
      const areaH = 92;
      const axisY = areaTop + areaH + 22;
      const ganttTop = axisY + 18;
      const rowH = 24;
      const groupHeaderH = 24;

      const xScale = (year) => {
        const clamped = Math.max(STATE.zoomStart, Math.min(STATE.zoomEnd, year));
        return leftPad + ((clamped - STATE.zoomStart) / Math.max(1, STATE.zoomEnd - STATE.zoomStart)) * plotW;
      };
      const invX = (px) => {
        const ratio = (px - leftPad) / plotW;
        return Math.round(STATE.zoomStart + ratio * (STATE.zoomEnd - STATE.zoomStart));
      };

      // Build grouped rows
      const rows = [];
      let yCursor = ganttTop;
      const byRegion = new Map();
      for (const r of DATA.meta.region_order) byRegion.set(r, []);
      for (const m of mints) {
        if (!byRegion.has(m.region)) byRegion.set(m.region, []);
        byRegion.get(m.region).push(m);
      }
      for (const [region, list] of byRegion.entries()) {
        if (list.length === 0) continue;
        rows.push({ type: "group", region, y: yCursor, count: list.length });
        yCursor += groupHeaderH;
        for (const m of list) {
          rows.push({ type: "mint", mint: m, y: yCursor });
          yCursor += rowH;
        }
        yCursor += 6;
      }

      const totalH = Math.max(yCursor + 20, axisY + 120);
      const maxCount = Math.max(4, ...series.map((d) => d.count));
      const yArea = (c) => areaTop + areaH - (c / maxCount) * (areaH - 8);

      // Year ticks
      const span = STATE.zoomEnd - STATE.zoomStart;
      const step = span <= 300 ? 25 : span <= 500 ? 50 : 100;
      const ticks = [];
      const firstTick = Math.ceil(STATE.zoomStart / step) * step;
      for (let t = firstTick; t <= STATE.zoomEnd; t += step) ticks.push(t);

      // Area path
      let areaPath = "";
      let linePath = "";
      if (series.length > 0) {
        const pts = series.map((d) => `${xScale(d.year).toFixed(1)},${yArea(d.count).toFixed(1)}`);
        linePath = "M" + pts.join(" L");
        areaPath = `M${xScale(series[0].year).toFixed(1)},${(areaTop + areaH).toFixed(1)} L` +
          pts.join(" L") +
          ` L${xScale(series[series.length - 1].year).toFixed(1)},${(areaTop + areaH).toFixed(1)} Z`;
      }

      // Build SVG
      const parts = [];
      parts.push(`<svg id="main-svg" width="${width}" height="${totalH}" viewBox="0 0 ${width} ${totalH}" class="block select-none">`);
      parts.push(`
        <defs>
          <pattern id="hatch-pattern" width="6" height="6" patternTransform="rotate(45 0 0)" patternUnits="userSpaceOnUse">
            <line x1="0" y1="0" x2="0" y2="6" stroke="var(--background)" stroke-width="2" stroke-opacity="0.55" />
          </pattern>
        </defs>
      `);

      // Vertical gridlines + tick labels
      for (const t of ticks) {
        const x = xScale(t);
        parts.push(`<line x1="${x}" y1="${areaTop}" x2="${x}" y2="${totalH - 12}" stroke="var(--border)" stroke-opacity="0.55" stroke-dasharray="2,3" />`);
        parts.push(`<text x="${x}" y="${axisY}" text-anchor="middle" fill="var(--muted-foreground)" font-size="12" class="font-mono">${t}</text>`);
      }

      // Active count Y-axis reference lines
      for (const frac of [0, 0.5, 1]) {
        const val = Math.round(maxCount * frac);
        const y = yArea(val);
        parts.push(`<line x1="${leftPad}" y1="${y}" x2="${width - rightPad}" y2="${y}" stroke="var(--border)" stroke-opacity="0.45" />`);
        parts.push(`<text x="${leftPad - 8}" y="${y + 4}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" class="font-mono">${val}</text>`);
      }
      parts.push(`<text x="${leftPad - 8}" y="${areaTop - 6}" text-anchor="end" fill="var(--muted-foreground)" font-size="12" font-weight="600">Active Mints</text>`);

      // Area + step curve
      if (areaPath) {
        parts.push(`<path d="${areaPath}" fill="var(--chart-1)" fill-opacity="0.18" />`);
        parts.push(`<path d="${linePath}" fill="none" stroke="var(--chart-1)" stroke-width="2" />`);
      }

      // Historical event markers
      const visibleEvents = DATA.events.filter((ev) => ev.year >= STATE.zoomStart && ev.year <= STATE.zoomEnd);
      for (const ev of visibleEvents) {
        const x = xScale(ev.year);
        const col = EVENT_COLOR[ev.category] || "var(--muted-foreground)";
        parts.push(`<line x1="${x}" y1="${areaTop}" x2="${x}" y2="${totalH - 12}" stroke="${col}" stroke-opacity="0.5" stroke-width="1.2" stroke-dasharray="4,3" />`);
        parts.push(`<circle cx="${x}" cy="${areaTop + 4}" r="4" fill="${col}" class="event-dot cursor-pointer" data-event-id="${ev.event_id}" />`);
      }

      // Swimlane rows
      for (const row of rows) {
        if (row.type === "group") {
          parts.push(`<rect x="0" y="${row.y}" width="${width}" height="${groupHeaderH - 2}" rx="3" fill="var(--secondary)" fill-opacity="0.35" />`);
          parts.push(`<text x="8" y="${row.y + 15}" fill="var(--foreground)" font-size="12" font-weight="600">${escapeHtml(row.region)} (${row.count})</text>`);
        } else {
          const m = row.mint;
          const isSelected = m.mint_id === STATE.selectedMintId;
          parts.push(`<g class="mint-row" data-mint-id="${m.mint_id}">`);
          parts.push(`<rect class="row-bg" x="0" y="${row.y}" width="${width}" height="${rowH}" fill="${isSelected ? "var(--primary)" : "transparent"}" opacity="${isSelected ? "0.10" : "0"}" />`);
          parts.push(`<line x1="${leftPad}" y1="${row.y + rowH}" x2="${width - rightPad}" y2="${row.y + rowH}" stroke="var(--card-border)" stroke-opacity="0.45" />`);

          const star = m.principal ? "★ " : "";
          const labelColor = isSelected ? "var(--primary)" : "var(--foreground)";
          parts.push(
            `<text x="${leftPad - 8}" y="${row.y + 16}" text-anchor="end" fill="${labelColor}" font-size="12" font-weight="${m.principal || isSelected ? "600" : "400"}" class="cursor-pointer mint-label" data-mint-id="${m.mint_id}">${escapeHtml(star + m.name)}</text>`
          );

          for (const p of m.filteredPeriods) {
            const x1 = xScale(p.start_year);
            const x2 = xScale(p.end_year);
            const barW = Math.max(5, x2 - x1);
            const barY = row.y + 5;
            const barH = rowH - 10;
            const baseCol = p.status === "mobile_emergency"
              ? "var(--chart-5)"
              : (AUTH_COLOR[p.authority_group] || "var(--chart-1)");
            const isUncertain = p.status === "probable" || p.status === "disputed" || p.status === "dismissed";
            const opacity = p.status === "dismissed" ? "0.38" : isUncertain ? "0.72" : "0.92";

            parts.push(
              `<rect class="gantt-bar" data-mint-id="${m.mint_id}" data-period-id="${p.period_id}" x="${x1.toFixed(1)}" y="${barY}" width="${barW.toFixed(1)}" height="${barH}" rx="3" fill="${baseCol}" fill-opacity="${opacity}" stroke="${isSelected ? "var(--foreground)" : baseCol}" stroke-width="${isSelected ? "1.2" : "0.75"}" />`
            );
            if (isUncertain) {
              parts.push(
                `<rect class="pointer-events-none" x="${x1.toFixed(1)}" y="${barY}" width="${barW.toFixed(1)}" height="${barH}" rx="3" fill="url(#hatch-pattern)" />`
              );
            }
          }
          parts.push(`</g>`);
        }
      }

      // Interactive hover crosshair line (updated dynamically)
      parts.push(`<line id="crosshair-line" x1="0" y1="${areaTop}" x2="0" y2="${totalH - 12}" stroke="var(--foreground)" stroke-opacity="0" stroke-width="1" class="pointer-events-none" />`);
      parts.push(`</svg>`);

      container.innerHTML = parts.join("");

      // Attach interactions
      const svg = document.getElementById("main-svg");
      const crosshair = document.getElementById("crosshair-line");
      const readout = document.getElementById("scrubber-readout");
      const tooltip = document.getElementById("tooltip");

      const mintMap = new Map(DATA.mints.map((m) => [m.mint_id, m]));
      const periodMap = new Map();
      for (const m of DATA.mints) {
        for (const p of m.periods) periodMap.set(p.period_id, { mint: m, period: p });
      }
      const eventMap = new Map(DATA.events.map((ev) => [ev.event_id, ev]));

      svg.addEventListener("mousemove", (e) => {
        const rect = svg.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        if (mx >= leftPad && mx <= width - rightPad) {
          const year = invX(mx);
          crosshair.setAttribute("x1", mx);
          crosshair.setAttribute("x2", mx);
          crosshair.setAttribute("stroke-opacity", "0.45");
          const activeCount = series[year - STATE.zoomStart]?.count ?? 0;
          const rulers = emperorsInYear(year).slice(0, 2).join(" / ") || "—";
          readout.textContent = `${year} CE · ${activeCount} active mint${activeCount === 1 ? "" : "s"} · Ruler: ${rulers}`;
        } else {
          crosshair.setAttribute("stroke-opacity", "0");
        }

        const target = e.target;
        if (target.classList.contains("gantt-bar")) {
          const entry = periodMap.get(target.dataset.periodId);
          if (entry) {
            const { mint, period } = entry;
            tooltip.innerHTML = `
              <div class="font-semibold text-[var(--foreground)]">${escapeHtml(mint.name)} (${period.start_year}–${period.end_year} CE)</div>
              <div class="text-[var(--muted-foreground)] mt-0.5">${escapeHtml(period.authority_label)} &middot; ${escapeHtml(period.status)}</div>
              <div class="mt-1 font-mono">Metals: ${escapeHtml(period.metals.join(", "))}${period.officina_count ? ` &middot; Officinae: ${period.officina_count}` : ""}</div>
              <div class="mt-1 text-[var(--muted-foreground)]">${escapeHtml(period.notes)}</div>
            `;
            positionTooltip(e);
            return;
          }
        }
        if (target.classList.contains("event-dot")) {
          const ev = eventMap.get(target.dataset.eventId);
          if (ev) {
            tooltip.innerHTML = `
              <div class="font-semibold text-[var(--foreground)]">${ev.year}${ev.end_year ? "–" + ev.end_year : ""} CE: ${escapeHtml(ev.label)}</div>
              <div class="mt-1 text-[var(--muted-foreground)]">${escapeHtml(ev.description)}</div>
            `;
            positionTooltip(e);
            return;
          }
        }
        tooltip.classList.add("hidden");
      });

      svg.addEventListener("mouseleave", () => {
        crosshair.setAttribute("stroke-opacity", "0");
        tooltip.classList.add("hidden");
      });

      svg.addEventListener("click", (e) => {
        const el = e.target.closest("[data-mint-id]");
        if (!el) return;
        STATE.selectedMintId = el.dataset.mintId;
        renderDetail(mintMap.get(STATE.selectedMintId));
        renderTimeline();
      });

      renderDetail(mintMap.get(STATE.selectedMintId) || mints[0]);
    }

    function positionTooltip(e) {
      const tooltip = document.getElementById("tooltip");
      tooltip.classList.remove("hidden");
      const pad = 14;
      const tw = tooltip.offsetWidth || 260;
      const th = tooltip.offsetHeight || 100;
      let left = e.clientX + pad;
      let top = e.clientY + pad;
      if (left + tw > window.innerWidth - 10) left = e.clientX - tw - pad;
      if (top + th > window.innerHeight - 10) top = e.clientY - th - pad;
      tooltip.style.left = `${Math.max(8, left)}px`;
      tooltip.style.top = `${Math.max(8, top)}px`;
    }

    function renderDetail(mint) {
      const el = document.getElementById("detail-content");
      if (!mint) {
        el.innerHTML = `<div class="text-xs text-[var(--muted-foreground)]">No mints match the current filters.</div>`;
        return;
      }
      const marks = (mint.mintmarks || []).length
        ? mint.mintmarks.map((mk) => `<span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--border)] font-mono">${escapeHtml(mk)}</span>`).join(" ")
        : `<span class="text-[var(--muted-foreground)]">Unmarked / stylistic attribution</span>`;

      const links = [
        mint.nomisma_uri ? `<a href="${escapeHtml(mint.nomisma_uri)}" target="_blank" rel="noopener" class="text-[var(--link)] hover:underline">Nomisma.org</a>` : null,
        mint.pleiades_uri ? `<a href="${escapeHtml(mint.pleiades_uri)}" target="_blank" rel="noopener" class="text-[var(--link)] hover:underline">Pleiades</a>` : null,
        mint.wikidata_qid ? `<a href="https://www.wikidata.org/wiki/${escapeHtml(mint.wikidata_qid)}" target="_blank" rel="noopener" class="text-[var(--link)] hover:underline">Wikidata (${escapeHtml(mint.wikidata_qid)})</a>` : null,
      ].filter(Boolean).join(" &middot; ");

      const rowsHtml = mint.periods.map((p) => `
        <tr class="border-t border-[var(--card-border)]">
          <td class="py-1.5 pr-3 font-mono whitespace-nowrap">${p.start_year}–${p.end_year} CE</td>
          <td class="py-1.5 pr-3">${escapeHtml(p.authority_label)}</td>
          <td class="py-1.5 pr-3 font-mono">${escapeHtml(p.metals.join(", "))}</td>
          <td class="py-1.5 pr-3 font-mono">${p.officina_count ?? "—"}</td>
          <td class="py-1.5 pr-3">${escapeHtml(p.status)}</td>
          <td class="py-1.5 pr-3 text-[var(--muted-foreground)]">${escapeHtml(p.citations.join(", "))}</td>
          <td class="py-1.5 text-[var(--muted-foreground)]">${escapeHtml(p.notes)}</td>
        </tr>
      `).join("");

      el.innerHTML = `
        <div class="space-y-3">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 class="text-base font-semibold text-[var(--foreground)]">
                ${mint.principal ? "★ " : ""}${escapeHtml(mint.name)}
                <span class="text-xs font-normal text-[var(--muted-foreground)] ml-1">(${escapeHtml(mint.region)} &middot; ${escapeHtml(mint.modern_country)})</span>
              </h2>
              <p class="text-xs text-[var(--muted-foreground)] mt-0.5">
                Ancient names: <span class="text-[var(--foreground)]">${escapeHtml((mint.ancient_names || []).join(", ") || "—")}</span>
                ${mint.latitude != null ? ` &middot; Coords: <span class="font-mono">${mint.latitude.toFixed(2)}°N, ${mint.longitude.toFixed(2)}°E</span>` : ""}
              </p>
            </div>
            <div class="text-xs">${links}</div>
          </div>

          <p class="text-xs text-[var(--foreground)]">${escapeHtml(mint.notes)}</p>

          <div class="flex flex-wrap items-center gap-1.5 text-xs">
            <span class="text-[var(--muted-foreground)] mr-1">Exergue mintmarks:</span>
            ${marks}
          </div>

          <div class="overflow-x-auto">
            <table class="w-full text-left text-xs border-collapse">
              <thead>
                <tr class="text-[var(--muted-foreground)] border-b border-[var(--border)]">
                  <th class="py-1.5 pr-3 font-medium">Operating Span</th>
                  <th class="py-1.5 pr-3 font-medium">Authority</th>
                  <th class="py-1.5 pr-3 font-medium">Metals</th>
                  <th class="py-1.5 pr-3 font-medium">Officinae</th>
                  <th class="py-1.5 pr-3 font-medium">Status</th>
                  <th class="py-1.5 pr-3 font-medium">Citations</th>
                  <th class="py-1.5 font-medium">Notes</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </div>
      `;
    }

    function updateZoomButtons() {
      document.querySelectorAll(".zoom-btn").forEach((btn) => {
        const [s, e] = btn.dataset.zoom.split(",").map(Number);
        const active = s === STATE.zoomStart && e === STATE.zoomEnd;
        btn.classList.toggle("bg-[var(--primary)]", active);
        btn.classList.toggle("text-[var(--primary-foreground)]", active);
        btn.classList.toggle("bg-[var(--background)]", !active);
        btn.classList.toggle("text-[var(--foreground)]", !active);
      });
    }

    // Wire UI controls
    document.querySelectorAll(".zoom-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [s, e] = btn.dataset.zoom.split(",").map(Number);
        STATE.zoomStart = s;
        STATE.zoomEnd = e;
        updateZoomButtons();
        renderTimeline();
      });
    });

    document.querySelectorAll(".auth-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        if (cb.checked) STATE.authorities.add(cb.value);
        else STATE.authorities.delete(cb.value);
        renderTimeline();
      });
    });

    document.getElementById("metal-select").addEventListener("change", (e) => {
      STATE.metal = e.target.value;
      renderTimeline();
    });

    document.getElementById("dismissed-cb").addEventListener("change", (e) => {
      STATE.showDismissed = e.target.checked;
      renderTimeline();
    });

    document.getElementById("search-input").addEventListener("input", (e) => {
      STATE.search = e.target.value;
      renderTimeline();
    });

    window.addEventListener("resize", renderTimeline);
    window.addEventListener("themechange", renderTimeline);

    updateZoomButtons();
    renderTimeline();
  </script>
</body>
</html>
"""
