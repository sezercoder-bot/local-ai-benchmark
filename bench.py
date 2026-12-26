"""Compare Ollama tags against exact-answer cases and record timing and memory samples."""
import argparse
import json
import statistics
import time
from pathlib import Path
from urllib.request import Request, urlopen

SERVER = "http://127.0.0.1:11434"


def request(path, body=None):
    data = json.dumps(body).encode() if body else None
    req = Request(SERVER + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=180) as response:
        result = json.load(response)
    if not isinstance(result, dict) or result.get("error"):
        raise ValueError("Unexpected server response")
    return result


def measure(model, prompt):
    start = time.perf_counter()
    reply = request("/api/generate", {"model": model, "prompt": prompt, "stream": False,
                    "options": {"temperature": 0, "num_predict": 64}})
    elapsed = time.perf_counter() - start
    if not reply.get("done") or not isinstance(reply.get("response"), str):
        raise ValueError("Incomplete generation")
    # Ollama reports evaluation duration in nanoseconds. Exclude prompt and load time.
    count, duration = reply.get("eval_count"), reply.get("eval_duration")
    if type(count) is not int or type(duration) is not int or count <= 0 or duration <= 0:
        count, duration = 0, 0
    return reply["response"].strip(), elapsed, count, duration


def memory(tag):
    for model in request("/api/ps")["models"]:
        if model.get("name") == tag:
            size, vram = model.get("size"), model.get("size_vram")
            if type(size) is int and type(vram) is int and 0 <= vram <= size:
                return round((size - vram) / 2**20), round(vram / 2**20)
    return None, None


def benchmark(tag, cases, repeat):
    measure(tag, cases[0]["prompt"])
    durations = []
    passed = tokens = evaluation_ns = measured = 0
    for case in cases:
        for _ in range(repeat):
            answer, duration, count, nanos = measure(tag, case["prompt"])
            durations.append(duration)
            tokens += count
            evaluation_ns += nanos
            measured += nanos > 0
            passed += answer == case["expected"].strip()
    cpu, gpu = memory(tag)
    return dict(model=tag, passed=passed, total=len(durations),
                median_s=round(statistics.median(durations), 4),
                tokens_per_s=round(tokens * 1e9 / evaluation_ns, 2) if evaluation_ns else None,
                throughput_samples=measured,
                non_vram_mib=cpu, vram_mib=gpu)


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
        tps = f"{row['tokens_per_s']:.2f}" if row["tokens_per_s"] is not None else "-"
        vram = str(row["vram_mib"]) if row["vram_mib"] is not None else "-"
        non_vram = str(row["non_vram_mib"]) if row["non_vram_mib"] is not None else "-"
        lines.append(
            f"| {row['model']} | {row['passed']} | {total} | {accuracy} "
            f"| {row['median_s']:.4f} | {tps} | {vram} | {non_vram} |"
        )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="+")
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("cases.jsonl"))
    parser.add_argument("--repeat", type=int, default=3, choices=range(1, 21))
    parser.add_argument("--json-out", type=Path, help="Write JSON summary to file")
    parser.add_argument("--md-out", type=Path, help="Write Markdown summary table to file")
    args = parser.parse_args(argv)
    try:
        cases = [json.loads(line) for line in args.cases.read_text(encoding="utf-8-sig").splitlines()
                 if line.strip()]
        if not cases or any(not isinstance(case, dict) or case.get("match", "exact") != "exact"
                            or any(not isinstance(case.get(k), str) or not case[k].strip()
                                   for k in ("prompt", "expected")) for case in cases):
            parser.error("Use nonempty exact-match cases with prompt and expected strings")
        rows = []
        for tag in args.tags:
            row = benchmark(tag, cases, args.repeat)
            rows.append(row)
            print(json.dumps(row), flush=True)
        if args.json_out:
            args.json_out.write_text(format_json_summary(rows), encoding="utf-8")
        if args.md_out:
            args.md_out.write_text(format_markdown_summary(rows), encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
