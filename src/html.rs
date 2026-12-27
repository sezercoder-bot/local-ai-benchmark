//! Standalone, XSS-safe HTML/SVG Pareto-frontier report generator.
use crate::{MemoryAxis, ParetoSummary, Run};
use serde_json::{json, Value};

pub(crate) fn escape_html(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for ch in input.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#39;"),
            _ => out.push(ch),
        }
    }
    out
}

fn safe_json_for_script(value: &Value) -> String {
    serde_json::to_string(value)
        .unwrap_or_else(|_| "{}".into())
        .replace('&', "\\u0026")
        .replace('<', "\\u003c")
        .replace('>', "\\u003e")
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029")
}

fn pareto_2d(points: &[(f64, f64, &str)]) -> Vec<(f64, f64, String)> {
    let mut sorted: Vec<(f64, f64, &str)> = points.to_vec();
    sorted.sort_by(|a, b| {
        a.0.total_cmp(&b.0)
            .then(b.1.total_cmp(&a.1))
            .then(a.2.cmp(b.2))
    });
    let mut out: Vec<(f64, f64, String)> = Vec::new();
    let mut best_acc = -1.0_f64;
    for (x, acc, model) in sorted {
        if acc > best_acc + 1e-12 {
            out.push((x, acc, model.to_string()));
            best_acc = acc;
        } else if let Some(last) = out.last() {
            if (acc - best_acc).abs() <= 1e-12 && (x - last.0).abs() <= 1e-9 {
                out.push((x, acc, model.to_string()));
            }
        }
    }
    out
}

