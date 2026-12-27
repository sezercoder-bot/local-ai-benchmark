# Changelog

All notable changes to `local-ai-benchmark` are documented in this file.

## [2.0.0] - 2026-12-27

### Added
- **Multi-mode grading engine (`grading.py`)**: `exact` (default, backward-compatible), `contains` (string or list of required substrings), `regex` (with flags and `fullmatch`), `numeric_tolerance` (`tolerance` + `rel_tol`), and `json_schema` (stdlib minimal validator supporting `type`, `properties`, `required`, `additionalProperties`, `items`, `minItems`/`maxItems`/`uniqueItems`, `enum`, `const`, numeric bounds, string length/pattern, and `allOf`/`anyOf`/`oneOf`/`not`, with optional markdown code-fence stripping and non-finite constant rejection).
- **Extended bilingual benchmark suite (`cases_extended.jsonl`)**: 22 EN/TR cases with `id`, `category`, `tags`, and per-case `num_predict` across `math`, `reasoning`, `coding`, `json`, and `turkish`.
- **Rich metrics & statistics (`bench.py`, `report.py`)**: `p50_s`, `p95_s`, `p99_s`, `ttft_s`/`ttft_p95_s` (client-side streaming TTFT via `--stream`, or server-reported `prompt_eval_duration` prefill latency in non-streaming mode), `peak_rss_mib` sampling via Linux `/proc/<pid>/status` (`--rss-pid`), `runner_peak_rss_mib`, and per-category accuracy/latency breakdowns.
- **CI regression gate (`bench.py compare`, `bench-rank --compare`)**: compares baseline vs candidate JSONL or JSON summary files with configurable thresholds (`--max-accuracy-drop`, `--max-latency-increase-pct`, `--max-p95-increase-pct`, `--max-ttft-increase-pct`, `--min-tps-ratio`, `--max-vram-increase-mib`, `--max-rss-increase-mib`, `--max-category-accuracy-drop`, `--fail-on-missing`, `--match-single`). Exits `0` on pass, `1` on regression, `2` on usage/input error.
- **Standalone XSS-safe HTML/SVG Pareto-frontier dashboard (`--html`)**: self-contained offline HTML reports with strict CSP, static + interactive SVG scatter/step-frontier plots, sortable/filterable results table, category bars, and regression diff view in Python (`bench.py`, `bench.py report`, `bench.py compare`), Node (`frontier.mjs --html`), and Rust (`bench-rank --html`).
- **Rust `bench-rank` v2.0.0 parity (`src/main.rs`, `src/html.rs`)**: zero new external crates (`serde_json` only), parses optional v2 metrics and categories, accepts JSON summary exports, adds `--max-rss`, `--max-latency`, `--min-tps`, `--category`, `--sort`, `--memory-axis`, `--frontier`, `--extended`, `--format tsv|json|markdown`, `--compare`, and `--html`.
- **Node `frontier.mjs` v2.0.0 upgrades**: validates v2 metrics, parses JSON summary exports, supports `--metric vram|rss`, exports `parseResults`, `pareto2d`, and `renderHtmlReport`, and adds `--html` CLI output.

### Changed
- Kept existing CLI invocations, `cases.jsonl`, `example.jsonl`, `bench.py` public functions, `frontier(text, budget)` API, and default Rust TSV output 100% backward-compatible.
- Updated bilingual TR/EN documentation in `README.md`.

## [0.1.0] - 2026-12-27

### Added
- Initial Python Ollama runner (`bench.py`), exact-match fixture (`cases.jsonl`), JSON/Markdown exports, Rust `bench-rank`, Node `frontier.mjs`, unit tests, and GitHub Actions CI.
