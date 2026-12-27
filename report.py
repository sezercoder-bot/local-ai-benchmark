"""Statistics, regression-gate comparison, and standalone XSS-safe HTML/SVG reporting."""
from __future__ import annotations

import html
import json
import math
import statistics
from pathlib import Path
from typing import Any

_EPS_ACC = 1e-12
_EPS_PCT = 1e-9


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _reject_nonfinite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token}")


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _safe_json_for_script(data: Any) -> str:
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    return (
        encoded.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def percentile(values: list[float], pct: float) -> float | None:
    """Compute a linear-interpolated percentile (0..100) matching PERCENTILE.INC."""
    if not values:
        return None
    if not _is_finite_number(pct) or pct < 0 or pct > 100:
        raise ValueError("pct must be between 0 and 100")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    weight = pos - lo
    return ordered[lo] * (1.0 - weight) + ordered[hi] * weight


def summarize_latencies(durations: list[float]) -> dict[str, float | None]:
    """Return rounded median, p50, p95, and p99 latency summary."""
    if not durations:
        return {"median_s": 0.0, "p50_s": None, "p95_s": None, "p99_s": None}
    med = round(statistics.median(durations), 4)
    p50 = round(percentile(durations, 50) or 0.0, 4)
    p95 = round(percentile(durations, 95) or 0.0, 4)
    p99 = round(percentile(durations, 99) or 0.0, 4)
    return {"median_s": med, "p50_s": p50, "p95_s": p95, "p99_s": p99}


def validate_result_row(row: Any, index: int | None = None) -> dict[str, Any]:
    """Validate a benchmark summary row from JSONL or JSON export."""
    label = f"row {index}" if index is not None else "row"
    if not isinstance(row, dict):
        raise ValueError(f"Invalid {label}: expected JSON object")
    model = row.get("model")
    if not isinstance(model, str) or not model.strip() or any(ord(c) < 32 or ord(c) == 127 for c in model):
        raise ValueError(f"Invalid {label}: model must be a non-empty string without control characters")
    passed = row.get("passed")
    total = row.get("total")
    median_s = row.get("median_s")
    if not _is_nonneg_int(total) or total < 1:
        raise ValueError(f"Invalid {label}: total must be a positive integer")
    if not _is_nonneg_int(passed) or passed > total:
        raise ValueError(f"Invalid {label}: passed must be an integer in 0..total")
    if not _is_finite_number(median_s) or median_s < 0:
        raise ValueError(f"Invalid {label}: median_s must be a non-negative finite number")

    for key in ("tokens_per_s", "p50_s", "p95_s", "p99_s", "ttft_s", "ttft_p95_s", "runner_peak_rss_mib"):
        if key in row and row[key] is not None and (not _is_finite_number(row[key]) or row[key] < 0):
            raise ValueError(f"Invalid {label}: {key} must be null or a non-negative finite number")
    for key in ("vram_mib", "non_vram_mib", "peak_rss_mib"):
        if key in row and row[key] is not None and not _is_nonneg_int(row[key]):
            raise ValueError(f"Invalid {label}: {key} must be null or a non-negative integer")
    if "categories" in row and row["categories"] is not None:
        if not isinstance(row["categories"], dict):
            raise ValueError(f"Invalid {label}: categories must be an object")
        for cname, stats in row["categories"].items():
            if not isinstance(cname, str) or not isinstance(stats, dict):
                raise ValueError(f"Invalid {label}: malformed category entry {cname!r}")
            cp, ct = stats.get("passed"), stats.get("total")
            if not _is_nonneg_int(ct) or ct < 1 or not _is_nonneg_int(cp) or cp > ct:
                raise ValueError(f"Invalid {label}: category {cname!r} has invalid passed/total")
    return row


def load_results(path: Path) -> list[dict[str, Any]]:
    """Load validated benchmark result rows from a JSONL file or JSON summary file."""
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise ValueError(f"No benchmark rows in {path}")
    raw_rows: list[Any]
    if text.startswith("{"):
        try:
            doc = json.loads(text, parse_constant=_reject_nonfinite)
        except json.JSONDecodeError:
            # Could be a multi-line JSONL file starting with "{".
            raw_rows = [
                json.loads(line, parse_constant=_reject_nonfinite)
                for line in text.splitlines()
                if line.strip()
            ]
        else:
            if isinstance(doc, dict) and isinstance(doc.get("results"), list):
                raw_rows = doc["results"]
            else:
                raw_rows = [doc]
    else:
        raw_rows = [
            json.loads(line, parse_constant=_reject_nonfinite)
            for line in text.splitlines()
            if line.strip()
        ]
    if not raw_rows:
        raise ValueError(f"No benchmark rows in {path}")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_rows, start=1):
        row = validate_result_row(item, idx)
        if row["model"] in seen:
            raise ValueError(f"Duplicate model result: {row['model']!r}")
        seen.add(row["model"])
        rows.append(row)
    return rows


def _dominates_3d(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["accuracy"] >= b["accuracy"]
        and a["seconds"] <= b["seconds"]
        and a["mem"] <= b["mem"]
        and (a["accuracy"] > b["accuracy"] or a["seconds"] < b["seconds"] or a["mem"] < b["mem"])
    )


