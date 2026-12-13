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
