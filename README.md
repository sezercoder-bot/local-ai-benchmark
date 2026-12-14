# Local AI Benchmark

[MIT License](LICENSE) · Türkçe / English

Ollama’da kurulu tam etiketleri `ollama list` ile seç. Python 3.10+ ile her model için bir ısınma istemi ve ardından soru başına üç ölçüm yapılır. Varsayılan üç soruyla toplam dokuz yanıt puanlanır.

Use full locally installed tags. The Python runner makes one warm-up call per model, scores exact trimmed answers, and reports median wall time in seconds. Start a local Ollama server first.

```sh
python3 bench.py MODEL_A MODEL_B --repeat 3
python3 bench.py MODEL_A --cases ../ollama-models/benchmarks/smoke.jsonl
```

[Cases](cases.jsonl) use one JSON object per line. The second command accepts the optional six-case fixture from the sibling repository. Each output line is a JSON result. A failure exits with code 2, preserving completed lines.

`vram_mib` son yanıttan sonra örneklenir. `non_vram_mib` sunucunun bildirdiği model boyutundan VRAM payını çıkarır. Bu tahmin süreç RAM’ini veya tepe tüketimi ölçmez. Etiket eşleşmezse iki değer de `null` olur.

Memory is a post-run sample from [Ollama's running model list](https://docs.ollama.com/api/ps). The non-VRAM estimate is model size minus reported VRAM, distinct from process RSS and peak usage. Missing tags yield null values.

## Üretim hızı / Generation speed

`tokens_per_s` toplam üretilen token sayısını modelin yanıt üretim süresine böler. Isınma turu hariçtir. Geçerli sayaç yoksa sonuç `null` olur.

Compare `median_s` for end-to-end latency and `tokens_per_s` for generation throughput. The latter divides total output tokens by total evaluation seconds across the `throughput_samples` valid responses. For example, 10 tokens in 1 second and 60 in 3 seconds yield 17.5 tokens/s. Different tokenizers can split the same text differently.

## Testler / Tests

Testler örnek yanıtlarla çalışır. / The tests use simulated Ollama responses.

```sh
python3 -m unittest -v
```

## Rust sıralaması / Rank runs

Önce kurgu örneği çalıştır. İlk sırada quick görünür. Kendi ölçümlerin için son iki komutta aynı soru kümesini ve donanımı kullan.

The Rust reader ranks individual runs by fraction correct, then lowest median latency, then tag. Missing speed or VRAM appears as a dash. Only compare runs on the same prompts and hardware. The example contains fictional scores.

~~~sh
cargo test --locked
cargo run --locked --quiet < example.jsonl
python3 bench.py MODEL_A MODEL_B --repeat 3 > results.jsonl
cargo run --locked --quiet < results.jsonl
~~~

### Bellek ve doğruluk sınırları / Resource filters

~~~sh
cargo run --locked -- --max-vram 4096 --min-percent 80 < example.jsonl
~~~

Örnekte yalnızca quick kalır. VRAM sınırı kullanıldığında ölçümü olmayan satırlar elenir. Eşikler dahildir.

Use Rust 1.82+ with a current Cargo. Filtering uses the recorded VRAM sample in MiB and the exact score fraction. A run with unknown memory is excluded when a cap is set. A sample cannot predict peak usage.

## VRAM bütçesi / Pareto comparison

~~~sh
node frontier.mjs example.jsonl 6144
node --test frontier.test.mjs
~~~

Aynı sorular ve ayarlarla toplanmış sonuçları kullan. Örnekte quick, steady ile aynı doğruluk oranına daha düşük gecikme ve VRAM kullanımıyla ulaşır. Bellek ölçümü eksik olan small ayrı listelenir.

Node.js 20+ compares accuracy, median seconds and measured VRAM. Ties stay visible. Each dominated entry names the alternatives that match or improve every metric and strictly improve at least one. A measured snapshot is not a guarantee of peak memory use.