def compute_pareto(
    rows: list[dict[str, Any]],
    *,
    budget: int | None = None,
    memory_field: str = "vram_mib",
) -> dict[str, Any]:
    """Compute the 3-axis Pareto frontier (accuracy desc, median_s asc, memory asc)."""
    if budget is not None and not _is_nonneg_int(budget):
        raise ValueError("budget must be a non-negative integer")
    candidates: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for row in rows:
        mem = row.get(memory_field)
        if mem is None:
            excluded.append({"model": row["model"], "reason": "unknown"})
        elif budget is not None and mem > budget:
            excluded.append({"model": row["model"], "reason": "over budget"})
        else:
            candidates.append(
                {
                    "model": row["model"],
                    "accuracy": row["passed"] / row["total"],
                    "seconds": float(row["median_s"]),
                    "mem": int(mem),
                }
            )
    choices: list[dict[str, Any]] = []
    dominated: list[dict[str, Any]] = []
    for item in candidates:
        by = [other["model"] for other in candidates if _dominates_3d(other, item)]
        if by:
            dominated.append({"model": item["model"], "by": by})
        else:
            choices.append(item)
    choices.sort(key=lambda r: (-r["accuracy"], r["seconds"], r["mem"], r["model"]))
    return {
        "budget": budget,
        "memory_field": memory_field,
        "choices": choices,
        "dominated": dominated,
        "excluded": excluded,
    }


def compute_pareto_2d(rows: list[dict[str, Any]], x_key: str) -> list[dict[str, Any]]:
    """Compute 2D Pareto-optimal points maximizing accuracy and minimizing x_key."""
    pts = []
    for row in rows:
        x = row.get(x_key)
        if x is None or not _is_finite_number(x):
            continue
        pts.append({"model": row["model"], "accuracy": row["passed"] / row["total"], "x": float(x)})
    pts.sort(key=lambda p: (p["x"], -p["accuracy"], p["model"]))
    frontier: list[dict[str, Any]] = []
    best_acc = -1.0
    for p in pts:
        # Strict improvement on accuracy for higher x; keep ties at identical x and accuracy.
        if p["accuracy"] > best_acc + _EPS_ACC:
            frontier.append(p)
            best_acc = p["accuracy"]
        elif frontier and abs(p["accuracy"] - best_acc) <= _EPS_ACC and abs(p["x"] - frontier[-1]["x"]) <= _EPS_PCT:
            frontier.append(p)
    return frontier


def _pct_change(base: float, cand: float) -> float | None:
    if base == 0:
        return 0.0 if cand == 0 else None
    return ((cand - base) / base) * 100.0


