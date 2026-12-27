# Local AI Benchmark (v2.0.0)

[MIT License](LICENSE) · [Changelog](CHANGELOG.md) · Türkçe / English

Ollama’da kurulu tam etiketleri `ollama list` ile seç. Python 3.10+ ile her model için bir ısınma istemi ve ardından soru başına tekrarlı ölçüm yapılır. Varsayılan [cases.jsonl](cases.jsonl) üç soruyla 100% geriye uyumlu çalışır; zengin EN/TR değerlendirme paketi için [cases_extended.jsonl](cases_extended.jsonl) kullanılabilir.

Use full locally installed tags. The Python runner executes one warm-up call per model, scores responses across configurable grading modes, and records latency percentiles, TTFT, token throughput, memory samples, and category breakdowns. Zero third-party dependencies are used across Python (stdlib only), Node (built-ins only), and Rust (`serde_json` only).

```sh
python3 bench.py MODEL_A MODEL_B --repeat 3
python3 bench.py MODEL_A MODEL_B --cases cases_extended.jsonl --repeat 3 --stream \
  --json-out summary.json --md-out summary.md --html dashboard.html
```

## Puanlama modları / Grading modes

Varsayılan mod `exact` şeklindedir. [cases_extended.jsonl](cases_extended.jsonl) dosyası `math`, `reasoning`, `coding`, `json` ve `turkish` kategorilerinde 22 adet EN/TR soru içerir ve `category`, `tags`, `id` ve soru bazlı `num_predict` alanlarını destekler.

Supported `match` modes in [grading.py](grading.py):
- `exact` (default): trimmed equality (optional `case_sensitive: false`).
- `contains`: single string or list of required substrings (all must match).
- `regex`: compiled regex pattern with optional `flags` (`i`, `m`, `s`, `a`) and `fullmatch`.
- `numeric_tolerance`: finite numeric extraction checked with `tolerance` (abs) and optional `rel_tol`.
- `json_schema`: stdlib JSON Schema validator (`type`, `properties`, `required`, `additionalProperties`, `items`, `minItems`/`maxItems`/`uniqueItems`, `enum`, `const`, numeric bounds, string length/`pattern`, `allOf`/`anyOf`/`oneOf`/`not`), stripping optional markdown code fences by default.

## Metrikler ve bellek / Rich metrics & memory

- `tokens_per_s`: toplam üretilen token sayısını geçerli `eval_duration` süresine böler (ısınma turu hariç).
- `median_s`, `p50_s`, `p95_s`, `p99_s`: doğrusal interpolasyonlu gecikme yüzdelikleri.
- `ttft_s` / `ttft_p95_s`: `--stream` ile istemci tarafında ölçülen gerçek ilk token süresi (`ttft_source: "stream"`); akış kapalıyken Ollama `prompt_eval_duration` döndürürse önişleme süresi (`ttft_source: "prompt_eval"`).
- `vram_mib` / `non_vram_mib`: `/api/ps` üzerinden son yanıttan sonra örneklenen model belleği.
- `peak_rss_mib`: `--rss-pid PID` verildiğinde Linux `/proc/<pid>/status` dosyasından `VmHWM` (yoksa `VmRSS`) tepe değeri; `runner_peak_rss_mib` ise Python istemcisinin kendi tepe RSS değeridir.
- `categories`: kategori bazlı `passed`, `total`, `accuracy`, `median_s`, `p95_s`, `tokens_per_s`, `ttft_s`.

## Regresyon kapısı / CI regression gate

CI hattında temel (baseline) ve aday (candidate) sonuçları karşılaştırmak için kullanılır. JSONL ve `--json-out` JSON özet dosyaları desteklenir. Çıkış kodları: `0` geçti, `1` regresyon, `2` kullanım/girdi hatası.

```sh
python3 bench.py compare baseline.jsonl candidate.jsonl \
  --max-accuracy-drop 0.02 \
  --max-latency-increase-pct 15 \
  --max-p95-increase-pct 25 \
  --max-ttft-increase-pct 20 \
  --min-tps-ratio 0.85 \
  --max-vram-increase-mib 256 \
  --max-rss-increase-mib 256 \
  --max-category-accuracy-drop 0.05 \
  --fail-on-missing \
  --json-out compare.json --md-out compare.md --html compare.html
```

Farklı etiketli tekil koşuları birebir kıyaslamak için `--match-single` ekle. / Pass `--match-single` to compare two single-row runs with different model names.

## HTML Pareto panosu / Standalone HTML dashboard

Çevrimdışı, tek dosyalık ve XSS korumalı (katı CSP + HTML/JSON kaçışı + saf DOM API) HTML/SVG raporları Python, Node veya Rust üzerinden üretilebilir:

```sh
python3 bench.py report example.jsonl --budget 6144 --html dashboard.html
node frontier.mjs example.jsonl 6144 --html dashboard-node.html
cargo run --locked -- --max-vram 6144 --html dashboard-rust.html < example.jsonl
```

## Rust sıralama ve analiz / Rust `bench-rank`

Varsayılan çıktı v0.1.0 TSV biçimiyle birebir aynıdır (`RANK\tMODEL\tSCORE\tMEDIAN_S\tTOKENS/S\tVRAM_MIB`). Yeni bayraklarla Pareto sınırı, kategori sıralaması, JSON/Markdown/HTML çıktı ve regresyon kapısı desteklenir:

```sh
cargo test --locked
cargo run --locked --quiet < example.jsonl
cargo run --locked -- --max-vram 4096 --min-percent 80 < example.jsonl
cargo run --locked -- --extended --format markdown --frontier < example.jsonl
cargo run --locked -- --compare baseline.jsonl --max-accuracy-drop 0.05 --max-latency-increase-pct 20 < candidate.jsonl
```

Ek bayraklar / Additional flags: `--max-rss MiB`, `--max-latency SEC`, `--min-tps TPS`, `--category NAME`, `--sort accuracy|latency|p95|tps|ttft|vram|rss`, `--memory-axis vram|rss`, `--extended`, `--frontier`, `--format tsv|json|markdown`, `--html PATH`, `--compare BASELINE`, `--max-vram-increase-mib`, `--max-rss-increase-mib`, `--fail-on-missing`, `--match-single`.

## Node.js Pareto karşılaştırması / Node `frontier.mjs`

```sh
node frontier.mjs example.jsonl 6144
node frontier.mjs example.jsonl 6144 --metric rss --html frontier.html
node --test frontier.test.mjs
```

Aynı sorular ve ayarlarla toplanmış sonuçları kullan. `frontier(text, budget)` imzası ve çıktı şekli geriye uyumludur; ek olarak `parseResults`, `pareto2d` ve `renderHtmlReport` dışa aktarılır.

## Testler / Tests

Tüm testler çevrimdışı çalışır. / All tests run offline with simulated responses.

```sh
python3 -m unittest discover -s . -p "test_*.py" -v
node --test frontier.test.mjs
cargo test --offline --locked
cargo build --offline --locked
```
