#!/usr/bin/env python3
"""Offline wake-anchor target-activity probe for 16 kHz mono S16LE samples."""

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
from typing import Any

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


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_paths(base: Path, values: Any, field: str) -> list[Path]:
    if not isinstance(values, list) or not values:
        raise ValueError(f"{field} must be a non-empty list")
    resolved = []
    for raw in values:
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"{field} entries must be non-empty paths")
        path = (base / raw).resolve()
        if not path.is_file():
            raise ValueError(f"{field}: file not found: {path}")
        resolved.append(path)
    return resolved


def load_manifest(path: Path) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases = raw.get("cases") if isinstance(raw, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("manifest must contain a non-empty cases list")

    base = path.resolve().parent
    loaded: list[dict[str, Any]] = []
    required_scalar = (
        "speaker",
        "distance",
        "tv_volume",
        "position",
        "anchor",
        "wake_event_offset_samples",
        "wake_word_length_samples",
    )
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise TypeError(f"case {index} must be an object")
        for field in required_scalar:
            if field not in case:
                raise ValueError(f"case {index}: missing {field}")
        if not isinstance(case["speaker"], str) or not case["speaker"]:
            raise ValueError(f"case {index}: speaker must be non-empty")
        for field in ("wake_event_offset_samples", "wake_word_length_samples"):
            if not isinstance(case[field], int) or case[field] < 0:
                raise ValueError(f"case {index}: {field} must be a non-negative integer")
        if case["wake_word_length_samples"] <= 0:
            raise ValueError(f"case {index}: wake_word_length_samples must be positive")

        anchor = (base / str(case["anchor"])).resolve()
        if not anchor.is_file():
            raise ValueError(f"case {index}: anchor file not found: {anchor}")

        item = dict(case)
        item["anchor"] = anchor
        item["same_speaker_commands"] = _resolve_paths(
            base, case.get("same_speaker_commands"), "same_speaker_commands"
        )
        item["tv_negatives"] = _resolve_paths(
            base, case.get("tv_negatives"), "tv_negatives"
        )
        item["other_person_negatives"] = _resolve_paths(
            base, case.get("other_person_negatives"), "other_person_negatives"
        )
        loaded.append(item)
    return loaded


def slice_anchor(
    samples: list[float],
    *,
    wake_event_offset_samples: int,
    wake_word_length_samples: int,
    pre_margin_ms: int,
    post_margin_ms: int,
) -> tuple[list[float], dict[str, int | float]]:
    if pre_margin_ms < 0 or post_margin_ms < 0:
        raise ValueError("anchor margins must be non-negative")
    if wake_event_offset_samples < 0 or wake_event_offset_samples > len(samples):
        raise ValueError("wake_event_offset_samples outside anchor envelope")
    if wake_word_length_samples <= 0:
        raise ValueError("wake_word_length_samples must be positive")

    pre = SAMPLE_RATE * pre_margin_ms // 1000
    post = SAMPLE_RATE * post_margin_ms // 1000
    start = max(0, wake_event_offset_samples - wake_word_length_samples - pre)
    end = min(len(samples), wake_event_offset_samples + post)
    if end <= start:
        raise ValueError("anchor slice is empty")
    sliced = samples[start:end]
    return sliced, {
        "slice_start_sample": start,
        "slice_end_sample": end,
        "slice_samples": len(sliced),
        "slice_ms": round(len(sliced) * 1000 / SAMPLE_RATE, 3),
    }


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


def decision_summary(
    scores: list[float], *, non_target_threshold: float, target_threshold: float
) -> dict[str, int]:
    if non_target_threshold >= target_threshold:
        raise ValueError("non_target_threshold must be lower than target_threshold")
    counts = {"non_target": 0, "uncertain": 0, "target": 0}
    for score in scores:
        if score <= non_target_threshold:
            counts["non_target"] += 1
        elif score >= target_threshold:
            counts["target"] += 1
        else:
            counts["uncertain"] += 1
    return counts


def _score_file(
    extractor,
    profile: list[float],
    path: Path,
    window_samples: int,
    step_samples: int,
    thresholds: tuple[float, float] | None,
) -> dict[str, Any]:
    pcm = read_pcm(path)
    scores = [
        cosine(profile, embed(extractor, chunk))
        for _, chunk in windowed(pcm, window_samples, step_samples)
    ]
    result: dict[str, Any] = {
        "file": path.name,
        "sha256": file_sha256(path),
        "score": score_summary(scores),
    }
    if thresholds is not None:
        result["decisions"] = decision_summary(
            scores,
            non_target_threshold=thresholds[0],
            target_threshold=thresholds[1],
        )
    return result


def evaluate_case(
    extractor,
    case: dict[str, Any],
    *,
    window_samples: int,
    step_samples: int,
    pre_margin_ms: int,
    post_margin_ms: int,
    thresholds: tuple[float, float] | None,
) -> dict[str, Any]:
    anchor_pcm = read_pcm(case["anchor"])
    anchor_slice, geometry = slice_anchor(
        anchor_pcm,
        wake_event_offset_samples=case["wake_event_offset_samples"],
        wake_word_length_samples=case["wake_word_length_samples"],
        pre_margin_ms=pre_margin_ms,
        post_margin_ms=post_margin_ms,
    )
    anchor_embedding = embed(extractor, anchor_slice)
    return {
        "speaker": case["speaker"],
        "distance": case["distance"],
        "tv_volume": case["tv_volume"],
        "position": case["position"],
        "anchor": {
            "file": case["anchor"].name,
            "sha256": file_sha256(case["anchor"]),
            "wake_event_offset_samples": case["wake_event_offset_samples"],
            "wake_word_length_samples": case["wake_word_length_samples"],
            **geometry,
        },
        "same_speaker_commands": [
            _score_file(
                extractor, anchor_embedding, item, window_samples, step_samples, thresholds
            )
            for item in case["same_speaker_commands"]
        ],
        "tv_negatives": [
            _score_file(
                extractor, anchor_embedding, item, window_samples, step_samples, thresholds
            )
            for item in case["tv_negatives"]
        ],
        "other_person_negatives": [
            _score_file(
                extractor, anchor_embedding, item, window_samples, step_samples, thresholds
            )
            for item in case["other_person_negatives"]
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--window-ms", type=int, default=1000)
    parser.add_argument("--step-ms", type=int, default=250)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--anchor-pre-margin-ms", type=int, default=100)
    parser.add_argument("--anchor-post-margin-ms", type=int, default=200)
    parser.add_argument("--non-target-threshold", type=float)
    parser.add_argument("--target-threshold", type=float)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--iterations", type=int, default=25)
    parser.add_argument("--benchmark-only", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    if args.threads < 1 or args.window_ms <= 0 or args.step_ms <= 0:
        parser.error("threads/window/step must be positive")
    if args.anchor_pre_margin_ms < 0 or args.anchor_post_margin_ms < 0:
        parser.error("anchor margins must be non-negative")
    if args.benchmark_only == bool(args.manifest):
        parser.error("choose exactly one of --manifest or --benchmark-only")
    if (args.non_target_threshold is None) != (args.target_threshold is None):
        parser.error("both decision thresholds must be supplied together")
    thresholds = None
    if args.non_target_threshold is not None:
        if args.non_target_threshold >= args.target_threshold:
            parser.error("non-target threshold must be lower than target threshold")
        thresholds = (args.non_target_threshold, args.target_threshold)

    window_samples = SAMPLE_RATE * args.window_ms // 1000
    step_samples = SAMPLE_RATE * args.step_ms // 1000

    started = time.perf_counter()
    extractor = make_extractor(args.model, args.threads)
    load_ms = (time.perf_counter() - started) * 1000

    cases: list[dict[str, Any]] = []
    if args.manifest:
        cases = load_manifest(args.manifest)
        benchmark_pcm = read_pcm(cases[0]["same_speaker_commands"][0])
        benchmark_window = next(windowed(benchmark_pcm, window_samples, step_samples), None)
        if benchmark_window is None:
            parser.error("first command is shorter than analysis window")
        benchmark_samples = benchmark_window[1]
    else:
        benchmark_samples = [
            0.2 * math.sin(2 * math.pi * 220 * index / SAMPLE_RATE)
            + 0.05 * math.sin(2 * math.pi * 440 * index / SAMPLE_RATE)
            for index in range(window_samples)
        ]

    result: dict[str, Any] = {
        "mode": "wake_anchor" if args.manifest else "benchmark_only",
        "model_id": args.model.name,
        "model_sha256": file_sha256(args.model),
        "threads": args.threads,
        "dimension": extractor.dim,
        "load_ms": round(load_ms, 2),
        "analysis_window_ms": args.window_ms,
        "analysis_step_ms": args.step_ms,
        "anchor_slice_rule": {
            "pre_margin_ms": args.anchor_pre_margin_ms,
            "post_margin_ms": args.anchor_post_margin_ms,
            "wake_word_length_role": "empirical_hint_not_exact_word_start",
            "candidate_start_rule": "wake_event_offset - wake_word_length - pre_margin",
            "candidate_end_rule": "wake_event_offset + post_margin",
        },
        "decision_thresholds": (
            None
            if thresholds is None
            else {
                "non_target_max": thresholds[0],
                "target_min": thresholds[1],
                "between": "uncertain",
            }
        ),
        "benchmark": benchmark(
            extractor, benchmark_samples, args.warmup, args.iterations
        ),
        "cases": [],
    }

    if cases:
        result["cases"] = [
            evaluate_case(
                extractor,
                case,
                window_samples=window_samples,
                step_samples=step_samples,
                pre_margin_ms=args.anchor_pre_margin_ms,
                post_margin_ms=args.anchor_post_margin_ms,
                thresholds=thresholds,
            )
            for case in cases
        ]

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_out:
        args.json_out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
