import {readFileSync, writeFileSync} from 'node:fs'
import {pathToFileURL} from 'node:url'

const MEMORY_FIELDS = new Set(['vram_mib', 'peak_rss_mib'])

function isFiniteNonNeg(v) {
  return typeof v === 'number' && Number.isFinite(v) && v >= 0
}

function isSafeNonNegInt(v) {
  return typeof v === 'number' && Number.isSafeInteger(v) && v >= 0
}

function escapeHtml(value) {
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}

function safeJsonForScript(value) {
  return JSON.stringify(value)
    .replaceAll('&', '\\u0026')
    .replaceAll('<', '\\u003c')
    .replaceAll('>', '\\u003e')
    .replaceAll('\u2028', '\\u2028')
    .replaceAll('\u2029', '\\u2029')
}

export function parseResults(text) {
  const trimmed = text.trim()
  if (!trimmed) throw Error('No results')
  let rawRows
  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed)
      rawRows = Array.isArray(parsed?.results) ? parsed.results : [parsed]
    } catch {
      rawRows = text.split(/\r?\n/).filter(s => s.trim()).map(line => JSON.parse(line))
    }
  } else {
    rawRows = text.split(/\r?\n/).filter(s => s.trim()).map(line => JSON.parse(line))
  }
  const seen = new Set()
  const rows = []
  for (const r of rawRows) {
    if (
      typeof r?.model !== 'string' ||
      !r.model.trim() ||
      seen.has(r.model) ||
      !Number.isSafeInteger(r.total) ||
      r.total < 1 ||
      !Number.isSafeInteger(r.passed) ||
      r.passed < 0 ||
      r.passed > r.total ||
      !isFiniteNonNeg(r.median_s) ||
      !(r.vram_mib == null || isSafeNonNegInt(r.vram_mib)) ||
      !(r.non_vram_mib == null || isSafeNonNegInt(r.non_vram_mib)) ||
      !(r.peak_rss_mib == null || isSafeNonNegInt(r.peak_rss_mib)) ||
      !(r.tokens_per_s == null || isFiniteNonNeg(r.tokens_per_s)) ||
      !(r.p50_s == null || isFiniteNonNeg(r.p50_s)) ||
      !(r.p95_s == null || isFiniteNonNeg(r.p95_s)) ||
      !(r.p99_s == null || isFiniteNonNeg(r.p99_s)) ||
      !(r.ttft_s == null || isFiniteNonNeg(r.ttft_s))
    ) {
      throw Error('Invalid or duplicate result')
    }
    seen.add(r.model)
    rows.push(r)
  }
  if (!rows.length) throw Error('No results')
  return rows
}

// Require a strict improvement on at least one axis to keep ties.
export function frontier(text, budget, options = {}) {
  if (!Number.isSafeInteger(budget) || budget < 0) throw Error('Use a MiB budget')
  const memoryField = options?.memoryField ?? 'vram_mib'
  if (!MEMORY_FIELDS.has(memoryField)) throw Error('Unsupported memory metric')
  const rows = parseResults(text)
  const excluded = []
  const candidates = []
  for (const r of rows) {
    const mem = r[memoryField]
    if (mem == null || mem > budget) {
      excluded.push({model: r.model, reason: mem == null ? 'unknown' : 'over budget'})
    } else {
      const candidate = {
        model: r.model,
        accuracy: r.passed / r.total,
        seconds: r.median_s,
        mib: mem,
      }
      if (r.tokens_per_s != null) candidate.tokens_per_s = r.tokens_per_s
      if (r.p95_s != null) candidate.p95_s = r.p95_s
      if (r.ttft_s != null) candidate.ttft_s = r.ttft_s
      candidates.push(candidate)
    }
  }
  const dominates = (a, b) =>
    a.accuracy >= b.accuracy &&
    a.seconds <= b.seconds &&
    a.mib <= b.mib &&
    (a.accuracy > b.accuracy || a.seconds < b.seconds || a.mib < b.mib)
  const choices = []
  const dominated = []
  for (const row of candidates) {
    const by = candidates.filter(c => dominates(c, row)).map(c => c.model)
    if (by.length) dominated.push({model: row.model, by})
    else choices.push(row)
  }
  return {budget, choices, dominated, excluded}
}

export function pareto2d(rows, xKey) {
  const pts = rows
    .filter(r => r[xKey] != null && isFiniteNonNeg(Number(r[xKey])))
    .map(r => ({model: r.model, accuracy: r.passed / r.total, x: Number(r[xKey])}))
    .sort((a, b) => a.x - b.x || b.accuracy - a.accuracy || a.model.localeCompare(b.model))
  const out = []
  let bestAcc = -1
  for (const p of pts) {
    if (p.accuracy > bestAcc + 1e-12) {
      out.push(p)
      bestAcc = p.accuracy
    } else if (out.length && Math.abs(p.accuracy - bestAcc) <= 1e-12 && Math.abs(p.x - out[out.length - 1].x) <= 1e-9) {
      out.push(p)
    }
  }
  return out
}

