#!/usr/bin/env python3
"""Offline target-speaker probe for 16 kHz mono S16LE samples."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import struct
import time
import wave
from pathlib import Path

SAMPLE_RATE = 16000


def percentile(values: list[float], q: float) -> float:
    if not values:
        raise ValueError("percentile requires at least one value")
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def read_pcm(path: Path) -> list[float]:
    if path.suffix.lower() == ".wav":
        with wave.open(str(path), "rb") as wav:
            if (
                wav.getframerate() != SAMPLE_RATE
                or wav.getnchannels() != 1
                or wav.getsampwidth() != 2
                or wav.getcomptype() != "NONE"
            ):
                raise ValueError(f"{path}: expected 16 kHz mono S16LE PCM WAV")
            payload = wav.readframes(wav.getnframes())
    else:
        payload = path.read_bytes()
    if len(payload) % 2:
        raise ValueError(f"{path}: S16LE payload has an odd byte count")
    if not payload:
        raise ValueError(f"{path}: empty PCM payload")
    count = len(payload) // 2
    samples = struct.unpack(f"<{count}h", payload)
    return [sample / 32768.0 for sample in samples]


def parse_labeled(value: str) -> tuple[str, Path]:
    label, sep, raw_path = value.partition("=")
    if not sep or not label or not raw_path:
        raise ValueError("sample must use LABEL=PATH")
    return label, Path(raw_path)


def windowed(samples: list[float], window_samples: int, step_samples: int):
    if len(samples) < window_samples:
        return
    for start in range(0, len(samples) - window_samples + 1, step_samples):
        yield start, samples[start : start + window_samples]


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        raise ValueError("speaker embedding has zero norm")
    return [value / norm for value in vector]


def mean_profile(vectors: list[list[float]]) -> list[float]:
    if not vectors:
        raise ValueError("enrollment produced no analysis windows")
    dim = len(vectors[0])
    mean = [sum(vector[i] for vector in vectors) / len(vectors) for i in range(dim)]
    return normalize(mean)


def cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def make_extractor(model: Path, threads: int):
    import sherpa_onnx

    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig()
    config.model = str(model)
    config.num_threads = threads
    config.provider = "cpu"
    if not config.validate():
        raise ValueError(f"invalid speaker model config: {model}")
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


def embed(extractor, samples: list[float]) -> list[float]:
    stream = extractor.create_stream()
    stream.accept_waveform(SAMPLE_RATE, samples)
    stream.input_finished()
    if not extractor.is_ready(stream):
        raise ValueError("speaker window is not ready for embedding extraction")
    return normalize(list(extractor.compute(stream)))


def benchmark(extractor, samples: list[float], warmup: int, iterations: int) -> dict:
    durations = []
    for index in range(warmup + iterations):
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        stream.input_finished()
        if not extractor.is_ready(stream):
            raise ValueError("benchmark window is not ready")
        started = time.perf_counter()
        extractor.compute(stream)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if index >= warmup:
            durations.append(elapsed_ms)
    return {
        "iterations": len(durations),
        "p50_ms": round(statistics.median(durations), 2),
        "p95_ms": round(percentile(durations, 0.95), 2),
        "max_ms": round(max(durations), 2),
    }


def score_summary(scores: list[float]) -> dict:
    if not scores:
        raise ValueError("sample produced no analysis windows")
    return {
        "windows": len(scores),
        "min": round(min(scores), 6),
        "p50": round(statistics.median(scores), 6),
        "p95": round(percentile(scores, 0.95), 6),
        "max": round(max(scores), 6),
        "last": round(scores[-1], 6),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--window-ms", type=int, default=1000)
    parser.add_argument("--step-ms", type=int, default=250)
    parser.add_argument("--enroll", type=Path, action="append", default=[])
    parser.add_argument("--sample", action="append", default=[], metavar="LABEL=PATH")
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--iterations", type=int, default=25)
    parser.add_argument("--benchmark-only", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    if args.threads < 1 or args.window_ms <= 0 or args.step_ms <= 0:
        parser.error("threads/window/step must be positive")
    window_samples = SAMPLE_RATE * args.window_ms // 1000
    step_samples = SAMPLE_RATE * args.step_ms // 1000

    started = time.perf_counter()
    extractor = make_extractor(args.model, args.threads)
    load_ms = (time.perf_counter() - started) * 1000

    if args.enroll:
        enrollment_vectors = []
        benchmark_window = None
        for path in args.enroll:
            pcm = read_pcm(path)
            for _, chunk in windowed(pcm, window_samples, step_samples):
                benchmark_window = benchmark_window or chunk
                enrollment_vectors.append(embed(extractor, chunk))
        profile = mean_profile(enrollment_vectors)
    elif args.benchmark_only:
        benchmark_window = [
            0.2 * math.sin(2 * math.pi * 220 * index / SAMPLE_RATE)
            + 0.05 * math.sin(2 * math.pi * 440 * index / SAMPLE_RATE)
            for index in range(window_samples)
        ]
        enrollment_vectors = []
        profile = None
    else:
        parser.error("--enroll is required unless --benchmark-only is used")

    result = {
        "model_id": args.model.name,
        "model_sha256": hashlib.sha256(args.model.read_bytes()).hexdigest(),
        "threads": args.threads,
        "dimension": extractor.dim,
        "load_ms": round(load_ms, 2),
        "analysis_window_ms": args.window_ms,
        "analysis_step_ms": args.step_ms,
        "benchmark": benchmark(
            extractor, benchmark_window, args.warmup, args.iterations
        ),
        "enrollment_windows": len(enrollment_vectors),
        "samples": {},
    }

    if profile is not None:
        for raw in args.sample:
            label, path = parse_labeled(raw)
            scores = []
            pcm = read_pcm(path)
            for _, chunk in windowed(pcm, window_samples, step_samples):
                scores.append(cosine(profile, embed(extractor, chunk)))
            result["samples"][label] = score_summary(scores)

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_out:
        args.json_out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
