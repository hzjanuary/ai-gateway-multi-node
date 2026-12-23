"""Research tooling tests use no model download or external model endpoint."""

import json
import subprocess

import pytest

from scripts.benchmark_quantization import model_file, run


def test_missing_weights_require_explicit_download(tmp_path):
    with pytest.raises(RuntimeError, match="explicitly"):
        model_file(tmp_path, "q4_k_m", download=False)


def test_unpinned_weights_are_rejected(tmp_path):
    (tmp_path / "qwen2.5-0.5b-instruct-q4_k_m.gguf").write_bytes(b"not official")
    with pytest.raises(RuntimeError, match="manifest"):
        model_file(tmp_path, "q4_k_m", download=False)


def test_cuda_result_rejects_cpu_row(tmp_path, monkeypatch):
    rows = [
        {"n_prompt": 128, "n_gen": 0, "backends": "CPU", "avg_ts": 1.0},
        {"n_prompt": 0, "n_gen": 32, "backends": "CPU", "avg_ts": 2.0},
    ]
    binary = tmp_path / "llama-bench"
    binary.touch()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 0, stdout=json.dumps(rows)),
    )
    with pytest.raises(RuntimeError, match="CUDA backend not reported"):
        run(binary, tmp_path / "placeholder.gguf", "cuda")