function renderSvgChart(rows, xKey, xLabel, frontierSet, budget) {
  const width = 560
  const height = 320
  const padL = 58
  const padR = 28
  const padT = 26
  const padB = 48
  const plotW = width - padL - padR
  const plotH = height - padT - padB

  const points = rows
    .filter(r => r[xKey] != null && isFiniteNonNeg(Number(r[xKey])))
    .map(r => ({x: Number(r[xKey]), accPct: (r.passed / r.total) * 100, row: r}))

  if (!points.length) {
    return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(xLabel)}"><rect x="0" y="0" width="${width}" height="${height}" rx="12" class="chart-bg"/><text x="${width / 2}" y="${height / 2}" text-anchor="middle" class="axis-label">No data for ${escapeHtml(xLabel)}</text></svg>`
  }

  const isMem = MEMORY_FIELDS.has(xKey)
  const xs = points.map(p => p.x)
  if (isMem && budget != null) xs.push(budget)
  let minX = Math.min(...xs)
  let maxX = Math.max(...xs)
  if (maxX <= minX) {
    const span = Math.max(1, Math.abs(minX) * 0.2)
    minX = Math.max(0, minX - span * 0.5)
    maxX = minX + span
  } else {
    const pad = (maxX - minX) * 0.08
    minX = Math.max(0, minX - pad)
    maxX += pad
  }

  const sx = v => padL + ((v - minX) / (maxX - minX)) * plotW
  const sy = acc => padT + plotH - (acc / 100) * plotH
  const parts = [
    `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Accuracy vs ${escapeHtml(xLabel)}">`,
    `<rect x="0" y="0" width="${width}" height="${height}" rx="12" class="chart-bg"/>`,
  ]
  for (const tick of [0, 25, 50, 75, 100]) {
    const y = sy(tick)
    parts.push(`<line x1="${padL}" y1="${y.toFixed(1)}" x2="${width - padR}" y2="${y.toFixed(1)}" class="grid"/>`)
    parts.push(`<text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" class="tick">${tick}%</text>`)
  }
  for (let i = 0; i < 5; i++) {
    const val = minX + (maxX - minX) * (i / 4)
    const x = sx(val)
    const label = isMem ? val.toFixed(0) : val.toFixed(2)
    parts.push(`<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${padT + plotH}" class="grid"/>`)
    parts.push(`<text x="${x.toFixed(1)}" y="${padT + plotH + 18}" text-anchor="middle" class="tick">${label}</text>`)
  }
  parts.push(`<text x="${(padL + plotW / 2).toFixed(1)}" y="${height - 10}" text-anchor="middle" class="axis-label">${escapeHtml(xLabel)} (lower is better)</text>`)
  parts.push(`<text x="16" y="${(padT + plotH / 2).toFixed(1)}" text-anchor="middle" transform="rotate(-90 16 ${(padT + plotH / 2).toFixed(1)})" class="axis-label">Accuracy (%)</text>`)
  parts.push(`<text x="${padL + 6}" y="${padT + 14}" class="hint">↖ Ideal</text>`)

  if (isMem && budget != null) {
    const bx = sx(budget)
    parts.push(`<line x1="${bx.toFixed(1)}" y1="${padT}" x2="${bx.toFixed(1)}" y2="${padT + plotH}" class="budget-line"/>`)
    parts.push(`<text x="${(bx - 4).toFixed(1)}" y="${padT + 14}" text-anchor="end" class="budget-label">Budget ${escapeHtml(budget)} MiB</text>`)
  }

  const front = pareto2d(rows, xKey)
  if (front.length >= 2) {
    const step = []
    for (let i = 0; i < front.length; i++) {
      const px = sx(front[i].x)
      const py = sy(front[i].accuracy * 100)
      if (i > 0) step.push(`${px.toFixed(1)},${sy(front[i - 1].accuracy * 100).toFixed(1)}`)
      step.push(`${px.toFixed(1)},${py.toFixed(1)}`)
    }
    parts.push(`<polyline points="${step.join(' ')}" fill="none" class="frontier-line"/>`)
  }

  const front2dNames = new Set(front.map(p => p.model))
  for (const p of points) {
    const cx = sx(p.x)
    const cy = sy(p.accPct)
    const isFront = frontierSet.has(p.row.model) || front2dNames.has(p.row.model)
    const over = isMem && budget != null && p.x > budget
    const cls = over ? 'pt-excluded' : isFront ? 'pt-frontier' : 'pt-other'
    const tip = `${p.row.model}: ${p.accPct.toFixed(1)}% (${p.row.passed}/${p.row.total}), ${xKey}=${p.x}`
    parts.push(`<g class="point" data-model="${escapeHtml(p.row.model)}"><circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${isFront ? 7 : 5}" class="${cls}"/><text x="${(cx + 9).toFixed(1)}" y="${(cy + 4).toFixed(1)}" class="pt-label">${escapeHtml(p.row.model)}</text><title>${escapeHtml(tip)}</title></g>`)
  }
  parts.push('</svg>')
  return parts.join('')
}

