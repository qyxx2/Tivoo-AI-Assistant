from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "target_speaker_probe", ROOT / "scripts" / "target_speaker_probe.py"
)
assert SPEC is not None and SPEC.loader is not None
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


def test_load_manifest_resolves_case_paths_and_requires_wake_metadata(tmp_path: Path) -> None:
    for name in ("anchor.pcm", "cmd.pcm", "tv.pcm", "other.pcm"):
        (tmp_path / name).write_bytes(b"\0\0" * 8)

    manifest = tmp_path / "gate.json"
    manifest.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "speaker": "A",
                        "distance": "near",
                        "tv_volume": "normal",
                        "position": "front",
                        "anchor": "anchor.pcm",
                        "wake_event_offset_samples": 24000,
                        "wake_word_length_samples": 12000,
                        "same_speaker_commands": ["cmd.pcm"],
                        "tv_negatives": ["tv.pcm"],
                        "other_person_negatives": ["other.pcm"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    cases = probe.load_manifest(manifest)

    assert len(cases) == 1
    case = cases[0]
    assert case["speaker"] == "A"
    assert case["anchor"] == tmp_path / "anchor.pcm"
    assert case["same_speaker_commands"] == [tmp_path / "cmd.pcm"]
    assert case["tv_negatives"] == [tmp_path / "tv.pcm"]
    assert case["other_person_negatives"] == [tmp_path / "other.pcm"]

    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "speaker": "A",
                        "distance": "near",
                        "tv_volume": "normal",
                        "position": "front",
                        "anchor": "anchor.pcm",
                    }
                ]
            }
        )
    )
    with pytest.raises(ValueError, match="wake_event_offset_samples"):
        probe.load_manifest(bad)


def test_slice_anchor_uses_wake_length_plus_pre_and_post_margin() -> None:
    samples = [float(i) for i in range(32000)]

    sliced, geometry = probe.slice_anchor(
        samples,
        wake_event_offset_samples=24000,
        wake_word_length_samples=12000,
        pre_margin_ms=100,
        post_margin_ms=200,
    )

    assert geometry == {
        "slice_start_sample": 10400,
        "slice_end_sample": 27200,
        "slice_samples": 16800,
        "slice_ms": 1050.0,
    }
    assert sliced[0] == 10400.0
    assert sliced[-1] == 27199.0


def test_decision_summary_keeps_boundary_scores_uncertain() -> None:
    result = probe.decision_summary(
        [0.31, 0.55, 0.70, 0.88],
        non_target_threshold=0.50,
        target_threshold=0.75,
    )

    assert result == {
        "non_target": 1,
        "uncertain": 2,
        "target": 1,
    }

    with pytest.raises(ValueError, match="non_target_threshold"):
        probe.decision_summary(
            [0.5],
            non_target_threshold=0.8,
            target_threshold=0.7,
        )
