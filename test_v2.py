"""Comprehensive v2.0.0 tests for grading, metrics, regression gate, and HTML dashboard."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import bench
from grading import (
    extract_number,
    grade_answer,
    load_cases,
    parse_json_answer,
    validate_case,
    validate_json_schema,
)
from report import (
    compare_runs,
    compute_pareto,
    compute_pareto_2d,
    format_compare_markdown,
    format_html_report,
    load_results,
    percentile,
    summarize_latencies,
)


class GradingTests(unittest.TestCase):
    def test_exact_mode(self):
        case = {"prompt": "Capital?", "expected": "Ankara"}
        self.assertTrue(grade_answer("  Ankara \n", case)[0])
        self.assertFalse(grade_answer("ankara", case)[0])
        ci_case = {"prompt": "Capital?", "expected": "Ankara", "case_sensitive": False}
        self.assertTrue(grade_answer("ankara", ci_case)[0])

    def test_contains_mode(self):
        single = {"match": "contains", "prompt": "p", "expected": "quick", "case_sensitive": False}
        self.assertTrue(grade_answer("The QUICK brown fox", single)[0])
        self.assertFalse(grade_answer("slow fox", single)[0])
        multi = {"match": "contains", "prompt": "p", "expected": ["def ", "[::-1]"]}
        self.assertTrue(grade_answer("def rev(s): return s[::-1]", multi)[0])
        self.assertFalse(grade_answer("def rev(s): return s", multi)[0])

    def test_regex_mode(self):
        case = {"match": "regex", "prompt": "p", "expected": r"\byes\b", "flags": "i"}
        self.assertTrue(grade_answer("Answer: YES.", case)[0])
        self.assertFalse(grade_answer("yesterday", case)[0])
        full = {"match": "regex", "prompt": "p", "expected": r"\d{4}", "fullmatch": True}
        self.assertTrue(grade_answer(" 2026 ", full)[0])
        self.assertFalse(grade_answer("Year 2026", full)[0])

    def test_numeric_tolerance_mode(self):
        case = {"match": "numeric_tolerance", "prompt": "p", "expected": 3.1416, "tolerance": 0.001}
        self.assertTrue(grade_answer("3.14159", case)[0])
        self.assertTrue(grade_answer("The value is approximately 3.142.", case)[0])
        self.assertFalse(grade_answer("3.20", case)[0])
        self.assertFalse(grade_answer("no number here", case)[0])
        self.assertIsNone(extract_number("NaN"))
        self.assertIsNone(extract_number("inf"))
        rel_case = {"match": "numeric_tolerance", "prompt": "p", "expected": 1000, "tolerance": 0, "rel_tol": 0.01}
        self.assertTrue(grade_answer("1009", rel_case)[0])
        self.assertFalse(grade_answer("1020", rel_case)[0])

    def test_json_schema_validator_and_code_fence(self):
        schema = {
            "type": "object",
            "required": ["name", "age", "score", "tags", "active"],
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string", "minLength": 2, "maxLength": 10, "pattern": "^[A-Z]"},
                "age": {"type": "integer", "minimum": 0, "exclusiveMaximum": 150},
                "score": {"type": "number", "exclusiveMinimum": 0, "maximum": 100},
                "tags": {"type": "array", "minItems": 1, "maxItems": 3, "uniqueItems": True, "items": {"type": "string"}},
                "active": {"type": "boolean", "const": True},
            },
        }
        good = '```json\n{"name":"Ada","age":36,"score":99.5,"tags":["ml","rust"],"active":true}\n```'
        case = {"match": "json_schema", "prompt": "p", "schema": schema}
        self.assertTrue(grade_answer(good, case)[0])
        no_fence = {"match": "json_schema", "prompt": "p", "schema": schema, "allow_code_fence": False}
        self.assertFalse(grade_answer(good, no_fence)[0])

        # Booleans must NOT pass as integer or number.
        self.assertTrue(validate_json_schema(True, {"type": "integer"}))
        self.assertTrue(validate_json_schema(False, {"type": "number"}))
        # Unique items and enum must distinguish bool from int.
        self.assertEqual(validate_json_schema([1, True], {"type": "array", "uniqueItems": True}), [])
        self.assertTrue(validate_json_schema(1, {"enum": [True]}))
        # Non-finite JSON constants must fail.
        with self.assertRaises(ValueError):
            parse_json_answer('{"x": NaN}')
        # Combinators.
        combo = {
            "allOf": [{"type": "object"}],
            "anyOf": [{"required": ["a"]}, {"required": ["b"]}],
            "oneOf": [{"required": ["a"]}, {"required": ["c"]}],
            "not": {"required": ["forbidden"]},
        }
        self.assertEqual(validate_json_schema({"a": 1}, combo), [])
        self.assertTrue(validate_json_schema({"a": 1, "c": 2}, combo))
        self.assertTrue(validate_json_schema({"a": 1, "forbidden": 1}, combo))

    def test_validate_case_rejections(self):
        invalid_cases = [
            "not a dict",
            {"prompt": "  ", "expected": "x"},
            {"prompt": "p", "match": "unknown", "expected": "x"},
            {"prompt": "p", "match": "regex", "expected": "[unclosed"},
            {"prompt": "p", "match": "numeric_tolerance", "expected": 1, "tolerance": -0.1},
            {"prompt": "p", "match": "json_schema", "schema": "not-obj"},
            {"prompt": "p", "expected": "x", "tags": ["ok", ""]},
            {"prompt": "p", "expected": "x", "num_predict": True},
        ]
        for bad in invalid_cases:
            with self.assertRaises(ValueError, msg=f"expected failure for {bad!r}"):
                validate_case(bad)

    def test_extended_cases_file_loads_and_grades(self):
        path = Path(__file__).with_name("cases_extended.jsonl")
        cases = load_cases(path)
        self.assertGreaterEqual(len(cases), 20)
        categories = {c["category"] for c in cases}
        self.assertEqual(categories, {"math", "reasoning", "coding", "json", "turkish"})
        by_id = {c["id"]: c for c in cases}
        self.assertTrue(grade_answer("1.4142", by_id["math-en-sqrt"])[0])
        self.assertTrue(grade_answer("36.0", by_id["math-tr-percent"])[0])
        self.assertTrue(grade_answer("Berk", by_id["reason-tr-order"])[0])
        self.assertTrue(grade_answer("Yes, all Bloops are Lazzies.", by_id["reason-en-syllogism"])[0])
        self.assertTrue(grade_answer("def reverse_str(s): return s[::-1]", by_id["code-en-reverse"])[0])
        self.assertTrue(grade_answer("nums.iter().sum::<i32>()", by_id["code-en-rust-sum"])[0])
        self.assertTrue(grade_answer("SELECT COUNT(*) FROM users WHERE active = true;", by_id["code-tr-sql"])[0])
        self.assertTrue(
            grade_answer('{"name":"Ada","age":36,"skills":["math"]}', by_id["json-en-profile"])[0]
        )
        self.assertTrue(
            grade_answer(
                '{"sehir":"İstanbul","plaka":34,"bolge":"Marmara","buyuksehir":true}',
                by_id["json-tr-city"],
            )[0]
        )
        self.assertFalse(
            grade_answer('{"sehir":"Ankara","plaka":34,"bolge":"Marmara","buyuksehir":true}', by_id["json-tr-city"])[0]
        )
        self.assertTrue(grade_answer("[1, 2, 3]", by_id["json-en-array"])[0])
        self.assertFalse(grade_answer("[1, 1, 2]", by_id["json-en-array"])[0])
        self.assertTrue(grade_answer("Local models are fast.", by_id["tr-translate-en"])[0])
        self.assertTrue(grade_answer("İtibarını ve değerini kaybetmek.", by_id["tr-idiom"])[0])


class MetricsTests(unittest.TestCase):
    def test_percentiles_and_latency_summary(self):
        self.assertIsNone(percentile([], 95))
        self.assertEqual(percentile([2.5], 99), 2.5)
        self.assertAlmostEqual(percentile([1, 2, 3, 4], 50), 2.5)
        self.assertAlmostEqual(percentile([1, 2, 3, 4], 0), 1.0)
        self.assertAlmostEqual(percentile([1, 2, 3, 4], 100), 4.0)
        with self.assertRaises(ValueError):
            percentile([1, 2], 120)
        lat = summarize_latencies([0.1, 0.2, 0.3, 0.4, 1.0])
        self.assertEqual(lat["median_s"], 0.3)
        self.assertEqual(lat["p50_s"], 0.3)
        self.assertGreaterEqual(lat["p99_s"], lat["p95_s"])

    def test_read_peak_rss_mib(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp)
            p1 = proc_root / "123"
            p1.mkdir()
            (p1 / "status").write_text("Name:\tollama\nVmHWM:\t204800 kB\nVmRSS:\t102400 kB\n", encoding="utf-8")
            self.assertEqual(bench.read_peak_rss_mib(123, proc_root=proc_root), 200)

            p2 = proc_root / "456"
            p2.mkdir()
            (p2 / "status").write_text("Name:\tollama\nVmRSS:\t51200 kB\n", encoding="utf-8")
            self.assertEqual(bench.read_peak_rss_mib(456, proc_root=proc_root), 50)
            self.assertIsNone(bench.read_peak_rss_mib(999, proc_root=proc_root))
            with self.assertRaises(ValueError):
                bench.read_peak_rss_mib(0, proc_root=proc_root)

    @patch("bench.request_stream")
    @patch("bench.request")
    def test_streaming_ttft_and_category_breakdown(self, mock_request, mock_stream):
        mock_stream.side_effect = [
            ([{"response": "warm", "done": True}], 0.05, 0.2),
            (
                [{"response": "6", "done": False}, {"response": "8", "done": True, "eval_count": 2, "eval_duration": 100_000_000}],
                0.04,
                0.15,
            ),
            (
                [{"response": "ok", "done": True, "eval_count": 4, "eval_duration": 200_000_000}],
                0.08,
                0.25,
            ),
        ]
        mock_request.return_value = {"models": [{"name": "m", "size": 4 << 20, "size_vram": 2 << 20}]}
        cases = [
            {"category": "math", "prompt": "17*4", "expected": "68"},
            {"category": "text", "prompt": "say ok", "expected": "ok"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "42"
            p.mkdir()
            (p / "status").write_text("VmHWM:\t102400 kB\n", encoding="utf-8")
            row = bench.benchmark("m", cases, 1, stream=True, rss_pid=42, proc_root=Path(tmp))
        self.assertEqual(row["passed"], 2)
        self.assertEqual(row["ttft_source"], "stream")
        self.assertEqual(row["ttft_samples"], 2)
        self.assertAlmostEqual(row["ttft_s"], 0.06, places=4)
        self.assertEqual(row["peak_rss_mib"], 100)
        self.assertEqual(row["rss_samples"], 2)
        self.assertEqual(set(row["categories"].keys()), {"math", "text"})
        md = bench.format_markdown_summary([row])
        self.assertIn("### Extended Metrics", md)
        self.assertIn("### Category Breakdown", md)

    @patch("bench.request")
    def test_non_streaming_prompt_eval_ttft(self, mock_request):
        mock_request.side_effect = [
            {"response": "w", "done": True},
            {"response": "4", "done": True, "eval_count": 2, "eval_duration": 100_000_000, "prompt_eval_duration": 50_000_000},
            {"models": []},
        ]
        row = bench.benchmark("m", [{"prompt": "2+2", "expected": "4"}], 1)
        self.assertEqual(row["ttft_source"], "prompt_eval")
        self.assertAlmostEqual(row["ttft_s"], 0.05, places=4)


class CompareAndReportTests(unittest.TestCase):
    def test_compare_runs_thresholds_and_epsilon(self):
        base = [
            {
                "model": "m1",
                "passed": 8,
                "total": 10,
                "median_s": 1.0,
                "p95_s": 1.2,
                "ttft_s": 0.1,
                "tokens_per_s": 40.0,
                "vram_mib": 2000,
                "peak_rss_mib": 1000,
                "categories": {"math": {"passed": 4, "total": 5}},
            }
        ]
        # Exact 2pp drop (0.80 -> 0.78) must pass when max_accuracy_drop=0.02 despite float rounding.
        boundary = [{**base[0], "passed": 78, "total": 100, "median_s": 1.15}]
        res_ok = compare_runs(base, boundary, max_accuracy_drop=0.02, max_latency_increase_pct=15.0)
        self.assertTrue(res_ok["passed"])

        # Trigger every regression condition at once.
        regressed = [
            {
                "model": "m1",
                "passed": 6,
                "total": 10,
                "median_s": 1.5,
                "p95_s": 2.0,
                "ttft_s": 0.25,
                "tokens_per_s": 20.0,
                "vram_mib": 2600,
                "peak_rss_mib": 1500,
                "categories": {"math": {"passed": 2, "total": 5}},
            }
        ]
        res_bad = compare_runs(
            base,
            regressed,
            max_accuracy_drop=0.05,
            max_latency_increase_pct=10.0,
            max_p95_increase_pct=20.0,
            max_ttft_increase_pct=20.0,
            min_tps_ratio=0.8,
            max_vram_increase_mib=200,
            max_rss_increase_mib=200,
            max_category_accuracy_drop=0.1,
        )
        self.assertFalse(res_bad["passed"])
        self.assertEqual(len(res_bad["comparisons"][0]["failures"]), 8)
        md = format_compare_markdown(res_bad)
        self.assertIn("Regression Gate: FAIL", md)

        # Zero-latency baseline handles positive candidate without Infinity in JSON.
        zero_base = [{"model": "m1", "passed": 1, "total": 1, "median_s": 0.0}]
        pos_cand = [{"model": "m1", "passed": 1, "total": 1, "median_s": 0.2}]
        zero_res = compare_runs(zero_base, pos_cand, max_latency_increase_pct=10.0)
        self.assertFalse(zero_res["passed"])
        self.assertIsNone(zero_res["comparisons"][0]["deltas"]["median_s_pct"])
        json.dumps(zero_res, allow_nan=False)

    def test_compare_cli_exit_codes_and_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            base_f = t / "base.json"
            cand_ok_f = t / "cand_ok.jsonl"
            cand_bad_f = t / "cand_bad.jsonl"
            html_out = t / "compare.html"
            json_out = t / "compare.json"

            base_f.write_text(
                json.dumps({"results": [{"model": "a", "passed": 9, "total": 10, "median_s": 1.0, "vram_mib": 1000}]}),
                encoding="utf-8",
            )
            cand_ok_f.write_text(
                json.dumps({"model": "a", "passed": 9, "total": 10, "median_s": 1.05, "vram_mib": 1000}) + "\n",
                encoding="utf-8",
            )
            cand_bad_f.write_text(
                json.dumps({"model": "a", "passed": 5, "total": 10, "median_s": 2.0, "vram_mib": 1000}) + "\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                bench.main(["compare", str(base_f), str(cand_ok_f), "--html", str(html_out)])
            self.assertIn("PASS", buf.getvalue())
            self.assertIn("Regression Gate", html_out.read_text(encoding="utf-8"))

            buf = io.StringIO()
            with redirect_stdout(buf):
                with self.assertRaises(SystemExit) as ctx:
                    bench.main(["compare", str(base_f), str(cand_bad_f), "--json-out", str(json_out)])
            self.assertEqual(ctx.exception.code, 1)
            self.assertFalse(json.loads(json_out.read_text(encoding="utf-8"))["passed"])

            # Missing model with --fail-on-missing exits 1.
            renamed = t / "renamed.jsonl"
            renamed.write_text(json.dumps({"model": "b", "passed": 9, "total": 10, "median_s": 1.0}) + "\n", encoding="utf-8")
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    bench.main(["compare", str(base_f), str(renamed), "--fail-on-missing"])
            self.assertEqual(ctx.exception.code, 2)

            # --match-single allows comparing renamed 1-row runs.
            with redirect_stdout(io.StringIO()):
                bench.main(["compare", str(base_f), str(renamed), "--match-single"])

    def test_html_report_xss_safety_and_edge_cases(self):
        rows = [
            {
                "model": '<script>alert("xss")</script>\u2028',
                "passed": 3,
                "total": 4,
                "median_s": 0.5,
                "p95_s": 0.8,
                "ttft_s": 0.1,
                "tokens_per_s": 30.0,
                "vram_mib": None,
                "peak_rss_mib": 1200,
                "categories": {'"><img src=x onerror=alert(1)>': {"passed": 3, "total": 4}},
            }
        ]
        doc = format_html_report(rows, budget=2048, memory_field="peak_rss_mib")
        self.assertIn("Content-Security-Policy", doc)
        self.assertNotIn('<script>alert("xss")</script>', doc)
        self.assertNotIn('<img src=x onerror=alert(1)>', doc)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", doc)
        self.assertIn("\\u003cscript\\u003e", doc)
        self.assertIn("\\u2028", doc)
        self.assertIn("Budget 2048 MiB", doc)

        # No memory data produces clean empty-state SVG without NaN.
        no_mem = [{"model": "cpu", "passed": 1, "total": 2, "median_s": 0.0, "vram_mib": None}]
        doc2 = format_html_report(no_mem)
        self.assertIn("No data for VRAM (MiB)", doc2)
        self.assertNotIn("NaN", doc2.split("<script>")[0])

    def test_pareto_and_report_subcommand(self):
        example = Path(__file__).with_name("example.jsonl")
        rows = load_results(example)
        pareto = compute_pareto(rows, budget=6144)
        self.assertEqual([c["model"] for c in pareto["choices"]], ["quick"])
        self.assertEqual(len(compute_pareto_2d(rows, "median_s")), 2)
        with self.assertRaises(ValueError):
            compute_pareto(rows, budget=-1)

        with tempfile.TemporaryDirectory() as tmp:
            html_out = Path(tmp) / "dashboard.html"
            md_out = Path(tmp) / "summary.md"
            bench.main(["report", str(example), "--budget", "6144", "--html", str(html_out), "--md-out", str(md_out)])
            self.assertIn("quick", html_out.read_text(encoding="utf-8"))
            self.assertIn("| quick |", md_out.read_text(encoding="utf-8"))