fn render_svg(
    rows: &[Run],
    x_label: &str,
    is_memory: bool,
    budget: Option<u64>,
    frontier: &[String],
    x_fn: impl Fn(&Run) -> Option<f64>,
) -> String {
    let (width, height) = (560.0_f64, 320.0_f64);
    let (pad_l, pad_r, pad_t, pad_b) = (58.0_f64, 28.0_f64, 26.0_f64, 48.0_f64);
    let plot_w = width - pad_l - pad_r;
    let plot_h = height - pad_t - pad_b;

    let points: Vec<(f64, f64, &Run)> = rows
        .iter()
        .filter_map(|r| x_fn(r).map(|x| (x, (r.passed as f64 / r.total as f64) * 100.0, r)))
        .collect();

    if points.is_empty() {
        return format!(
            r#"<svg viewBox="0 0 {width} {height}" role="img" aria-label="{lbl}"><rect x="0" y="0" width="{width}" height="{height}" rx="12" class="chart-bg"/><text x="{cx}" y="{cy}" text-anchor="middle" class="axis-label">No data for {lbl}</text></svg>"#,
            lbl = escape_html(x_label),
            cx = width / 2.0,
            cy = height / 2.0,
        );
    }

    let mut min_x = points.iter().map(|p| p.0).fold(f64::INFINITY, f64::min);
    let mut max_x = points.iter().map(|p| p.0).fold(f64::NEG_INFINITY, f64::max);
    if is_memory {
        if let Some(cap) = budget {
            min_x = min_x.min(cap as f64);
            max_x = max_x.max(cap as f64);
        }
    }
    if max_x <= min_x {
        let span = (min_x.abs() * 0.2).max(1.0);
        min_x = (min_x - span * 0.5).max(0.0);
        max_x = min_x + span;
    } else {
        let pad = (max_x - min_x) * 0.08;
        min_x = (min_x - pad).max(0.0);
        max_x += pad;
    }

    let sx = |v: f64| pad_l + ((v - min_x) / (max_x - min_x)) * plot_w;
    let sy = |acc: f64| pad_t + plot_h - (acc / 100.0) * plot_h;

    let mut out = format!(
        r#"<svg viewBox="0 0 {width} {height}" role="img" aria-label="Accuracy vs {lbl}"><rect x="0" y="0" width="{width}" height="{height}" rx="12" class="chart-bg"/>"#,
        lbl = escape_html(x_label)
    );

    for tick in [0, 25, 50, 75, 100] {
        let y = sy(tick as f64);
        out.push_str(&format!(
            r#"<line x1="{pad_l}" y1="{y:.1}" x2="{x2}" y2="{y:.1}" class="grid"/><text x="{tx}" y="{ty:.1}" text-anchor="end" class="tick">{tick}%</text>"#,
            x2 = width - pad_r,
            tx = pad_l - 8.0,
            ty = y + 4.0,
        ));
    }
    for i in 0..5 {
        let val = min_x + (max_x - min_x) * (i as f64 / 4.0);
        let x = sx(val);
        let label = if is_memory {
            format!("{val:.0}")
        } else {
            format!("{val:.2}")
        };
        out.push_str(&format!(
            r#"<line x1="{x:.1}" y1="{pad_t}" x2="{x:.1}" y2="{y2}" class="grid"/><text x="{x:.1}" y="{ty}" text-anchor="middle" class="tick">{label}</text>"#,
            y2 = pad_t + plot_h,
            ty = pad_t + plot_h + 18.0,
        ));
    }
    out.push_str(&format!(
        r#"<text x="{cx:.1}" y="{cy}" text-anchor="middle" class="axis-label">{lbl} (lower is better)</text><text x="16" y="{ay:.1}" text-anchor="middle" transform="rotate(-90 16 {ay:.1})" class="axis-label">Accuracy (%)</text><text x="{hx}" y="{hy}" class="hint">↖ Ideal</text>"#,
        cx = pad_l + plot_w / 2.0,
        cy = height - 10.0,
        lbl = escape_html(x_label),
        ay = pad_t + plot_h / 2.0,
        hx = pad_l + 6.0,
        hy = pad_t + 14.0,
    ));

    if is_memory {
        if let Some(cap) = budget {
            let bx = sx(cap as f64);
            out.push_str(&format!(
                r#"<line x1="{bx:.1}" y1="{pad_t}" x2="{bx:.1}" y2="{y2}" class="budget-line"/><text x="{tx:.1}" y="{ty}" text-anchor="end" class="budget-label">Budget {cap} MiB</text>"#,
                y2 = pad_t + plot_h,
                tx = bx - 4.0,
                ty = pad_t + 14.0,
            ));
        }
    }

    let raw_pts: Vec<(f64, f64, &str)> = points
        .iter()
        .map(|(x, acc, r)| (*x, *acc, r.model.as_str()))
        .collect();
    let front2d = pareto_2d(&raw_pts);
    if front2d.len() >= 2 {
        let mut step = Vec::new();
        for (i, (x, acc, _)) in front2d.iter().enumerate() {
            let px = sx(*x);
            let py = sy(*acc);
            if i > 0 {
                let prev_y = sy(front2d[i - 1].1);
                step.push(format!("{px:.1},{prev_y:.1}"));
            }
            step.push(format!("{px:.1},{py:.1}"));
        }
        out.push_str(&format!(
            r#"<polyline points="{}" fill="none" class="frontier-line"/>"#,
            step.join(" ")
        ));
    }

    for (x, acc, row) in points {
        let cx = sx(x);
        let cy = sy(acc);
        let on_front = frontier.iter().any(|m| m == &row.model)
            || front2d.iter().any(|(_, _, m)| m == &row.model);
        let over = is_memory && budget.is_some_and(|cap| x > cap as f64);
        let cls = if over {
            "pt-excluded"
        } else if on_front {
            "pt-frontier"
        } else {
            "pt-other"
        };
        let r_px = if on_front { 7 } else { 5 };
        let title = format!(
            "{}: {:.1}% ({}/{}), {}={}",
            row.model, acc, row.passed, row.total, x_label, x
        );
        out.push_str(&format!(
            r#"<g class="point" data-model="{model}"><circle cx="{cx:.1}" cy="{cy:.1}" r="{r_px}" class="{cls}"/><text x="{tx:.1}" y="{ty:.1}" class="pt-label">{model}</text><title>{title}</title></g>"#,
            model = escape_html(&row.model),
            tx = cx + 9.0,
            ty = cy + 4.0,
            title = escape_html(&title),
        ));
    }
    out.push_str("</svg>");
    out
}