def compare_runs(
    baseline_rows: list[dict[str, Any]],
    candidate_rows: list[dict[str, Any]],
    *,
    max_accuracy_drop: float = 0.0,
    max_latency_increase_pct: float = 20.0,
    max_p95_increase_pct: float | None = None,
    max_ttft_increase_pct: float | None = None,
    min_tps_ratio: float | None = None,
    max_vram_increase_mib: int | None = None,
    max_rss_increase_mib: int | None = None,
    max_category_accuracy_drop: float | None = None,
    fail_on_missing: bool = False,
    match_single: bool = False,
) -> dict[str, Any]:
    """Compare candidate benchmark rows against baseline rows for CI regression gating."""
    if not baseline_rows or not candidate_rows:
        raise ValueError("Both baseline and candidate must contain at least one row")
    if not _is_finite_number(max_accuracy_drop) or not (0.0 <= max_accuracy_drop <= 1.0):
        raise ValueError("max_accuracy_drop must be in 0..1")
    if not _is_finite_number(max_latency_increase_pct) or max_latency_increase_pct < 0:
        raise ValueError("max_latency_increase_pct must be a non-negative finite number")
    for name, val in (
        ("max_p95_increase_pct", max_p95_increase_pct),
        ("max_ttft_increase_pct", max_ttft_increase_pct),
        ("min_tps_ratio", min_tps_ratio),
    ):
        if val is not None and (not _is_finite_number(val) or val < 0):
            raise ValueError(f"{name} must be a non-negative finite number")
    for name, val in (
        ("max_vram_increase_mib", max_vram_increase_mib),
        ("max_rss_increase_mib", max_rss_increase_mib),
    ):
        if val is not None and not _is_nonneg_int(val):
            raise ValueError(f"{name} must be a non-negative integer")
    if max_category_accuracy_drop is not None and (
        not _is_finite_number(max_category_accuracy_drop) or not (0.0 <= max_category_accuracy_drop <= 1.0)
    ):
        raise ValueError("max_category_accuracy_drop must be in 0..1")

    base_map = {r["model"]: r for r in baseline_rows}
    cand_map = {r["model"]: r for r in candidate_rows}
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    missing_models: list[str] = []
    new_models: list[str] = []

    if match_single and len(baseline_rows) == 1 and len(candidate_rows) == 1:
        pairs.append((baseline_rows[0], candidate_rows[0]))
    else:
        for name in sorted(base_map):
            if name in cand_map:
                pairs.append((base_map[name], cand_map[name]))
            else:
                missing_models.append(name)
        new_models = sorted(name for name in cand_map if name not in base_map)

    if not pairs:
        raise ValueError("No matching models between baseline and candidate (use --match-single for 1-to-1 renamed runs)")

    comparisons: list[dict[str, Any]] = []
    overall_passed = True

    if fail_on_missing and missing_models:
        overall_passed = False

    for base, cand in pairs:
        failures: list[str] = []
        base_acc = base["passed"] / base["total"]
        cand_acc = cand["passed"] / cand["total"]
        acc_delta = cand_acc - base_acc
        if acc_delta < -max_accuracy_drop - _EPS_ACC:
            failures.append(
                f"accuracy dropped {base_acc * 100:.2f}% -> {cand_acc * 100:.2f}% "
                f"({acc_delta * 100:+.2f}pp, max drop {max_accuracy_drop * 100:.2f}pp)"
            )

        base_lat = float(base["median_s"])
        cand_lat = float(cand["median_s"])
        lat_pct = _pct_change(base_lat, cand_lat)
        if lat_pct is None or lat_pct > max_latency_increase_pct + _EPS_PCT:
            pct_str = "inf" if lat_pct is None else f"{lat_pct:+.1f}%"
            failures.append(
                f"median_s increased {base_lat:.4f}s -> {cand_lat:.4f}s "
                f"({pct_str}, max +{max_latency_increase_pct:.1f}%)"
            )

        p95_pct: float | None = None
        if base.get("p95_s") is not None and cand.get("p95_s") is not None:
            p95_pct = _pct_change(float(base["p95_s"]), float(cand["p95_s"]))
            if max_p95_increase_pct is not None and (p95_pct is None or p95_pct > max_p95_increase_pct + _EPS_PCT):
                pct_str = "inf" if p95_pct is None else f"{p95_pct:+.1f}%"
                failures.append(
                    f"p95_s increased {base['p95_s']:.4f}s -> {cand['p95_s']:.4f}s "
                    f"({pct_str}, max +{max_p95_increase_pct:.1f}%)"
                )

        ttft_pct: float | None = None
        if base.get("ttft_s") is not None and cand.get("ttft_s") is not None:
            ttft_pct = _pct_change(float(base["ttft_s"]), float(cand["ttft_s"]))
            if max_ttft_increase_pct is not None and (ttft_pct is None or ttft_pct > max_ttft_increase_pct + _EPS_PCT):
                pct_str = "inf" if ttft_pct is None else f"{ttft_pct:+.1f}%"
                failures.append(
                    f"ttft_s increased {base['ttft_s']:.4f}s -> {cand['ttft_s']:.4f}s "
                    f"({pct_str}, max +{max_ttft_increase_pct:.1f}%)"
                )

        tps_ratio: float | None = None
        if base.get("tokens_per_s") not in (None, 0) and cand.get("tokens_per_s") is not None:
            tps_ratio = float(cand["tokens_per_s"]) / float(base["tokens_per_s"])
            if min_tps_ratio is not None and tps_ratio < min_tps_ratio - _EPS_PCT:
                failures.append(
                    f"tokens_per_s regressed {base['tokens_per_s']:.2f} -> {cand['tokens_per_s']:.2f} "
                    f"(ratio {tps_ratio:.2f}, min {min_tps_ratio:.2f})"
                )

        vram_delta: int | None = None
        if base.get("vram_mib") is not None and cand.get("vram_mib") is not None:
            vram_delta = int(cand["vram_mib"]) - int(base["vram_mib"])
            if max_vram_increase_mib is not None and vram_delta > max_vram_increase_mib:
                failures.append(
                    f"vram_mib increased {base['vram_mib']} -> {cand['vram_mib']} MiB "
                    f"(+{vram_delta} MiB, max +{max_vram_increase_mib} MiB)"
                )

        rss_delta: int | None = None
        if base.get("peak_rss_mib") is not None and cand.get("peak_rss_mib") is not None:
            rss_delta = int(cand["peak_rss_mib"]) - int(base["peak_rss_mib"])
            if max_rss_increase_mib is not None and rss_delta > max_rss_increase_mib:
                failures.append(
                    f"peak_rss_mib increased {base['peak_rss_mib']} -> {cand['peak_rss_mib']} MiB "
                    f"(+{rss_delta} MiB, max +{max_rss_increase_mib} MiB)"
                )

        category_regressions: list[str] = []
        base_cats = base.get("categories") or {}
        cand_cats = cand.get("categories") or {}
        if max_category_accuracy_drop is not None and isinstance(base_cats, dict) and isinstance(cand_cats, dict):
            for cat in sorted(set(base_cats) & set(cand_cats)):
                bc, cc = base_cats[cat], cand_cats[cat]
                b_acc = bc["passed"] / bc["total"]
                c_acc = cc["passed"] / cc["total"]
                delta = c_acc - b_acc
                if delta < -max_category_accuracy_drop - _EPS_ACC:
                    msg = f"category '{cat}' accuracy {b_acc * 100:.1f}% -> {c_acc * 100:.1f}%"
                    category_regressions.append(msg)
                    failures.append(msg)

        status = "pass" if not failures else "fail"
        if failures:
            overall_passed = False

        comparisons.append(
            {
                "model": cand["model"],
                "baseline_model": base["model"],
                "status": status,
                "baseline": {
                    "accuracy": round(base_acc, 4),
                    "median_s": base_lat,
                    "p95_s": base.get("p95_s"),
                    "ttft_s": base.get("ttft_s"),
                    "tokens_per_s": base.get("tokens_per_s"),
                    "vram_mib": base.get("vram_mib"),
                    "peak_rss_mib": base.get("peak_rss_mib"),
                },
                "candidate": {
                    "accuracy": round(cand_acc, 4),
                    "median_s": cand_lat,
                    "p95_s": cand.get("p95_s"),
                    "ttft_s": cand.get("ttft_s"),
                    "tokens_per_s": cand.get("tokens_per_s"),
                    "vram_mib": cand.get("vram_mib"),
                    "peak_rss_mib": cand.get("peak_rss_mib"),
                },
                "deltas": {
                    "accuracy_pp": round(acc_delta * 100.0, 2),
                    "median_s_delta": round(cand_lat - base_lat, 4),
                    "median_s_pct": round(lat_pct, 2) if lat_pct is not None else None,
                    "p95_s_pct": round(p95_pct, 2) if p95_pct is not None else None,
                    "ttft_s_pct": round(ttft_pct, 2) if ttft_pct is not None else None,
                    "tps_ratio": round(tps_ratio, 3) if tps_ratio is not None else None,
                    "vram_delta_mib": vram_delta,
                    "rss_delta_mib": rss_delta,
                },
                "category_regressions": category_regressions,
                "failures": failures,
            }
        )

    return {
        "passed": overall_passed,
        "thresholds": {
            "max_accuracy_drop": max_accuracy_drop,
            "max_latency_increase_pct": max_latency_increase_pct,
            "max_p95_increase_pct": max_p95_increase_pct,
            "max_ttft_increase_pct": max_ttft_increase_pct,
            "min_tps_ratio": min_tps_ratio,
            "max_vram_increase_mib": max_vram_increase_mib,
            "max_rss_increase_mib": max_rss_increase_mib,
            "max_category_accuracy_drop": max_category_accuracy_drop,
            "fail_on_missing": fail_on_missing,
        },
        "comparisons": comparisons,
        "missing_models": missing_models,
        "new_models": new_models,
    }


