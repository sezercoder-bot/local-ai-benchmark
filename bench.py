"""Compare Ollama tags across scored cases and record timing, throughput, and memory metrics."""
from __future__ import annotations

import argparse
import json
import resource
import statistics
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

from grading import grade_answer, load_cases, validate_case, validate_json_schema
from report import (
    compare_runs,
    compute_pareto,
    format_compare_markdown,
    format_html_report,
    load_results,
    percentile,
    summarize_latencies,
)

SERVER = "http://127.0.0.1:11434"
__version__ = "2.0.0"

__all__ = [
    "SERVER",
    "__version__",
    "request",
    "request_stream",
    "measure",
    "measure_sample",
    "memory",
    "read_peak_rss_mib",
    "read_runner_peak_rss_mib",
    "benchmark",
    "format_json_summary",
    "format_markdown_summary",
    "format_html_report",
    "grade_answer",
    "load_cases",
    "validate_case",
    "validate_json_schema",
    "percentile",
    "compare_runs",
    "compute_pareto",
    "load_results",
    "main",
]


def request(path, body=None):
    data = json.dumps(body).encode() if body else None
    req = Request(SERVER + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=180) as response:
        result = json.load(response)
    if not isinstance(result, dict) or result.get("error"):
        raise ValueError("Unexpected server response")
    return result


def request_stream(path, body):
    """POST JSON to an NDJSON streaming endpoint and return (chunks, ttft_s, elapsed_s)."""
    data = json.dumps(body).encode()
    req = Request(SERVER + path, data=data, headers={"Content-Type": "application/json"})
    start = time.perf_counter()
    ttft_s = None
    chunks = []
    with urlopen(req, timeout=180) as response:
        for raw_line in response:
            line = raw_line.decode("utf-8").strip()
            if not line:
                continue
            chunk = json.loads(line)
            if not isinstance(chunk, dict) or chunk.get("error"):
                raise ValueError("Unexpected server response")
            if ttft_s is None and isinstance(chunk.get("response"), str) and chunk["response"]:
                ttft_s = time.perf_counter() - start
            chunks.append(chunk)
    elapsed_s = time.perf_counter() - start
    return chunks, ttft_s, elapsed_s


def _positive_int_or_zero(value):
    return value if type(value) is int and value > 0 else 0


def measure_sample(model, prompt, *, stream=False, num_predict=64):
    """Run one generation request and return detailed timing and token counters."""
    body = {
        "model": model,
        "prompt": prompt,
        "stream": bool(stream),
        "options": {"temperature": 0, "num_predict": int(num_predict)},
    }
    if stream:
        chunks, ttft_s, elapsed = request_stream("/api/generate", body)
        if not chunks or not chunks[-1].get("done"):
            raise ValueError("Incomplete generation")
        reply = chunks[-1]
        text = "".join(c.get("response", "") for c in chunks if isinstance(c.get("response"), str))
        ttft_source = "stream" if ttft_s is not None else None
    else:
        start = time.perf_counter()
        reply = request("/api/generate", body)
        elapsed = time.perf_counter() - start
        if not reply.get("done") or not isinstance(reply.get("response"), str):
            raise ValueError("Incomplete generation")
        text = reply["response"]
        prompt_ns = _positive_int_or_zero(reply.get("prompt_eval_duration"))
        ttft_s = (prompt_ns / 1e9) if prompt_ns > 0 else None
        ttft_source = "prompt_eval" if ttft_s is not None else None

    # Ollama reports evaluation duration in nanoseconds. Exclude prompt and load time.
    count, duration = reply.get("eval_count"), reply.get("eval_duration")
    if type(count) is not int or type(duration) is not int or count <= 0 or duration <= 0:
        count, duration = 0, 0
    return {
        "response": text.strip(),
        "elapsed_s": elapsed,
        "ttft_s": ttft_s,
        "ttft_source": ttft_source,
        "eval_count": count,
        "eval_duration_ns": duration,
        "prompt_eval_duration_ns": _positive_int_or_zero(reply.get("prompt_eval_duration")),
        "load_duration_ns": _positive_int_or_zero(reply.get("load_duration")),
    }


def measure(model, prompt):
    sample = measure_sample(model, prompt)
    return (
        sample["response"],
        sample["elapsed_s"],
        sample["eval_count"],
        sample["eval_duration_ns"],
    )


def memory(tag):
    for model in request("/api/ps")["models"]:
        if model.get("name") == tag:
            size, vram = model.get("size"), model.get("size_vram")
            if type(size) is int and type(vram) is int and 0 <= vram <= size:
                return round((size - vram) / 2**20), round(vram / 2**20)
    return None, None


