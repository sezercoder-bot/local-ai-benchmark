import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from bench import (
    benchmark,
    format_json_summary,
    format_markdown_summary,
    main,
    measure,
)

CASES = [{"prompt": "Two times two?", "expected": "4"}]


def result(answer, count, nanos):
    return dict(response=answer, done=True, eval_count=count, eval_duration=nanos)


class BenchmarkTests(unittest.TestCase):
    @patch("bench.request")
    def test_weighted_speed_excludes_warmup(self, request):
        request.side_effect = [
            result("warmup", 1000, 1),
            result("4\n", 10, 1_000_000_000),
            result("5", 60, 3_000_000_000),
            {"models": [{"name": "demo", "size": 8 << 20, "size_vram": 3 << 20}]},
        ]
        row = benchmark("demo", CASES, 2)
        self.assertEqual((row["passed"], row["total"]), (1, 2))
        self.assertEqual((row["throughput_samples"], row["tokens_per_s"]), (2, 17.5))
        self.assertEqual((row["non_vram_mib"], row["vram_mib"]), (5, 3))

    @patch("bench.request")
    def test_incomplete_metrics_are_not_zero_speed(self, request):
        request.side_effect = [result("4", 2, 0)] * 2 + [{"models": []}]
        row = benchmark("demo", CASES, 1)
        self.assertIsNone(row["tokens_per_s"])
        self.assertEqual(row["throughput_samples"], 0)
        self.assertIsNone(row["vram_mib"])

    @patch("bench.request", return_value={"done": False})
    def test_partial_response_is_rejected(self, request):
        with self.assertRaises(ValueError):
            measure("demo", "example")

    def test_format_json_and_markdown_summary(self):
        rows = [
            {
                "model": "fast:latest",
                "passed": 3,
                "total": 4,
                "median_s": 0.5123,
                "tokens_per_s": 42.5,
                "throughput_samples": 4,
                "non_vram_mib": 120,
                "vram_mib": 1024,
            },
            {
                "model": "missing-mem:latest",
                "passed": 0,
                "total": 2,
                "median_s": 1.25,
                "tokens_per_s": None,
                "throughput_samples": 0,
                "non_vram_mib": None,
                "vram_mib": None,
            },
        ]
        parsed = json.loads(format_json_summary(rows))
        self.assertEqual(parsed, {"results": rows})

        md = format_markdown_summary(rows)
        self.assertIn("| Model | Passed | Total | Accuracy | Median (s) | Tokens/s | VRAM (MiB) | Non-VRAM (MiB) |", md)
        self.assertIn("| fast:latest | 3 | 4 | 75.0% | 0.5123 | 42.50 | 1024 | 120 |", md)
        self.assertIn("| missing-mem:latest | 0 | 2 | 0.0% | 1.2500 | - | - | - |", md)

    @patch("bench.benchmark")
    def test_main_writes_json_and_markdown_exports(self, mock_benchmark):
        mock_benchmark.return_value = {
            "model": "demo:latest",
            "passed": 2,
            "total": 2,
            "median_s": 0.25,
            "tokens_per_s": 30.0,
            "throughput_samples": 2,
            "non_vram_mib": 64,
            "vram_mib": 512,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cases_file = tmp_path / "cases.jsonl"
            cases_file.write_text('{"prompt":"2+2","expected":"4"}\n', encoding="utf-8")
            json_out = tmp_path / "summary.json"
            md_out = tmp_path / "summary.md"

            buf = io.StringIO()
            with redirect_stdout(buf):
                main([
                    "demo:latest",
                    "--cases", str(cases_file),
                    "--repeat", "1",
                    "--json-out", str(json_out),
                    "--md-out", str(md_out),
                ])

            self.assertEqual(json.loads(buf.getvalue().strip())["model"], "demo:latest")
            self.assertEqual(json.loads(json_out.read_text(encoding="utf-8"))["results"][0]["passed"], 2)
            self.assertIn("| demo:latest | 2 | 2 | 100.0% |", md_out.read_text(encoding="utf-8"))
