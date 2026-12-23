"""Optional local llama.cpp quantization study, independent of the gateway."""

import argparse
import hashlib
import json
import platform
import subprocess
from pathlib import Path
from urllib.request import urlopen

REPO = "Qwen/Qwen2.5-0.5B-Instruct-GGUF"
REVISION = "9217f5db79a29953eb74d5343926648285ec7e67"
ARTIFACTS = {
    "q4_k_m": (491400032, "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"),
    "q8_0": (675710816, "ca59ca7f13d0e15a8cfa77bd17e65d24f6844b554a7b6c12e07a5f89ff76844e"),
    "fp16": (1266425696, "8e0ae26000627ed62de0e78e41860af70094558b9d2913385c842a6aa06cf3fc"),
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def model_file(cache: Path, quant: str, download: bool) -> Path:
    size, expected = ARTIFACTS[quant]
    path = cache / f"qwen2.5-0.5b-instruct-{quant}.gguf"
    if not path.exists():
        if not download:
            raise RuntimeError(f"Missing {path.name}; use --download explicitly.")
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(".part")
        url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{path.name}"
        with pending.open("xb") as output, urlopen(url, timeout=120) as response:  # noqa: S310
            if response.geturl().split(":", 1)[0] != "https":
                raise RuntimeError("Refusing an insecure model transport.")
            remaining = size
            while remaining:
                data = response.read(min(remaining, 1024 * 1024))
                if not data:
                    break
                output.write(data)
                remaining -= len(data)
            if remaining or response.read(1):
                raise RuntimeError(
                    "Unexpected model size; remove the partial file before retrying."
                )
        if digest(pending) != expected:
            raise RuntimeError("Unexpected model bytes; remove the partial file before retrying.")
        pending.replace(path)
    if path.stat().st_size != size or digest(path) != expected:
        raise RuntimeError("Cached GGUF does not match its published manifest.")
    return path


def run(binary: Path, path: Path, backend: str) -> list[dict[str, object]]:
    device = "CUDA0" if backend == "cuda" else "none"
    args = [
        str(binary.resolve(strict=True)),
        "-m",
        str(path),
        "-p",
        "128",
        "-n",
        "32",
        "-r",
        "3",
        "-t",
        "2",
        "-dev",
        device,
        "-ngl",
        "99" if backend == "cuda" else "0",
        "-o",
        "json",
    ]
    result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=240)
    records = json.loads(result.stdout)
    if not isinstance(records, list) or len(records) != 2:
        raise RuntimeError("Expected one prefill and one decode record.")
    cases = {(row["n_prompt"], row["n_gen"]) for row in records}
    if cases != {(128, 0), (0, 32)} or any(row["avg_ts"] <= 0 for row in records):
        raise RuntimeError("Unexpected llama-bench workload or timing.")
    if backend == "cuda" and any("CUDA" not in row["backends"].upper() for row in records):
        raise RuntimeError("CUDA backend not reported; refusing CPU fallback.")
    fields = (
        "build_commit",
        "backends",
        "n_gpu_layers",
        "n_prompt",
        "n_gen",
        "avg_ts",
        "stddev_ts",
    )
    return [{field: record[field] for field in fields} for record in records]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llama-bench", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", required=True, choices=["cpu", "cuda"])
    parser.add_argument("--quant", action="append", required=True, choices=sorted(ARTIFACTS))
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    if args.output.exists() or len(set(args.quant)) != len(args.quant):
        parser.error("Use a fresh output path and unique quantization variants.")
    gpu = None
    if args.backend == "cuda":
        gpu = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
            text=True,
            timeout=10,
        ).splitlines()
        if not gpu:
            raise RuntimeError("No NVIDIA GPU detected.")
    evidence = {
        "schema_version": 1,
        "question": "How do GGUF quantizations affect local llama.cpp prefill and decode throughput?",
        "model": REPO,
        "revision": REVISION,
        "backend_requested": args.backend,
        "gateway_involved": False,
        "quality_evaluated": False,
        "environment": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "gpu": gpu,
        },
        "workload": {"prompt_tokens": 128, "decode_tokens": 32, "repeats": 3, "cpu_threads": 2},
        "variants": {
            quant: {
                "gguf_bytes": ARTIFACTS[quant][0],
                "gguf_sha256": ARTIFACTS[quant][1],
                "records": run(
                    args.llama_bench, model_file(args.cache, quant, args.download), args.backend
                ),
            }
            for quant in args.quant
        },
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(evidence, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