pub(crate) fn render_report(
    rows: &[Run],
    pareto: &ParetoSummary,
    memory_axis: MemoryAxis,
    budget: Option<u64>,
) -> String {
    let mem_label = match memory_axis {
        MemoryAxis::Vram => "VRAM (MiB)",
        MemoryAxis::Rss => "Peak RSS (MiB)",
    };
    let svg_lat = render_svg(
        rows,
        "Median Latency (s)",
        false,
        None,
        &pareto.choices,
        |r| Some(r.latency),
    );
    let svg_mem = render_svg(rows, mem_label, true, budget, &pareto.choices, |r| {
        match memory_axis {
            MemoryAxis::Vram => r.vram.map(|v| v as f64),
            MemoryAxis::Rss => r.peak_rss_mib.map(|v| v as f64),
        }
    });

    let mut tbody = String::new();
    for r in rows {
        let acc = (r.passed as f64 / r.total as f64) * 100.0;
        let (cls, label, note) = if pareto.choices.iter().any(|m| m == &r.model) {
            ("badge-front", "Pareto", "Optimal".to_string())
        } else if let Some((_, by)) = pareto.dominated.iter().find(|(m, _)| m == &r.model) {
            ("badge-dom", "Dominated", format!("by {}", by.join(", ")))
        } else {
            let reason = pareto
                .excluded
                .iter()
                .find(|(m, _)| m == &r.model)
                .map(|(_, why)| why.as_str())
                .unwrap_or("unknown");
            ("badge-exc", "Excluded", reason.to_string())
        };
        let fmt_opt_f = |v: Option<f64>, d: usize| match v {
            Some(n) => format!("{n:.d$}"),
            None => "-".to_string(),
        };
        let fmt_opt_u = |v: Option<u64>| match v {
            Some(n) => n.to_string(),
            None => "-".to_string(),
        };
        tbody.push_str(&format!(
            r#"<tr><td><strong>{model}</strong></td><td><span class="badge {cls}" title="{note}">{label}</span></td><td class="num">{acc:.1}%</td><td class="num">{passed}/{total}</td><td class="num">{med:.4}</td><td class="num">{p95}</td><td class="num">{ttft}</td><td class="num">{tps}</td><td class="num">{vram}</td><td class="num">{rss}</td></tr>"#,
            model = escape_html(&r.model),
            note = escape_html(&note),
            passed = r.passed,
            total = r.total,
            med = r.latency,
            p95 = fmt_opt_f(r.p95_s, 4),
            ttft = fmt_opt_f(r.ttft_s, 4),
            tps = fmt_opt_f(r.speed, 2),
            vram = fmt_opt_u(r.vram),
            rss = fmt_opt_u(r.peak_rss_mib),
        ));
    }

    let data = json!({
        "rows": rows.iter().map(|r| json!({
            "model": r.model,
            "passed": r.passed,
            "total": r.total,
            "median_s": r.latency,
            "p95_s": r.p95_s,
            "ttft_s": r.ttft_s,
            "tokens_per_s": r.speed,
            "vram_mib": r.vram,
            "peak_rss_mib": r.peak_rss_mib,
        })).collect::<Vec<_>>(),
        "pareto": pareto.choices,
    });

    format!(
        r#"<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;">
<title>bench-rank — Pareto Frontier</title>
<style>
  :root {{ --bg:#0f172a; --panel:#1e293b; --panel-alt:#162033; --border:#334155; --text:#e2e8f0; --muted:#94a3b8; --front:#22d3ee; --ok:#34d399; --warn:#fbbf24; --bad:#f87171; }}
  @media (prefers-color-scheme: light) {{ :root {{ --bg:#f8fafc; --panel:#fff; --panel-alt:#f1f5f9; --border:#cbd5e1; --text:#0f172a; --muted:#475569; --front:#0891b2; --ok:#059669; --warn:#d97706; --bad:#dc2626; }} }}
  *{{box-sizing:border-box}} body{{margin:0;padding:24px;font-family:ui-sans-serif,system-ui,sans-serif;background:var(--bg);color:var(--text)}}
  .wrap{{max-width:1180px;margin:0 auto}} h1{{margin:0 0 4px;font-size:1.5rem}} .sub{{color:var(--muted);margin-bottom:18px;font-size:.9rem}}
  .charts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px;margin-bottom:20px}}
  .card{{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:12px}} .card svg{{width:100%;height:auto;display:block}}
  .chart-bg{{fill:var(--panel-alt)}} .grid{{stroke:var(--border);stroke-dasharray:2 3;opacity:.7}} .tick{{fill:var(--muted);font-size:11px}}
  .axis-label{{fill:var(--text);font-size:12px;font-weight:600}} .hint{{fill:var(--ok);font-size:11px;font-weight:600}}
  .budget-line{{stroke:var(--warn);stroke-width:2;stroke-dasharray:5 4}} .budget-label{{fill:var(--warn);font-size:11px;font-weight:600}}
  .frontier-line{{stroke:var(--front);stroke-width:2.2}} .pt-frontier{{fill:var(--front);stroke:var(--panel);stroke-width:2}}
  .pt-other{{fill:var(--muted);stroke:var(--panel);stroke-width:1.5}} .pt-excluded{{fill:var(--bad);stroke:var(--panel);stroke-width:1.5}}
  .pt-label{{fill:var(--text);font-size:11px;pointer-events:none}}
  .table-wrap{{overflow-x:auto;background:var(--panel);border:1px solid var(--border);border-radius:12px}}
  table{{width:100%;border-collapse:collapse;font-size:.88rem}} th,td{{padding:9px 12px;border-bottom:1px solid var(--border);text-align:left;white-space:nowrap}}
  th{{color:var(--muted);font-size:.78rem;text-transform:uppercase}} .num{{text-align:right;font-variant-numeric:tabular-nums}}
  .badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:.75rem;font-weight:700}}
  .badge-front{{background:rgba(34,211,238,.16);color:var(--front);border:1px solid var(--front)}}
  .badge-dom{{background:rgba(148,163,184,.16);color:var(--muted);border:1px solid var(--border)}}
  .badge-exc{{background:rgba(251,191,36,.16);color:var(--warn);border:1px solid var(--warn)}}
  .tooltip{{position:fixed;pointer-events:none;background:var(--panel);border:1px solid var(--front);border-radius:8px;padding:8px 10px;font-size:.8rem;display:none}}
</style>
</head>
<body>
<div class="wrap">
  <h1>bench-rank — Pareto Frontier</h1>
  <div class="sub">Memory axis: {mem_label} · {front_count} Pareto optimal · {total_count} models</div>
  <div class="charts"><div class="card">{svg_lat}</div><div class="card">{svg_mem}</div></div>
  <div class="table-wrap"><table><thead><tr><th>Model</th><th>Status</th><th class="num">Accuracy</th><th class="num">Score</th><th class="num">Median (s)</th><th class="num">p95 (s)</th><th class="num">TTFT (s)</th><th class="num">Tokens/s</th><th class="num">VRAM (MiB)</th><th class="num">Peak RSS (MiB)</th></tr></thead><tbody>{tbody}</tbody></table></div>
</div>
<div id="tip" class="tooltip"></div>
<script type="application/json" id="bench-data">{json_data}</script>
<script>
(() => {{
  const data = JSON.parse(document.getElementById('bench-data').textContent || '{{}}');
  const map = new Map((data.rows || []).map(r => [r.model, r]));
  const tip = document.getElementById('tip');
  document.querySelectorAll('.point').forEach(el => {{
    el.addEventListener('mouseenter', ev => {{
      const r = map.get(el.getAttribute('data-model'));
      if (!r) return;
      tip.textContent = r.model + ' — ' + ((r.passed / r.total) * 100).toFixed(1) + '% | ' + Number(r.median_s).toFixed(4) + 's | VRAM ' + (r.vram_mib ?? '-') + ' MiB | RSS ' + (r.peak_rss_mib ?? '-') + ' MiB';
      tip.style.display = 'block';
      tip.style.left = Math.min(window.innerWidth - 320, ev.clientX + 12) + 'px';
      tip.style.top = Math.min(window.innerHeight - 60, ev.clientY + 12) + 'px';
    }});
    el.addEventListener('mouseleave', () => {{ tip.style.display = 'none'; }});
  }});
}})();
</script>
</body>
</html>
"#,
        front_count = pareto.choices.len(),
        total_count = rows.len(),
        json_data = safe_json_for_script(&data),
    )
}
