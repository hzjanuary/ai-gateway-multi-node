"""Measure gateway overhead against a fixed synthetic response, not real inference."""

import argparse
import json
import math
import platform
import statistics
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns

import httpx

from gateway.config import Settings, token_hash
from tests.conftest import ADMIN, INFERENCE, MockServer, live_gateway, local, ollama

PROMPT = "Synthetic benchmark prompt."
TEXT = "Synthetic benchmark response."
WARMUPS = 10
LIMIT = 100


def summarize(samples: list[float]) -> dict[str, object]:
    return {
        "median_ms": round(statistics.median(samples), 6),
        "p95_ms_nearest_rank": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 6),
        "samples_ms": [round(value, 6) for value in samples],
    }


def measure() -> dict[str, object]:
    mock = MockServer()
    settings = Settings(
        providers=[local(mock.url, call_limit=WARMUPS + LIMIT)],
        inference_hash=token_hash(INFERENCE),
        admin_hash=token_hash(ADMIN),
    )
    samples: dict[str, list[float]] = {"direct": [], "gateway": [], "paired_delta": []}
    try:
        with live_gateway(settings) as (url, _), httpx.Client(trust_env=False, timeout=5) as client:
            for index in range(WARMUPS + LIMIT):
                pair = {}
                for route in ("direct", "gateway") if index % 2 == 0 else ("gateway", "direct"):
                    mock.replies.append(ollama(TEXT))
                    start = perf_counter_ns()
                    if route == "gateway":
                        response = client.post(
                            url + "/v1/inference",
                            headers={"Authorization": f"Bearer {INFERENCE}"},
                            json={"prompt": PROMPT, "max_tokens": 8, "allow_fallback": False},
                        )
                    else:
                        response = client.post(
                            mock.url + "/api/generate",
                            json={"prompt": PROMPT, "model": "test-model", "stream": False},
                        )
                    response.raise_for_status()
                    payload = response.json()
                    pair[route] = (perf_counter_ns() - start) / 1e6
                    if payload.get("response") != TEXT:
                        raise RuntimeError("Unexpected synthetic payload.")
                    if route == "gateway" and (
                        payload.get("provider") != "local"
                        or payload.get("attempts") != 1
                        or payload.get("model") != "test-model"
                    ):
                        raise RuntimeError("Unexpected synthetic gateway routing.")
                if index >= WARMUPS:
                    for route in ("direct", "gateway"):
                        samples[route].append(pair[route])
                    samples["paired_delta"].append(pair["gateway"] - pair["direct"])
        if len(mock.calls) != 2 * (WARMUPS + LIMIT) or mock.replies:
            raise RuntimeError("Unexpected upstream call count.")
    finally:
        mock.close()
    return {
        "schema_version": 1,
        "workload": "synthetic-loopback-ollama-http-fixture",
        "live_inference": False,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.system(),
            "machine": platform.machine(),
            "httpx": version("httpx"),
            "fastapi": version("fastapi"),
            "uvicorn": version("uvicorn"),
        },
        "warmup_pairs": WARMUPS,
        "measured_pairs": LIMIT,
        "metrics": {route: summarize(values) for route, values in samples.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(measure(), output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