def read_peak_rss_mib(pid, proc_root=Path("/proc")):
    """Read kernel high-water RSS (VmHWM, falling back to VmRSS) in MiB for a Linux PID."""
    if pid is None:
        return None
    if type(pid) is not int or pid <= 0:
        raise ValueError("pid must be a positive integer")
    status_path = Path(proc_root) / str(pid) / "status"
    try:
        content = status_path.read_text(encoding="utf-8")
    except OSError:
        return None
    hwm_kb = rss_kb = None
    for line in content.splitlines():
        if line.startswith("VmHWM:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                hwm_kb = int(parts[1])
        elif line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                rss_kb = int(parts[1])
    chosen_kb = hwm_kb if hwm_kb is not None else rss_kb
    return round(chosen_kb / 1024) if chosen_kb is not None else None


def read_runner_peak_rss_mib():
    """Return this Python runner process's peak RSS in MiB."""
    max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
    return round(max_rss / divisor, 2)


def _summarize_categories(buckets):
    summary = {}
    for name in sorted(buckets):
        b = buckets[name]
        lat = summarize_latencies(b["durations"])
        cat_tps = round(b["tokens"] * 1e9 / b["eval_ns"], 2) if b["eval_ns"] else None
        cat_ttft = round(statistics.median(b["ttfts"]), 4) if b["ttfts"] else None
        summary[name] = {
            "passed": b["passed"],
            "total": len(b["durations"]),
            "accuracy": round(b["passed"] / len(b["durations"]), 4),
            "median_s": lat["median_s"],
            "p95_s": lat["p95_s"],
            "tokens_per_s": cat_tps,
            "ttft_s": cat_ttft,
        }
    return summary


def benchmark(tag, cases, repeat, *, stream=False, rss_pid=None, proc_root=Path("/proc")):
    """Benchmark a single Ollama tag across validated cases and repetitions."""
    warmup_predict = cases[0].get("num_predict", 64)
    measure_sample(tag, cases[0]["prompt"], stream=stream, num_predict=warmup_predict)

    durations = []
    ttfts = []
    ttft_source = None
    rss_values = []
    passed = tokens = evaluation_ns = measured = 0
    categories = {}
    has_explicit_categories = any("category" in case for case in cases)

    for case in cases:
        num_predict = case.get("num_predict", 64)
        cat = case.get("category", "uncategorized")
        for _ in range(repeat):
            sample = measure_sample(tag, case["prompt"], stream=stream, num_predict=num_predict)
            duration = sample["elapsed_s"]
            count = sample["eval_count"]
            nanos = sample["eval_duration_ns"]
            durations.append(duration)
            tokens += count
            evaluation_ns += nanos
            measured += nanos > 0
            if sample["ttft_s"] is not None:
                ttfts.append(sample["ttft_s"])
                ttft_source = sample["ttft_source"]
            ok, _ = grade_answer(sample["response"], case)
            passed += int(ok)

            if rss_pid is not None:
                rss = read_peak_rss_mib(rss_pid, proc_root=proc_root)
                if rss is not None:
                    rss_values.append(rss)

            bucket = categories.setdefault(
                cat, {"passed": 0, "durations": [], "tokens": 0, "eval_ns": 0, "ttfts": []}
            )
            bucket["passed"] += int(ok)
            bucket["durations"].append(duration)
            bucket["tokens"] += count
            bucket["eval_ns"] += nanos
            if sample["ttft_s"] is not None:
                bucket["ttfts"].append(sample["ttft_s"])

    cpu, gpu = memory(tag)
    lat = summarize_latencies(durations)
    row = {
        "model": tag,
        "passed": passed,
        "total": len(durations),
        "median_s": lat["median_s"],
        "p50_s": lat["p50_s"],
        "p95_s": lat["p95_s"],
        "p99_s": lat["p99_s"],
        "ttft_s": round(statistics.median(ttfts), 4) if ttfts else None,
        "ttft_p95_s": round(percentile(ttfts, 95), 4) if ttfts else None,
        "ttft_samples": len(ttfts),
        "ttft_source": ttft_source,
        "tokens_per_s": round(tokens * 1e9 / evaluation_ns, 2) if evaluation_ns else None,
        "throughput_samples": measured,
        "non_vram_mib": cpu,
        "vram_mib": gpu,
        "peak_rss_mib": max(rss_values) if rss_values else None,
        "rss_samples": len(rss_values),
        "runner_peak_rss_mib": read_runner_peak_rss_mib(),
    }
    if has_explicit_categories:
        row["categories"] = _summarize_categories(categories)
    return row


def format_json_summary(rows):
    """Return benchmark summary rows formatted as indented JSON."""
    return json.dumps({"results": rows}, indent=2) + "\n"


def format_markdown_summary(rows):
    """Return benchmark summary rows formatted as a Markdown table."""
    lines = [
        "| Model | Passed | Total | Accuracy | Median (s) | Tokens/s | VRAM (MiB) | Non-VRAM (MiB) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        total = row["total"]
        accuracy = f"{(row['passed'] / total) * 100:.1f}%" if total else "-"
        tps = f"{row['tokens_per_s']:.2f}" if row.get("tokens_per_s") is not None else "-"
        vram = str(row["vram_mib"]) if row.get("vram_mib") is not None else "-"
        non_vram = str(row["non_vram_mib"]) if row.get("non_vram_mib") is not None else "-"
        lines.append(
            f"| {row['model']} | {row['passed']} | {total} | {accuracy} "
            f"| {row['median_s']:.4f} | {tps} | {vram} | {non_vram} |"
        )

    has_extended = any(
        row.get(k) is not None for row in rows for k in ("p50_s", "p95_s", "p99_s", "ttft_s", "peak_rss_mib")
    )
    if has_extended:
        lines.extend([
            "",
            "### Extended Metrics",
            "",
            "| Model | p50 (s) | p95 (s) | p99 (s) | TTFT (s) | Peak RSS (MiB) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for row in rows:
            def _f(k):
                return f"{row[k]:.4f}" if row.get(k) is not None else "-"

            rss = str(row["peak_rss_mib"]) if row.get("peak_rss_mib") is not None else "-"
            lines.append(f"| {row['model']} | {_f('p50_s')} | {_f('p95_s')} | {_f('p99_s')} | {_f('ttft_s')} | {rss} |")

    categories = sorted({c for row in rows if isinstance(row.get("categories"), dict) for c in row["categories"]})
    if categories:
        lines.extend([
            "",
            "### Category Breakdown",
            "",
            "| Model | Category | Passed | Total | Accuracy | Median (s) |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ])
        for row in rows:
            cats = row.get("categories") or {}
            for cat in categories:
                stat = cats.get(cat)
                if not stat:
                    continue
                acc = f"{(stat['passed'] / stat['total']) * 100:.1f}%"
                med = f"{stat['median_s']:.4f}" if stat.get("median_s") is not None else "-"
                lines.append(f"| {row['model']} | {cat} | {stat['passed']} | {stat['total']} | {acc} | {med} |")

    return "\n".join(lines) + "\n"


def _run_compare(argv):
    parser = argparse.ArgumentParser(
        prog="bench.py compare",
        description="Compare candidate benchmark results against a baseline for CI regression gating.",
    )
    parser.add_argument("baseline", type=Path, help="Baseline JSONL or JSON summary file")
    parser.add_argument("candidate", type=Path, help="Candidate JSONL or JSON summary file")
    parser.add_argument("--max-accuracy-drop", type=float, default=0.0, help="Max allowed accuracy drop (0..1)")
    parser.add_argument("--max-latency-increase-pct", type=float, default=20.0, help="Max allowed median_s increase (%)")
    parser.add_argument("--max-p95-increase-pct", type=float, default=None, help="Max allowed p95_s increase (%)")
    parser.add_argument("--max-ttft-increase-pct", type=float, default=None, help="Max allowed ttft_s increase (%)")
    parser.add_argument("--min-tps-ratio", type=float, default=None, help="Min candidate/baseline tokens_per_s ratio")
    parser.add_argument("--max-vram-increase-mib", type=int, default=None, help="Max allowed VRAM increase (MiB)")
    parser.add_argument("--max-rss-increase-mib", type=int, default=None, help="Max allowed peak RSS increase (MiB)")
    parser.add_argument(
        "--max-category-accuracy-drop", type=float, default=None, help="Max allowed per-category accuracy drop (0..1)"
    )
    parser.add_argument("--fail-on-missing", action="store_true", help="Fail if any baseline model is missing")
    parser.add_argument("--match-single", action="store_true", help="Allow 1-to-1 comparison of differently named tags")
    parser.add_argument("--budget", type=int, default=None, help="Optional memory budget (MiB) for HTML report")
    parser.add_argument("--memory-axis", choices=("vram_mib", "peak_rss_mib"), default="vram_mib")
    parser.add_argument("--json-out", type=Path, help="Write JSON regression report to file")
    parser.add_argument("--md-out", type=Path, help="Write Markdown regression report to file")
    parser.add_argument("--html", type=Path, help="Write standalone HTML comparison dashboard to file")
    args = parser.parse_args(argv)
    try:
        baseline_rows = load_results(args.baseline)
        candidate_rows = load_results(args.candidate)
        result = compare_runs(
            baseline_rows,
            candidate_rows,
            max_accuracy_drop=args.max_accuracy_drop,
            max_latency_increase_pct=args.max_latency_increase_pct,
            max_p95_increase_pct=args.max_p95_increase_pct,
            max_ttft_increase_pct=args.max_ttft_increase_pct,
            min_tps_ratio=args.min_tps_ratio,
            max_vram_increase_mib=args.max_vram_increase_mib,
            max_rss_increase_mib=args.max_rss_increase_mib,
            max_category_accuracy_drop=args.max_category_accuracy_drop,
            fail_on_missing=args.fail_on_missing,
            match_single=args.match_single,
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    md = format_compare_markdown(result)
    print(md, end="")
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        args.md_out.write_text(md, encoding="utf-8")
    if args.html:
        args.html.write_text(
            format_html_report(
                candidate_rows,
                title="Local AI Benchmark — Regression Gate",
                budget=args.budget,
                memory_field=args.memory_axis,
                comparison=result,
            ),
            encoding="utf-8",
        )
    if not result["passed"]:
        raise SystemExit(1)


def _run_report(argv):
    parser = argparse.ArgumentParser(
        prog="bench.py report",
        description="Generate standalone HTML/SVG Pareto-frontier and Markdown reports from results.",
    )
    parser.add_argument("input", type=Path, help="JSONL or JSON summary file")
    parser.add_argument("--budget", type=int, default=None, help="Optional memory budget (MiB)")
    parser.add_argument("--memory-axis", choices=("vram_mib", "peak_rss_mib"), default="vram_mib")
    parser.add_argument("--title", default="Local AI Benchmark — Pareto Frontier")
    parser.add_argument("--html", type=Path, help="Write standalone HTML dashboard to file")
    parser.add_argument("--md-out", type=Path, help="Write Markdown summary table to file")
    parser.add_argument("--json-out", type=Path, help="Write JSON summary (with Pareto data) to file")
    args = parser.parse_args(argv)
    try:
        rows = load_results(args.input)
        pareto = compute_pareto(rows, budget=args.budget, memory_field=args.memory_axis)
        if args.html:
            args.html.write_text(
                format_html_report(
                    rows,
                    title=args.title,
                    budget=args.budget,
                    memory_field=args.memory_axis,
                ),
                encoding="utf-8",
            )
        if args.md_out:
            args.md_out.write_text(format_markdown_summary(rows), encoding="utf-8")
        if args.json_out:
            args.json_out.write_text(
                json.dumps({"results": rows, "pareto": pareto}, indent=2) + "\n",
                encoding="utf-8",
            )
        if not (args.html or args.md_out or args.json_out):
            print(json.dumps({"results": rows, "pareto": pareto}, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


def main(argv=None):
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv and raw_argv[0] == "compare":
        _run_compare(raw_argv[1:])
        return
    if raw_argv and raw_argv[0] == "report":
        _run_report(raw_argv[1:])
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("cases.jsonl"))
    parser.add_argument("--repeat", type=int, default=3, choices=range(1, 21))
    parser.add_argument("--stream", action="store_true", help="Stream tokens to measure client-side TTFT")
    parser.add_argument("--rss-pid", type=int, default=None, help="Sample peak RSS (MiB) from /proc/<pid>/status")
    parser.add_argument("--budget", type=int, default=None, help="Optional memory budget (MiB) for HTML dashboard")
    parser.add_argument("--memory-axis", choices=("vram_mib", "peak_rss_mib"), default="vram_mib")
    parser.add_argument("--json-out", type=Path, help="Write JSON summary to file")
    parser.add_argument("--md-out", type=Path, help="Write Markdown summary table to file")
    parser.add_argument("--html", type=Path, help="Write standalone HTML Pareto-frontier dashboard to file")
    args = parser.parse_args(raw_argv)
    try:
        cases = load_cases(args.cases)
        rows = []
        for tag in args.tags:
            if args.stream or args.rss_pid is not None:
                row = benchmark(tag, cases, args.repeat, stream=args.stream, rss_pid=args.rss_pid)
            else:
                row = benchmark(tag, cases, args.repeat)
            rows.append(row)
            print(json.dumps(row), flush=True)
        if args.json_out:
            args.json_out.write_text(format_json_summary(rows), encoding="utf-8")
        if args.md_out:
            args.md_out.write_text(format_markdown_summary(rows), encoding="utf-8")
        if args.html:
            args.html.write_text(
                format_html_report(rows, budget=args.budget, memory_field=args.memory_axis),
                encoding="utf-8",
            )
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