def format_compare_markdown(report: dict[str, Any]) -> str:
    """Format a compare_runs() report as a concise Markdown summary."""
    verdict = "PASS" if report["passed"] else "FAIL"
    lines = [
        f"## Regression Gate: {verdict}",
        "",
        "| Model | Status | Accuracy Δ | Median Latency Δ | TPS Ratio | VRAM Δ (MiB) | RSS Δ (MiB) | Details |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for entry in report["comparisons"]:
        d = entry["deltas"]
        acc = f"{d['accuracy_pp']:+.2f}pp"
        lat = "inf" if d["median_s_pct"] is None else f"{d['median_s_pct']:+.2f}%"
        tps = f"{d['tps_ratio']:.2f}x" if d["tps_ratio"] is not None else "-"
        vram = f"{d['vram_delta_mib']:+d}" if d["vram_delta_mib"] is not None else "-"
        rss = f"{d['rss_delta_mib']:+d}" if d["rss_delta_mib"] is not None else "-"
        label = (
            entry["model"]
            if entry["model"] == entry["baseline_model"]
            else f"{entry['baseline_model']} -> {entry['model']}"
        )
        details = "; ".join(entry["failures"]) if entry["failures"] else "OK"
        lines.append(f"| {label} | {entry['status'].upper()} | {acc} | {lat} | {tps} | {vram} | {rss} | {details} |")
    if report["missing_models"]:
        lines.append("")
        lines.append(f"Missing in candidate: {', '.join(report['missing_models'])}")
    if report["new_models"]:
        lines.append("")
        lines.append(f"New in candidate: {', '.join(report['new_models'])}")
    return "\n".join(lines) + "\n"


def _render_static_svg(
    rows: list[dict[str, Any]],
    *,
    x_key: str,
    x_label: str,
    chart_id: str,
    frontier_models: set[str],
    budget: int | None = None,
) -> str:
    """Render an XSS-safe static SVG scatter plot with a 2D Pareto step-frontier."""
    width, height = 560, 320
    pad_l, pad_r, pad_t, pad_b = 58, 28, 26, 48
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    points = [
        (float(r[x_key]), (r["passed"] / r["total"]) * 100.0, r)
        for r in rows
        if r.get(x_key) is not None and _is_finite_number(r.get(x_key))
    ]
    if not points:
        return (
            f'<svg id="{_escape(chart_id)}" viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{_escape(x_label)} chart">'
            f'<rect x="0" y="0" width="{width}" height="{height}" rx="12" class="chart-bg"/>'
            f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" class="axis-label">'
            f'No data for {_escape(x_label)}</text></svg>'
        )

    xs = [p[0] for p in points]
    if budget is not None and x_key in ("vram_mib", "peak_rss_mib"):
        xs.append(float(budget))
    min_x, max_x = min(xs), max(xs)
    if max_x <= min_x:
        span_x = max(1.0, abs(min_x) * 0.2)
        min_x = max(0.0, min_x - span_x * 0.5)
        max_x = min_x + span_x
    else:
        pad_x = (max_x - min_x) * 0.08
        min_x = max(0.0, min_x - pad_x)
        max_x = max_x + pad_x

    def sx(val: float) -> float:
        return pad_l + ((val - min_x) / (max_x - min_x)) * plot_w

    def sy(acc_pct: float) -> float:
        return pad_t + plot_h - (acc_pct / 100.0) * plot_h

    parts = [
        f'<svg id="{_escape(chart_id)}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Accuracy vs {_escape(x_label)} Pareto Frontier">',
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="12" class="chart-bg"/>',
    ]

    for tick in (0, 25, 50, 75, 100):
        y = sy(tick)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">{tick}%</text>')

    for idx in range(5):
        val = min_x + (max_x - min_x) * (idx / 4.0)
        x = sx(val)
        fmt = f"{val:.0f}" if x_key in ("vram_mib", "peak_rss_mib") else f"{val:.2f}"
        parts.append(f'<line x1="{x:.1f}" y1="{pad_t}" x2="{x:.1f}" y2="{pad_t + plot_h}" class="grid"/>')
        parts.append(f'<text x="{x:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" class="tick">{fmt}</text>')

    parts.append(
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{height - 10}" text-anchor="middle" class="axis-label">'
        f'{_escape(x_label)} (lower is better)</text>'
    )
    parts.append(
        f'<text x="16" y="{pad_t + plot_h / 2:.1f}" text-anchor="middle" '
        f'transform="rotate(-90 16 {pad_t + plot_h / 2:.1f})" class="axis-label">Accuracy (%)</text>'
    )
    parts.append(f'<text x="{pad_l + 6}" y="{pad_t + 14}" class="hint">↖ Ideal</text>')

    if budget is not None and x_key in ("vram_mib", "peak_rss_mib"):
        bx = sx(float(budget))
        parts.append(
            f'<line x1="{bx:.1f}" y1="{pad_t}" x2="{bx:.1f}" y2="{pad_t + plot_h}" class="budget-line"/>'
        )
        parts.append(
            f'<text x="{bx - 4:.1f}" y="{pad_t + 14}" text-anchor="end" class="budget-label">'
            f'Budget {budget} MiB</text>'
        )

    front_2d = compute_pareto_2d(rows, x_key)
    if len(front_2d) >= 2:
        step_pts: list[str] = []
        for idx, pt in enumerate(front_2d):
            px, py = sx(pt["x"]), sy(pt["accuracy"] * 100.0)
            if idx == 0:
                step_pts.append(f"{px:.1f},{py:.1f}")
            else:
                prev_y = sy(front_2d[idx - 1]["accuracy"] * 100.0)
                step_pts.append(f"{px:.1f},{prev_y:.1f}")
                step_pts.append(f"{px:.1f},{py:.1f}")
        parts.append(f'<polyline points="{" ".join(step_pts)}" fill="none" class="frontier-line"/>')

    front_2d_names = {pt["model"] for pt in front_2d}
    for x_val, acc_pct, row in points:
        cx, cy = sx(x_val), sy(acc_pct)
        model = row["model"]
        is_front = model in frontier_models or model in front_2d_names
        css_cls = "pt-frontier" if is_front else "pt-other"
        over = budget is not None and x_key in ("vram_mib", "peak_rss_mib") and x_val > budget
        if over:
            css_cls = "pt-excluded"
        radius = 7 if is_front else 5
        title_txt = f"{model}: {acc_pct:.1f}% ({row['passed']}/{row['total']}), {x_key}={x_val}"
        parts.append(
            f'<g class="point" data-model="{_escape(model)}" data-acc="{acc_pct:.1f}" '
            f'data-x="{_escape(x_val)}" data-xkey="{_escape(x_key)}">'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius}" class="{css_cls}"/>'
            f'<text x="{cx + 9:.1f}" y="{cy + 4:.1f}" class="pt-label">{_escape(model)}</text>'
            f'<title>{_escape(title_txt)}</title></g>'
        )

    parts.append("</svg>")
    return "".join(parts)


