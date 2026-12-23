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

The CPU pilot on a shared Linux x86-64 AMD EPYC 7763 VM used the official
[llama.cpp b7845 release](https://github.com/ggml-org/llama.cpp/releases/tag/b7845)
(source `be8890e7217982fc02da568bc3955e9416d0e5d0`). The Ubuntu x64 archive matched
SHA-256 `b9140f062093b47976a6dcd0ecffa814597a1d989ab49544d2f8a5851de98b73` and the
491,400,032-byte Q4_K_M file passed its own independent size and hash checks.
Nevertheless, the benchmark emitted no usable timing before the 240-second
watchdog. A separate 45-second `pp8/tg4` one-repeat diagnostic loaded the CPU
backend but did not complete. This shared VM result is inconclusive; it is not
a performance result or evidence of model failure.

The separate Colab pilot detected a Tesla T4 with NVIDIA driver `580.82.07`.
`nvcc` was available; cloning the same pinned upstream commit and configuring
CMake for CUDA succeeded. The next step, `cmake --build … --target llama-bench
--parallel 2`, hit the 480-second watchdog. No model download or benchmark
executed on T4. The Colab runtime was disconnected afterward.

For a future run, check an official prebuilt Linux x86-64 CUDA release that
includes `llama-bench`. Pin the release and published SHA-256, and verify its
runtime/driver and T4 (compute capability 7.5) support before downloading model
weights. The [b7845 asset list](https://github.com/ggml-org/llama.cpp/releases/expanded_assets/b7845)
only lists CUDA binaries for Windows, so there is no confirmed matching prebuilt
Linux CUDA archive for that pin. If selecting a different upstream build, use
that same revision for any planned CPU/T4 comparison and hold the model and
workload fixed.

These original attempts produced no measured CPU/T4 speedup, cross-quantization throughput comparison, or language-quality assessment. They did not justify changing a production provider model. The subsequent measured CUDA comparison is documented below.

Sources: [official Qwen revision](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/9217f5db79a29953eb74d5343926648285ec7e67),
[llama-bench documentation](https://github.com/ggml-org/llama.cpp/tree/master/tools/llama-bench).

## Measured Colab T4 Q4/Q8 follow-up (December 23, 2026)

[Reproducible Colab notebook](../../notebooks/gateway_quantization_t4.ipynb) · [Raw measured evidence](gateway-q4-q8-t4.json).

Replaced the timed-out source compile with the official [llama.cpp b13649 release](https://github.com/ggml-org/llama.cpp/releases/tag/b13649) (commit `0dc1839057881c3e00f5dcfc8f957153586b2d6d`), its published CUDA 12.8 Linux x64 binary and runtime bundle. Verified both asset SHA-256s and each GGUF size/hash against its pinned publisher revision. T4 compute capability 7.5 and driver 580.82.07; CUDA driver API 13.0; CUDA runtime 12.8. All experiments used one disposable Colab session. Native warmup was enabled; pp128 and tg32, five repeats, 2 CPU threads, batch 512/ubatch 128, requested 99 GPU layers. Verbose logs explicitly confirmed CUDA0 T4 and **25/25 layers offloaded** for both variants.

| Quantization | File size (bytes) | CUDA model buffer (MiB) | Prefill mean ± SD (tok/s) | Decode mean ± SD (tok/s) |
|---|---:|---:|---:|---:|
| Q4_K_M | 491,400,032 | 373.73 | 4,607.84 ± 296.53 | 288.42 ± 39.24 |
| Q8_0 | 675,710,816 | 500.84 | 4,704.66 ± 292.42 | 279.17 ± 19.43 |

Q4 occupies about 27% fewer on-disk bytes; the native logger reports a smaller model buffer, not total peak VRAM. Q8 had slightly higher observed prefill mean, and Q4 slightly higher decode mean; these differences are small relative to the observed repeat variation. This is one tiny model on one host, in fixed order, not a statistical performance or quality recommendation. Samples and timings are retained in the JSON.

The initial non-verbose processes returned native timing rows but failed the strict evidence gate because explicit full-offload logs were absent. Those raw measurements are kept separately, excluded from the verified comparison. The cold eight-token run is also excluded. The successful verbose repeat used cached, checksum-verified models; no new build or different backend. A later producer can run the updated notebook directly without the original verification mistake.

These are local native timings, not gateway-user latency, CPU/GPU speedup, peak GPU memory, energy, or language-quality results. GW-20 remains blocked; no live provider requests, production config changes, or security-gate changes. Runtime disconnected after preserving evidence.
