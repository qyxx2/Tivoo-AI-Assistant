"""Contract tests for tracked Home Assistant local sentence routing."""

from pathlib import Path

import yaml


_SENTENCE_FILE = (
    Path(__file__).resolve().parents[4]
    / "deploy/nas/config/homeassistant/custom_sentences/zh-CN/tivoo_local_fastpath.yaml"
)


def test_tivoo_set_volume_sentences_require_explicit_device_qualifier():
    data = yaml.safe_load(_SENTENCE_FILE.read_text())
    groups = data["intents"]["TivooSetVolume"]["data"]
    sentences = [
        sentence
        for group in groups
        for sentence in group["sentences"]
    ]

    assert sentences
    assert all("<tivoo_local_device>" in sentence for sentence in sentences)
    assert all("[<tivoo_local_device>]" not in sentence for sentence in sentences)