def format_html_report(
    rows: list[dict[str, Any]],
    *,
    title: str = "Local AI Benchmark — Pareto Frontier",
    budget: int | None = None,
    memory_field: str = "vram_mib",
    comparison: dict[str, Any] | None = None,
) -> str:
    """Render a self-contained, strictly XSS-safe HTML/SVG Pareto-frontier dashboard."""
    if memory_field not in ("vram_mib", "peak_rss_mib"):
        raise ValueError("memory_field must be 'vram_mib' or 'peak_rss_mib'")
    pareto = compute_pareto(rows, budget=budget, memory_field=memory_field)
    frontier_set = {item["model"] for item in pareto["choices"]}
    dominated_map = {item["model"]: item["by"] for item in pareto["dominated"]}
    excluded_map = {item["model"]: item["reason"] for item in pareto["excluded"]}

    best_acc = max((r["passed"] / r["total"] * 100.0 for r in rows), default=0.0)
    fastest = min((float(r["median_s"]) for r in rows), default=0.0)
    tps_vals = [float(r["tokens_per_s"]) for r in rows if r.get("tokens_per_s") is not None]
    best_tps = max(tps_vals) if tps_vals else None
    mem_vals = [int(r[memory_field]) for r in rows if r.get(memory_field) is not None]
    min_mem = min(mem_vals) if mem_vals else None

    svg_latency = _render_static_svg(
        rows,
        x_key="median_s",
        x_label="Median Latency (s)",
        chart_id="chart-latency",
        frontier_models=frontier_set,
    )
    mem_label = "VRAM (MiB)" if memory_field == "vram_mib" else "Peak RSS (MiB)"
    svg_memory = _render_static_svg(
        rows,
        x_key=memory_field,
        x_label=mem_label,
        chart_id="chart-memory",
        frontier_models=frontier_set,
        budget=budget,
    )

    table_rows_html: list[str] = []
    sorted_rows = sorted(
        rows,
        key=lambda r: (-(r["passed"] / r["total"]), float(r["median_s"]), r["model"]),
    )
    for r in sorted_rows:
        m = r["model"]
        acc = (r["passed"] / r["total"]) * 100.0
        if m in frontier_set:
            status_cls, status_lbl, note = "badge-front", "Pareto", "Optimal"
        elif m in dominated_map:
            status_cls, status_lbl = "badge-dom", "Dominated"
            note = "by " + ", ".join(dominated_map[m])
        else:
            status_cls, status_lbl = "badge-exc", "Excluded"
            note = excluded_map.get(m, "no memory")

        def _fmt_f(key: str, digits: int = 4) -> str:
            val = r.get(key)
            return f"{float(val):.{digits}f}" if val is not None else "-"

        def _fmt_i(key: str) -> str:
            val = r.get(key)
            return str(int(val)) if val is not None else "-"

        table_rows_html.append(
            "<tr>"
            f'<td class="model-cell">{_escape(m)}</td>'
            f'<td><span class="badge {status_cls}" title="{_escape(note)}">{_escape(status_lbl)}</span></td>'
            f'<td class="num">{acc:.1f}%</td>'
            f'<td class="num">{r["passed"]}/{r["total"]}</td>'
            f'<td class="num">{_fmt_f("median_s", 4)}</td>'
            f'<td class="num">{_fmt_f("p95_s", 4)}</td>'
            f'<td class="num">{_fmt_f("p99_s", 4)}</td>'
            f'<td class="num">{_fmt_f("ttft_s", 4)}</td>'
            f'<td class="num">{_fmt_f("tokens_per_s", 2)}</td>'
            f'<td class="num">{_fmt_i("vram_mib")}</td>'
            f'<td class="num">{_fmt_i("peak_rss_mib")}</td>'
            "</tr>"
        )

    categories_set = sorted(
        {cat for r in rows if isinstance(r.get("categories"), dict) for cat in r["categories"]}
    )
    cat_section_html = ""
    if categories_set:
        blocks: list[str] = []
        for cat in categories_set:
            bars: list[str] = []
            for r in sorted_rows:
                stat = (r.get("categories") or {}).get(cat)
                if not stat:
                    continue
                pct = (stat["passed"] / stat["total"]) * 100.0
                bars.append(
                    f'<div class="cat-row"><span class="cat-model">{_escape(r["model"])}</span>'
                    f'<div class="bar-track"><div class="bar-fill" style="width:{pct:.1f}%"></div></div>'
                    f'<span class="cat-val">{pct:.1f}% ({stat["passed"]}/{stat["total"]})</span></div>'
                )
            blocks.append(f'<div class="card"><h3>{_escape(cat)}</h3>{"".join(bars)}</div>')
        cat_section_html = (
            '<section class="section"><h2>Category Breakdown</h2>'
            f'<div class="cat-grid">{"".join(blocks)}</div></section>'
        )

    compare_section_html = ""
    if comparison is not None:
        verdict = "PASS" if comparison["passed"] else "FAIL"
        verdict_cls = "badge-front" if comparison["passed"] else "badge-fail"
        c_rows: list[str] = []
        for entry in comparison["comparisons"]:
            d = entry["deltas"]
            lbl = (
                entry["model"]
                if entry["model"] == entry["baseline_model"]
                else f"{entry['baseline_model']} -> {entry['model']}"
            )
            st_cls = "badge-front" if entry["status"] == "pass" else "badge-fail"
            lat_s = "inf" if d["median_s_pct"] is None else f"{d['median_s_pct']:+.2f}%"
            tps_s = f"{d['tps_ratio']:.2f}x" if d["tps_ratio"] is not None else "-"
            vram_s = f"{d['vram_delta_mib']:+d}" if d["vram_delta_mib"] is not None else "-"
            rss_s = f"{d['rss_delta_mib']:+d}" if d["rss_delta_mib"] is not None else "-"
            msg = "; ".join(entry["failures"]) if entry["failures"] else "Within thresholds"
            c_rows.append(
                "<tr>"
                f'<td class="model-cell">{_escape(lbl)}</td>'
                f'<td><span class="badge {st_cls}">{_escape(entry["status"].upper())}</span></td>'
                f'<td class="num">{d["accuracy_pp"]:+.2f}pp</td>'
                f'<td class="num">{_escape(lat_s)}</td>'
                f'<td class="num">{_escape(tps_s)}</td>'
                f'<td class="num">{_escape(vram_s)}</td>'
                f'<td class="num">{_escape(rss_s)}</td>'
                f'<td>{_escape(msg)}</td>'
                "</tr>"
            )
        compare_section_html = (
            f'<section class="section"><h2>Regression Gate <span class="badge {verdict_cls}">{verdict}</span></h2>'
            '<div class="table-wrap"><table><thead><tr>'
            '<th>Model</th><th>Status</th><th class="num">Accuracy Δ</th>'
            '<th class="num">Median Latency Δ</th><th class="num">TPS Ratio</th>'
            '<th class="num">VRAM Δ (MiB)</th><th class="num">RSS Δ (MiB)</th><th>Details</th>'
            f'</tr></thead><tbody>{"".join(c_rows)}</tbody></table></div></section>'
        )

    payload = _safe_json_for_script(
        {
            "rows": sorted_rows,
            "pareto": pareto,
            "budget": budget,
            "memory_field": memory_field,
        }
    )

    best_tps_str = f"{best_tps:.2f}" if best_tps is not None else "-"
    min_mem_str = f"{min_mem} MiB" if min_mem is not None else "-"
    budget_note = f"Budget: {budget} MiB ({mem_label})" if budget is not None else f"Memory axis: {mem_label}"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;">
