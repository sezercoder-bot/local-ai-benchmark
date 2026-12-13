import unittest
from unittest.mock import patch

from bench import benchmark, measure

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
