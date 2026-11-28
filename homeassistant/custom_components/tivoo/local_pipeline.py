"""Shared validation of the dedicated Tivoo device-endpoint Assist pipeline."""

from homeassistant.components import stt
from homeassistant.components.assist_pipeline import (
    async_get_pipeline,
    async_get_pipelines,
)
from homeassistant.components.assist_pipeline.const import OPTION_PREFERRED
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN


class LocalPipelineCapabilityError(ValueError):
    """A selected available provider has incompatible device ASR capabilities."""


def validate_tivoo_local_pipeline(
    hass: HomeAssistant, entry_id: str
) -> tuple[str, str]:
    """Resolve the dedicated device ASR pipeline without preferred fallback."""
    from homeassistant.components.wyoming.stt import WyomingSttProvider

    select_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{entry_id}-pipeline"
    )
    state = hass.states.get(select_id) if select_id else None
    if state is None or state.state in (OPTION_PREFERRED, "unknown", "unavailable"):
        raise ValueError("Tivoo local wake requires a dedicated Assist pipeline")
    matches = [p for p in async_get_pipelines(hass) if p.name == state.state]
    if len(matches) != 1:
        raise ValueError("Tivoo local Assist pipeline name is missing or ambiguous")
    pipeline = matches[0]
    provider = (
        stt.async_get_speech_to_text_entity(hass, pipeline.stt_engine)
        if pipeline.stt_engine
        else None
    )
    if not isinstance(provider, WyomingSttProvider) or not provider.available:
        raise ValueError("Tivoo device-endpoint STT provider is unavailable")
    info = provider.service.info
    if (
        len(info.asr) != 1
        or info.wake
        or info.tts
        or info.asr[0].name != "Sherpa ONNX Paraformer Device Endpoint"
        or info.asr[0].requires_external_vad
        or info.asr[0].supports_transcript_streaming
        or provider.audio_processing.requires_external_vad
        or pipeline.wake_word_entity
    ):
        raise LocalPipelineCapabilityError(
            "Tivoo local Assist pipeline requires device-endpoint ASR"
        )
    return select_id, pipeline.id


def resolve_tivoo_device_stt_service(
    hass: HomeAssistant, entry_id: str
) -> tuple[str, int]:
    """Resolve the Wyoming service already selected for Tivoo device STT."""
    _, pipeline_id = validate_tivoo_local_pipeline(hass, entry_id)
    pipeline = async_get_pipeline(hass, pipeline_id)
    provider = (
        stt.async_get_speech_to_text_entity(hass, pipeline.stt_engine)
        if pipeline.stt_engine
        else None
    )
    if provider is None or not provider.available:
        raise ValueError("Tivoo device-endpoint STT provider is unavailable")
    service = getattr(provider, "service", None)
    host = getattr(service, "host", None)
    port = getattr(service, "port", None)
    if not isinstance(host, str) or not host or type(port) is not int or port <= 0:
        raise ValueError("Tivoo device-endpoint STT service is unavailable")
    return host, port
