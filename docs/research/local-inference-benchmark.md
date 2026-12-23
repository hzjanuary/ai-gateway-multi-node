# Local inference research

These experiments are separate from the gateway runtime and release gates. No
production providers, defaults, credentials, deployment, routing rules, or
dependency locks changed. **GW-20 remains blocked**; loopback test traffic does not
validate live Ollama or Cloudflare inference.

## Gateway overhead with a synthetic upstream

Install the repository's locked runtime and test dependencies. From the source root:

```sh
python -m tests.bench_loopback --output loopback-result.json
```

The test starts the real FastAPI gateway and a deterministic test-only Ollama
HTTP fixture, both on ephemeral loopback ports. It alternates request order
within pairs, warms up ten pairs and measures 100. A pair compares direct upstream
HTTP with an explicitly authorized gateway fixture route, with fallback off.
Timings include HTTP and JSON decoding. They do not include model inference.

| Route | Median ms | p95 ms |
|---|---:|---:|
| Direct to fixture | 5.05 | 23.93 |
| Through gateway | 59.30 | 109.28 |
| Paired difference | 53.62 | 104.35 |

The [raw result](loopback-synthetic.json) is from one shared Linux x86-64 VM.
Do not interpret this as a production latency or throughput estimate. Connection
lifecycle, scheduling and fixture cost are included; repeat on an isolated host
before attributing the delta to a particular gateway component.

## Optional GGUF quantization study

Use a trusted **llama.cpp** build containing `llama-bench` with the `--device`
option, recording its commit and backend. The experiment compares prefill and
decode throughput on the same Apache-2.0 Qwen model at the published revision.
The weights are never committed and only downloaded with `--download`; the script
checks sizes and SHA-256 hashes. GPU work is optional and separate from the
gateway. No HTTP service, public tunnel, API key or provider account is needed.

```sh
python scripts/benchmark_quantization.py \
  --llama-bench /absolute/path/to/llama-bench \
  --cache ./gguf-cache --output ./cpu.json --backend cpu \
  --quant q4_k_m --quant q8_0 --download
```

For a Colab T4, use a CUDA-enabled Linux x86-64 llama.cpp build compatible with
the runtime, confirm `nvidia-smi` reports the T4, and repeat with `--backend cuda`
and a fresh output path. On the same VM use the same binary, artifact hashes,
token lengths, CPU threads and repetitions for both backends. Run Q4 alone
first; stop if the binary or requested CUDA device fails to initialize. Q4+Q8
downloads about 1.17 GB; optional `--quant fp16` adds about 1.27 GB. Keep that
cache and the generated JSON outside the repo, and terminate the Colab session
after testing.

No genuine llama.cpp CPU/CUDA measurements were obtained in this run; the
binary acquisition timed out. The output measures neither language quality nor
token accuracy, and does not justify changing a production provider model.

Sources: [official Qwen revision](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/9217f5db79a29953eb74d5343926648285ec7e67),
[llama-bench documentation](https://github.com/ggml-org/llama.cpp/tree/master/tools/llama-bench).
