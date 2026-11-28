from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sherpa_onnx

from .config import ServiceConfig
from .model_utils import (
    TARGET_ACTIVITY_MODEL_SHA256,
    ModelAssetError,
    ModelPaths,
    get_model_paths,
    verify_model_files,
    verify_target_activity_model,
)

_LOGGER = logging.getLogger("tivoo.sherpa_wyoming.models")


class ModelLoadError(RuntimeError):
    """One of the required Sherpa models could not be initialized."""


@dataclass(frozen=True, slots=True)
class TargetActivityModel:
    extractor: Any
    model_id: str
    sha256: str


@dataclass(frozen=True, slots=True)
class ModelBundle:
    """Core models plus the optional service-lifetime target extractor."""

    keyword_spotter: Any
    stt_recognizer: Any
    tts_engine: Any
    target_activity_model: TargetActivityModel | None = None
    target_activity_unavailable_reason: str | None = "not_configured"


def _load_keyword_spotter(
    config: ServiceConfig, paths: ModelPaths
) -> sherpa_onnx.KeywordSpotter:
    if (
        not paths.kws_keywords.is_file()
        or not paths.kws_keywords.read_text(encoding="utf-8").strip()
    ):
        raise ModelAssetError(
            f"KWS keywords file is missing or empty: {paths.kws_keywords}"
        )
    return sherpa_onnx.KeywordSpotter(
        tokens=str(paths.kws_tokens),
        encoder=str(paths.kws_encoder),
        decoder=str(paths.kws_decoder),
        joiner=str(paths.kws_joiner),
        keywords_file=str(paths.kws_keywords),
        num_threads=config.kws_num_threads,
        sample_rate=16_000,
        feature_dim=80,
        keywords_score=config.kws_score,
        keywords_threshold=config.kws_threshold,
        num_trailing_blanks=config.kws_num_trailing_blanks,
        provider="cpu",
    )


def _load_stt_recognizer(
    config: ServiceConfig, paths: ModelPaths
) -> sherpa_onnx.OfflineRecognizer:
    return sherpa_onnx.OfflineRecognizer.from_paraformer(
        paraformer=str(paths.stt_model),
        tokens=str(paths.stt_tokens),
        num_threads=config.stt_num_threads,
        sample_rate=16_000,
        feature_dim=80,
        decoding_method="greedy_search",
        provider="cpu",
    )


def _load_tts_engine(
    config: ServiceConfig, paths: ModelPaths
) -> sherpa_onnx.OfflineTts:
    model_config = sherpa_onnx.OfflineTtsModelConfig(
        matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
            acoustic_model=str(paths.tts_model),
            vocoder=str(paths.tts_vocoder),
            tokens=str(paths.tts_tokens),
            lexicon=str(paths.tts_lexicon),
        ),
        num_threads=config.tts_num_threads,
        provider="cpu",
    )
    tts_config = sherpa_onnx.OfflineTtsConfig(
        model=model_config,
        max_num_sentences=1,
        rule_fsts=",".join(
            (
                str(paths.tts_phone_fst),
                str(paths.tts_date_fst),
                str(paths.tts_number_fst),
            )
        ),
    )
    if not tts_config.validate():
        raise ValueError("Sherpa rejected the Matcha/Vocos TTS model configuration")
    return sherpa_onnx.OfflineTts(tts_config)


def _load_target_activity_extractor(
    config: ServiceConfig, path: Path
) -> sherpa_onnx.SpeakerEmbeddingExtractor:
    extractor_config = sherpa_onnx.SpeakerEmbeddingExtractorConfig()
    extractor_config.model = str(path)
    extractor_config.num_threads = config.target_activity_num_threads
    extractor_config.provider = "cpu"
    if not extractor_config.validate():
        raise ValueError("Sherpa rejected the CAMPPlus speaker model configuration")
    return sherpa_onnx.SpeakerEmbeddingExtractor(extractor_config)


def load_models(config: ServiceConfig) -> ModelBundle:
    """Verify every asset first, then initialize the complete model bundle."""

    try:
        verify_model_files(config.models_dir)
    except ModelAssetError as exc:
        raise ModelLoadError(f"Model assets failed validation: {exc}") from exc

    paths = get_model_paths(config.models_dir)
    loaders = (
        ("KWS", _load_keyword_spotter),
        ("STT", _load_stt_recognizer),
        ("TTS", _load_tts_engine),
    )
    loaded: dict[str, Any] = {}
    for name, loader in loaders:
        started = time.perf_counter()
        try:
            loaded[name] = loader(config, paths)
        except Exception as exc:
            _LOGGER.error(
                "model_load_failed model=%s duration_seconds=%.3f error_type=%s",
                name.lower(),
                time.perf_counter() - started,
                type(exc).__name__,
            )
            raise ModelLoadError(f"Failed to initialize {name} model: {exc}") from exc
        _LOGGER.info(
            "model_loaded model=%s duration_seconds=%.3f provider=cpu",
            name.lower(),
            time.perf_counter() - started,
        )

    target_activity_model: TargetActivityModel | None = None
    target_activity_reason: str | None = "not_configured"
    if config.target_activity_model is not None:
        try:
            target_path = verify_target_activity_model(
                config.models_dir, config.target_activity_model
            )
            extractor = _load_target_activity_extractor(config, target_path)
            target_activity_model = TargetActivityModel(
                extractor=extractor,
                model_id=target_path.name,
                sha256=TARGET_ACTIVITY_MODEL_SHA256,
            )
            target_activity_reason = None
            _LOGGER.info(
                "model_loaded model=target_activity provider=cpu model_id=%s",
                target_path.name,
            )
        except ModelAssetError as exc:
            target_activity_reason = f"asset_error:{exc}"
            _LOGGER.warning(
                "optional_model_unavailable model=target_activity reason=asset_error"
            )
        except Exception as exc:  # noqa: BLE001
            target_activity_reason = f"load_error:{type(exc).__name__}"
            _LOGGER.warning(
                "optional_model_unavailable model=target_activity reason=load_error "
                "error_type=%s",
                type(exc).__name__,
            )

    return ModelBundle(
        keyword_spotter=loaded["KWS"],
        stt_recognizer=loaded["STT"],
        tts_engine=loaded["TTS"],
        target_activity_model=target_activity_model,
        target_activity_unavailable_reason=target_activity_reason,
    )