<title>{_escape(title)}</title>
<style>
  :root {{
    --bg: #0f172a;
    --panel: #1e293b;
    --panel-alt: #162033;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --front: #22d3ee;
    --ok: #34d399;
    --warn: #fbbf24;
    --bad: #f87171;
  }}
  @media (prefers-color-scheme: light) {{
    :root {{
      --bg: #f8fafc;
      --panel: #ffffff;
      --panel-alt: #f1f5f9;
      --border: #cbd5e1;
      --text: #0f172a;
      --muted: #475569;
      --accent: #0284c7;
      --front: #0891b2;
      --ok: #059669;
      --warn: #d97706;
      --bad: #dc2626;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  .wrap {{ max-width: 1220px; margin: 0 auto; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 1.55rem; letter-spacing: -0.02em; }}
  h2 {{ margin: 0 0 12px; font-size: 1.12rem; }}
  h3 {{ margin: 0 0 10px; font-size: 0.95rem; text-transform: capitalize; color: var(--accent); }}
  .subtitle {{ color: var(--muted); font-size: 0.9rem; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }}
  .kpi-label {{ color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  .kpi-val {{ font-size: 1.35rem; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }}
  .charts {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 16px; margin-bottom: 20px; }}
  .chart-card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px; }}
  .chart-card svg {{ width: 100%; height: auto; display: block; }}
  .chart-bg {{ fill: var(--panel-alt); }}
  .grid {{ stroke: var(--border); stroke-width: 1; stroke-dasharray: 2 3; opacity: 0.7; }}
  .tick {{ fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }}
  .axis-label {{ fill: var(--text); font-size: 12px; font-weight: 600; }}
  .hint {{ fill: var(--ok); font-size: 11px; font-weight: 600; }}
  .budget-line {{ stroke: var(--warn); stroke-width: 2; stroke-dasharray: 5 4; }}
  .budget-label {{ fill: var(--warn); font-size: 11px; font-weight: 600; }}
  .frontier-line {{ stroke: var(--front); stroke-width: 2.2; stroke-linejoin: round; opacity: 0.9; }}
  .pt-frontier {{ fill: var(--front); stroke: var(--panel); stroke-width: 2; }}
  .pt-other {{ fill: var(--muted); stroke: var(--panel); stroke-width: 1.5; opacity: 0.85; }}
  .pt-excluded {{ fill: var(--bad); stroke: var(--panel); stroke-width: 1.5; opacity: 0.8; }}
  .pt-label {{ fill: var(--text); font-size: 11px; pointer-events: none; }}
  .point {{ cursor: pointer; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-bottom: 12px; }}
  .controls input, .controls select {{
    background: var(--panel); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 10px; font-size: 0.9rem;
  }}
  .section {{ margin-top: 22px; }}
  .table-wrap {{ overflow-x: auto; background: var(--panel); border: 1px solid var(--border); border-radius: 12px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ padding: 9px 12px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
  th {{ color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.03em; cursor: pointer; }}
  th.num, td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  tr:last-child td {{ border-bottom: none; }}
  tr:hover td {{ background: var(--panel-alt); }}
  .model-cell {{ font-weight: 600; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 700; }}
  .badge-front {{ background: rgba(34, 211, 238, 0.16); color: var(--front); border: 1px solid var(--front); }}
  .badge-dom {{ background: rgba(148, 163, 184, 0.16); color: var(--muted); border: 1px solid var(--border); }}
  .badge-exc {{ background: rgba(251, 191, 36, 0.16); color: var(--warn); border: 1px solid var(--warn); }}
  .badge-fail {{ background: rgba(248, 113, 113, 0.16); color: var(--bad); border: 1px solid var(--bad); }}
  .cat-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 12px; }}
  .cat-row {{ display: grid; grid-template-columns: 120px 1fr 90px; gap: 8px; align-items: center; margin-bottom: 6px; font-size: 0.82rem; }}
  .cat-model {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .bar-track {{ height: 8px; background: var(--panel-alt); border-radius: 999px; overflow: hidden; }}
  .bar-fill {{ height: 100%; background: var(--accent); border-radius: 999px; }}
  .cat-val {{ text-align: right; color: var(--muted); font-variant-numeric: tabular-nums; }}
  .tooltip {{
    position: fixed; pointer-events: none; background: var(--panel); color: var(--text);
    border: 1px solid var(--accent); border-radius: 8px; padding: 8px 10px; font-size: 0.8rem;
    box-shadow: 0 10px 24px rgba(0,0,0,0.35); display: none; z-index: 20; max-width: 280px;
  }}
  footer {{ margin-top: 24px; color: var(--muted); font-size: 0.8rem; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{_escape(title)}</h1>
      <div class="subtitle">{_escape(budget_note)} · Self-contained offline report</div>
    </div>
  </header>

  <div class="kpis">
    <div class="card"><div class="kpi-label">Models</div><div class="kpi-val">{len(rows)}</div></div>
    <div class="card"><div class="kpi-label">Pareto Optimal</div><div class="kpi-val">{len(pareto["choices"])}</div></div>
    <div class="card"><div class="kpi-label">Best Accuracy</div><div class="kpi-val">{best_acc:.1f}%</div></div>
    <div class="card"><div class="kpi-label">Fastest Median</div><div class="kpi-val">{fastest:.4f}s</div></div>
    <div class="card"><div class="kpi-label">Best Tokens/s</div><div class="kpi-val">{_escape(best_tps_str)}</div></div>
    <div class="card"><div class="kpi-label">Lowest {_escape(mem_label)}</div><div class="kpi-val">{_escape(min_mem_str)}</div></div>
  </div>

  <div class="charts">
    <div class="chart-card">
      <h2>Accuracy vs Median Latency</h2>
      {svg_latency}
    </div>
    <div class="chart-card">
      <h2>Accuracy vs {_escape(mem_label)}</h2>
      {svg_memory}
    </div>
  </div>

  {compare_section_html}

  <section class="section">
    <h2>Results Table</h2>
    <div class="controls">
      <input id="filter-input" type="search" placeholder="Filter models…" aria-label="Filter models">
      <select id="status-filter" aria-label="Filter status">
        <option value="all">All statuses</option>
        <option value="Pareto">Pareto optimal</option>
        <option value="Dominated">Dominated</option>
        <option value="Excluded">Excluded</option>
      </select>
    </div>
    <div class="table-wrap">
      <table id="results-table">
        <thead>
          <tr>
            <th>Model</th><th>Status</th><th class="num">Accuracy</th><th class="num">Score</th>
            <th class="num">Median (s)</th><th class="num">p95 (s)</th><th class="num">p99 (s)</th>
            <th class="num">TTFT (s)</th><th class="num">Tokens/s</th>
            <th class="num">VRAM (MiB)</th><th class="num">Peak RSS (MiB)</th>
          </tr>
        </thead>
        <tbody>{"".join(table_rows_html)}</tbody>
      </table>
    </div>
  </section>

  {cat_section_html}

  <footer>Generated by local-ai-benchmark v2.0.0. Memory snapshots do not guarantee peak OS/GPU allocation.</footer>
</div>
<div id="tooltip" class="tooltip" role="tooltip"></div>
<script type="application/json" id="bench-data">{payload}</script>
<script>
(() => {{
  const dataEl = document.getElementById('bench-data');
  const data = JSON.parse(dataEl.textContent || '{{}}');
  const byModel = new Map((data.rows || []).map(r => [r.model, r]));
  const tip = document.getElementById('tooltip');

  document.querySelectorAll('.point').forEach(node => {{
    node.addEventListener('mouseenter', ev => {{
      const model = node.getAttribute('data-model') || '';
      const row = byModel.get(model);
      if (!row) return;
      tip.textContent = '';
      const title = document.createElement('strong');
      title.textContent = model;
      tip.appendChild(title);
      const lines = [
        'Accuracy: ' + ((row.passed / row.total) * 100).toFixed(1) + '% (' + row.passed + '/' + row.total + ')',
        'Median: ' + Number(row.median_s).toFixed(4) + 's' + (row.p95_s != null ? ' | p95: ' + Number(row.p95_s).toFixed(4) + 's' : ''),
        'TTFT: ' + (row.ttft_s != null ? Number(row.ttft_s).toFixed(4) + 's' : '-') + ' | TPS: ' + (row.tokens_per_s != null ? Number(row.tokens_per_s).toFixed(2) : '-'),
        'VRAM: ' + (row.vram_mib != null ? row.vram_mib + ' MiB' : '-') + ' | RSS: ' + (row.peak_rss_mib != null ? row.peak_rss_mib + ' MiB' : '-'),
      ];
      for (const line of lines) {{
        const div = document.createElement('div');
        div.textContent = line;
        tip.appendChild(div);
      }}
      tip.style.display = 'block';
      tip.style.left = Math.min(window.innerWidth - 290, ev.clientX + 12) + 'px';
      tip.style.top = Math.min(window.innerHeight - 130, ev.clientY + 12) + 'px';
    }});
    node.addEventListener('mousemove', ev => {{
      tip.style.left = Math.min(window.innerWidth - 290, ev.clientX + 12) + 'px';
      tip.style.top = Math.min(window.innerHeight - 130, ev.clientY + 12) + 'px';
    }});
    node.addEventListener('mouseleave', () => {{ tip.style.display = 'none'; }});
  }});

  const searchEl = document.getElementById('filter-input');
  const statusEl = document.getElementById('status-filter');
  const tbody = document.querySelector('#results-table tbody');
  function applyFilters() {{
    const q = (searchEl.value || '').trim().toLowerCase();
    const st = statusEl.value;
    Array.from(tbody.rows).forEach(tr => {{
      const name = (tr.cells[0].textContent || '').toLowerCase();
      const status = (tr.cells[1].textContent || '').trim();
      const show = (!q || name.includes(q)) && (st === 'all' || status === st);
      tr.style.display = show ? '' : 'none';
    }});
  }}
  searchEl.addEventListener('input', applyFilters);
  statusEl.addEventListener('change', applyFilters);

  const headers = Array.from(document.querySelectorAll('#results-table th'));
  let sortCol = -1, sortAsc = true;
  headers.forEach((th, idx) => {{
    th.addEventListener('click', () => {{
      sortAsc = sortCol === idx ? !sortAsc : (idx >= 4);
      sortCol = idx;
      const rows = Array.from(tbody.rows);
      rows.sort((a, b) => {{
        const av = (a.cells[idx].textContent || '').trim();
        const bv = (b.cells[idx].textContent || '').trim();
        const an = parseFloat(av.replace('%', ''));
        const bn = parseFloat(bv.replace('%', ''));
        const aMiss = av === '-';
        const bMiss = bv === '-';
        if (idx >= 2 && idx !== 3 && (!Number.isNaN(an) || aMiss) && (!Number.isNaN(bn) || bMiss)) {{
          if (aMiss && bMiss) return 0;
          if (aMiss) return 1;
          if (bMiss) return -1;
          return sortAsc ? an - bn : bn - an;
        }}
        return sortAsc ? av.localeCompare(bv) : bv.localeCompare(av);
      }});
      rows.forEach(r => tbody.appendChild(r));
    }});
  }});
}})();
</script>
</body>
</html>
"""