export function renderHtmlReport(result, rows, options = {}) {
  const memoryField = options?.memoryField ?? 'vram_mib'
  const title = options?.title ?? 'Local AI Benchmark — Pareto Frontier'
  const frontierSet = new Set(result.choices.map(c => c.model))
  const domMap = new Map(result.dominated.map(d => [d.model, d.by]))
  const excMap = new Map(result.excluded.map(e => [e.model, e.reason]))
  const memLabel = memoryField === 'peak_rss_mib' ? 'Peak RSS (MiB)' : 'VRAM (MiB)'

  const svgLat = renderSvgChart(rows, 'median_s', 'Median Latency (s)', frontierSet, null)
  const svgMem = renderSvgChart(rows, memoryField, memLabel, frontierSet, result.budget)
  const sorted = [...rows].sort((a, b) => (b.passed / b.total) - (a.passed / a.total) || a.median_s - b.median_s || a.model.localeCompare(b.model))
  const trs = sorted.map(r => {
    const acc = ((r.passed / r.total) * 100).toFixed(1)
    let cls = 'badge-exc', label = 'Excluded', note = excMap.get(r.model) ?? 'unknown'
    if (frontierSet.has(r.model)) { cls = 'badge-front'; label = 'Pareto'; note = 'Optimal' }
    else if (domMap.has(r.model)) { cls = 'badge-dom'; label = 'Dominated'; note = 'by ' + domMap.get(r.model).join(', ') }
    const fmtF = (v, d) => (v == null ? '-' : Number(v).toFixed(d))
    return `<tr><td><strong>${escapeHtml(r.model)}</strong></td><td><span class="badge ${cls}" title="${escapeHtml(note)}">${label}</span></td><td class="num">${acc}%</td><td class="num">${r.passed}/${r.total}</td><td class="num">${fmtF(r.median_s, 4)}</td><td class="num">${fmtF(r.p95_s, 4)}</td><td class="num">${fmtF(r.ttft_s, 4)}</td><td class="num">${fmtF(r.tokens_per_s, 2)}</td><td class="num">${r.vram_mib ?? '-'}</td><td class="num">${r.peak_rss_mib ?? '-'}</td></tr>`
  }).join('')
  const jsonPayload = safeJsonForScript({rows: sorted, result, memoryField})

  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;">
<title>${escapeHtml(title)}</title>
<style>
  :root { --bg:#0f172a; --panel:#1e293b; --panel-alt:#162033; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --front:#22d3ee; --ok:#34d399; --warn:#fbbf24; --bad:#f87171; }
  @media (prefers-color-scheme: light) { :root { --bg:#f8fafc; --panel:#fff; --panel-alt:#f1f5f9; --border:#cbd5e1; --text:#0f172a; --muted:#475569; --front:#0891b2; --ok:#059669; --warn:#d97706; --bad:#dc2626; } }
  *{box-sizing:border-box} body{margin:0;padding:24px;font-family:ui-sans-serif,system-ui,sans-serif;background:var(--bg);color:var(--text)}
  .wrap{max-width:1180px;margin:0 auto} h1{margin:0 0 4px;font-size:1.5rem} .sub{color:var(--muted);margin-bottom:18px;font-size:.9rem}
  .charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px;margin-bottom:20px}
  .card{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:12px} .card svg{width:100%;height:auto;display:block}
  .chart-bg{fill:var(--panel-alt)} .grid{stroke:var(--border);stroke-dasharray:2 3;opacity:.7} .tick{fill:var(--muted);font-size:11px}
  .axis-label{fill:var(--text);font-size:12px;font-weight:600} .hint{fill:var(--ok);font-size:11px;font-weight:600}
  .budget-line{stroke:var(--warn);stroke-width:2;stroke-dasharray:5 4} .budget-label{fill:var(--warn);font-size:11px;font-weight:600}
  .frontier-line{stroke:var(--front);stroke-width:2.2} .pt-frontier{fill:var(--front);stroke:var(--panel);stroke-width:2}
  .pt-other{fill:var(--muted);stroke:var(--panel);stroke-width:1.5} .pt-excluded{fill:var(--bad);stroke:var(--panel);stroke-width:1.5}
  .pt-label{fill:var(--text);font-size:11px;pointer-events:none}
  .table-wrap{overflow-x:auto;background:var(--panel);border:1px solid var(--border);border-radius:12px}
  table{width:100%;border-collapse:collapse;font-size:.88rem} th,td{padding:9px 12px;border-bottom:1px solid var(--border);text-align:left;white-space:nowrap}
  th{color:var(--muted);font-size:.78rem;text-transform:uppercase} .num{text-align:right;font-variant-numeric:tabular-nums}
  .badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:.75rem;font-weight:700}
  .badge-front{background:rgba(34,211,238,.16);color:var(--front);border:1px solid var(--front)}
  .badge-dom{background:rgba(148,163,184,.16);color:var(--muted);border:1px solid var(--border)}
  .badge-exc{background:rgba(251,191,36,.16);color:var(--warn);border:1px solid var(--warn)}
  .tooltip{position:fixed;pointer-events:none;background:var(--panel);border:1px solid var(--front);border-radius:8px;padding:8px 10px;font-size:.8rem;display:none}
</style>
</head>
<body>
<div class="wrap">
  <h1>${escapeHtml(title)}</h1>
  <div class="sub">Budget: ${escapeHtml(result.budget)} MiB (${escapeHtml(memLabel)}) · ${result.choices.length} Pareto optimal · ${rows.length} total</div>
  <div class="charts">
    <div class="card">${svgLat}</div>
    <div class="card">${svgMem}</div>
  </div>
  <div class="table-wrap"><table><thead><tr><th>Model</th><th>Status</th><th class="num">Accuracy</th><th class="num">Score</th><th class="num">Median (s)</th><th class="num">p95 (s)</th><th class="num">TTFT (s)</th><th class="num">Tokens/s</th><th class="num">VRAM (MiB)</th><th class="num">Peak RSS (MiB)</th></tr></thead><tbody>${trs}</tbody></table></div>
</div>
<div id="tip" class="tooltip"></div>
<script type="application/json" id="frontier-data">${jsonPayload}</script>
<script>
(() => {
  const payload = JSON.parse(document.getElementById('frontier-data').textContent || '{}');
  const map = new Map((payload.rows || []).map(r => [r.model, r]));
  const tip = document.getElementById('tip');
  document.querySelectorAll('.point').forEach(el => {
    el.addEventListener('mouseenter', ev => {
      const r = map.get(el.getAttribute('data-model'));
      if (!r) return;
      tip.textContent = r.model + ' — ' + ((r.passed / r.total) * 100).toFixed(1) + '% | ' + Number(r.median_s).toFixed(4) + 's | VRAM ' + (r.vram_mib ?? '-') + ' MiB | RSS ' + (r.peak_rss_mib ?? '-') + ' MiB';
      tip.style.display = 'block';
      tip.style.left = Math.min(window.innerWidth - 320, ev.clientX + 12) + 'px';
      tip.style.top = Math.min(window.innerHeight - 60, ev.clientY + 12) + 'px';
    });
    el.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  });
})();
</script>
</body>
</html>
`
}

function parseCliArgs(argv) {
  if (argv.length < 2) throw Error('Usage: node frontier.mjs <results.jsonl> <budget-mib> [--html out.html] [--metric vram|rss]')
  const file = argv[0]
  const budget = Number(argv[1])
  let htmlOut = null
  let memoryField = 'vram_mib'
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === '--html') {
      if (!argv[i + 1]) throw Error('Missing path for --html')
      htmlOut = argv[++i]
    } else if (argv[i] === '--metric') {
      const m = argv[++i]
      if (m === 'vram' || m === 'vram_mib') memoryField = 'vram_mib'
      else if (m === 'rss' || m === 'peak_rss_mib') memoryField = 'peak_rss_mib'
      else throw Error('Use --metric vram or --metric rss')
    } else {
      throw Error(`Unknown flag: ${argv[i]}`)
    }
  }
  return {file, budget, htmlOut, memoryField}
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const args = parseCliArgs(process.argv.slice(2))
    const text = readFileSync(args.file, 'utf8')
    const result = frontier(text, args.budget, {memoryField: args.memoryField})
    if (args.htmlOut) {
      const rows = parseResults(text)
      writeFileSync(args.htmlOut, renderHtmlReport(result, rows, {memoryField: args.memoryField}), 'utf8')
    }
    console.log(JSON.stringify(result, null, 2))
  } catch (e) {
    console.error(e.message)
    process.exitCode = 1
  }
}
