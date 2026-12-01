"""Tests for Tivoo's native Home Assistant LLM Tools platform."""

from unittest.mock import AsyncMock

import probatio
import pytest
from custom_components.tivoo import llm as tivoo_llm
from custom_components.tivoo.commands import TivooCommand
from custom_components.mpd_server.receiver import ReceiverFailure
from custom_components.tivoo.local_volume import ListeningVolumeFailure
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components.mcp_server.server import async_get_api_instance
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DOMAIN, ATTR_SERVICE, EVENT_CALL_SERVICE
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import llm as llm_helpers
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

DOMAIN = "tivoo"
TOOL_NAME = "tivoo__StopCountdown"


class MemoryCommandAdapter:
    """Capture real service dispatch at the existing semantic adapter seam."""

    def __init__(self):
        self.commands = []

    async def async_execute(self, command):
        self.commands.append(command)


async def _loaded_entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Tivoo",
        data={"media_directory": "pixelart"},
        unique_id=DOMAIN,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry, hass.data[DOMAIN][entry.entry_id]


async def _create_users(hass):
    """Create both API roles, avoiding first-user owner promotion ambiguity."""
    admin = await hass.auth.async_create_user("tivoo_admin", group_ids=[GROUP_ID_ADMIN])
    regular = await hass.auth.async_create_user(
        "tivoo_member", group_ids=[GROUP_ID_USER]
    )
    assert admin.is_admin
    assert not regular.is_admin
    return admin, regular


def _llm_context(user):
    return llm_helpers.LLMContext(
        platform="mcp_server",
        context=Context(user_id=user.id),
        language="en",
        assistant="mcp_server",
        device_id=None,
    )


async def _setup_llm(hass):
    assert await async_setup_component(hass, "llm", {})
    await hass.async_block_till_done()


async def _assist_api(hass, user):
    return await async_get_api_instance(
        hass,
        llm_helpers.LLM_API_ASSIST,
        _llm_context(user),
        read_only=False,
    )


async def test_assist_platform_discovers_tool_only_while_tivoo_entry_is_loaded(
    hass, enable_custom_integrations
):
    await _setup_llm(hass)
    _, regular = await _create_users(hass)

    before_setup = await _assist_api(hass, regular)
    assert TOOL_NAME not in {tool.name for tool in before_setup.tools}

    entry, _ = await _loaded_entry(hass)
    assert entry.state is ConfigEntryState.LOADED
    after_setup = await _assist_api(hass, regular)
    assert TOOL_NAME in {tool.name for tool in after_setup.tools}

    assert await hass.config_entries.async_unload(entry.entry_id)
    after_unload = await _assist_api(hass, regular)
    assert TOOL_NAME not in {tool.name for tool in after_unload.tools}


async def test_stop_countdown_tool_is_limited_to_assist_api_for_regular_users(
    hass, enable_custom_integrations
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    admin, regular = await _create_users(hass)

    assist_api = await _assist_api(hass, regular)
    tool = next(tool for tool in assist_api.tools if tool.name == TOOL_NAME)
    assert tool.integration == DOMAIN
    assert tool.annotations.read_only is False
    assert tool.annotations.destructive is False
    assert tool.annotations.idempotent is True
    assert tool.annotations.open_world is False

    management_api = await async_get_api_instance(
        hass,
        llm_helpers.LLM_API_HOME_ASSISTANT,
        _llm_context(admin),
        read_only=False,
    )
    assert TOOL_NAME not in {tool.name for tool in management_api.tools}

    with pytest.raises(Unauthorized):
        await async_get_api_instance(
            hass,
            llm_helpers.LLM_API_HOME_ASSISTANT,
            _llm_context(regular),
            read_only=False,
        )


async def test_stop_countdown_tool_calls_the_existing_service_with_empty_data_and_context(
    hass, enable_custom_integrations
):
    await _setup_llm(hass)
    entry, runtime = await _loaded_entry(hass)
    adapter = MemoryCommandAdapter()
    runtime["command_adapter"] = adapter
    _, regular = await _create_users(hass)

    service_events = []
    hass.bus.async_listen(EVENT_CALL_SERVICE, service_events.append)

    api = await _assist_api(hass, regular)
    result = await api.async_call_tool(
        llm_helpers.ToolInput(tool_name=TOOL_NAME, tool_args={})
    )
    await hass.async_block_till_done()

    assert result.data == {"status": "service_completed"}
    assert result.error is False
    assert len(adapter.commands) == 1
    assert isinstance(adapter.commands[0], TivooCommand)
    assert adapter.commands[0].name == "stop_countdown"
    assert adapter.commands[0].data == {}

    matching_events = [
        event
        for event in service_events
        if event.data.get(ATTR_DOMAIN) == DOMAIN
        and event.data.get(ATTR_SERVICE) == "stop_countdown"
    ]
    assert len(matching_events) == 1
    assert matching_events[0].context.user_id == regular.id

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_stop_countdown_tool_propagates_missing_control_channel_error(
    hass, enable_custom_integrations
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)

    api = await _assist_api(hass, regular)
    with pytest.raises(HomeAssistantError, match="control channel"):
        await api.async_call_tool(
            llm_helpers.ToolInput(tool_name=TOOL_NAME, tool_args={})
        )


async def test_stop_countdown_tool_rejects_unexpected_arguments(
    hass, enable_custom_integrations
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)

    api = await _assist_api(hass, regular)
    with pytest.raises(HomeAssistantError, match="does not accept parameters"):
        await api.async_call_tool(
            llm_helpers.ToolInput(
                tool_name=TOOL_NAME,
                tool_args={"countdown": "00:30"},
            )
        )


async def test_listening_volume_tools_are_discoverable_with_strict_schemas(
    hass, enable_custom_integrations
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)

    api = await _assist_api(hass, regular)
    tools = {tool.name: tool for tool in api.tools if tool.integration == DOMAIN}

    assert "tivoo__AdjustListeningVolume" in tools
    assert "tivoo__SetListeningVolume" in tools
    assert "tivoo__StopListeningMusic" in tools
    assert "tivoo__SetVolume" in tools

    adjust = tools["tivoo__AdjustListeningVolume"]
    set_volume = tools["tivoo__SetListeningVolume"]
    stop_music = tools["tivoo__StopListeningMusic"]
    assert adjust.annotations.idempotent is False
    assert set_volume.annotations.idempotent is True

    adjust.parameters({"direction": "up", "target": "auto"})
    adjust.parameters({"direction": "down", "target": "receiver", "amount_percent": 1})
    adjust.parameters({"direction": "up", "target": "tivoo", "amount_percent": 5})
    adjust.parameters({"direction": "up", "target": "auto", "amount_percent": 10})
    adjust.parameters({"direction": "down", "target": "auto", "amount_percent": 100})
    set_volume.parameters({"volume": 0, "target": "auto"})
    set_volume.parameters({"volume": 100, "target": "receiver"})
    set_volume.parameters({"volume": 35, "target": "tivoo"})
    stop_music.parameters({})
    with pytest.raises(probatio.MultipleInvalid):
        stop_music.parameters({"extra": True})

    invalid_adjust = (
        {"direction": "raise", "target": "auto"},
        {"direction": "up", "target": "amp"},
        {"direction": "up"},
        {"direction": "up", "target": "auto", "extra": True},
        {"direction": "up", "target": "auto", "amount_percent": 0},
        {"direction": "up", "target": "auto", "amount_percent": 101},
        {"direction": "up", "target": "auto", "amount_percent": 1.5},
        {"direction": "up", "target": "auto", "amount_percent": True},
    )
    for args in invalid_adjust:
        with pytest.raises(probatio.MultipleInvalid):
            adjust.parameters(args)

    invalid_set = (
        {"volume": -1, "target": "auto"},
        {"volume": 101, "target": "auto"},
        {"volume": 1.5, "target": "auto"},
        {"volume": True, "target": "auto"},
        {"volume": 30, "target": "amp"},
        {"volume": 30},
        {"volume": 30, "target": "auto", "extra": True},
    )
    for args in invalid_set:
        with pytest.raises(probatio.MultipleInvalid):
            set_volume.parameters(args)


async def test_listening_volume_tools_delegate_once_to_router_with_user_context(
    hass, enable_custom_integrations, monkeypatch
):
    await _setup_llm(hass)
    _, runtime = await _loaded_entry(hass)
    _, regular = await _create_users(hass)
    api = await _assist_api(hass, regular)

    adjust_router = AsyncMock(return_value={"status": "accepted", "target": "receiver"})
    set_router = AsyncMock(return_value={"status": "accepted", "target": "tivoo"})
    monkeypatch.setattr(tivoo_llm, "async_adjust_listening_volume", adjust_router)
    monkeypatch.setattr(tivoo_llm, "async_set_listening_volume", set_router)

    adjust_result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="tivoo__AdjustListeningVolume",
            tool_args={"direction": "up", "target": "auto"},
        )
    )
    set_result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="tivoo__SetListeningVolume",
            tool_args={"volume": 37, "target": "tivoo"},
        )
    )

    assert adjust_result.data == {"status": "accepted", "target": "receiver"}
    assert set_result.data == {"status": "accepted", "target": "tivoo"}
    adjust_router.assert_awaited_once()
    set_router.assert_awaited_once()

    adjust_args, adjust_kwargs = adjust_router.await_args
    assert adjust_args == (hass, runtime)
    assert adjust_kwargs["direction"] == "up"
    assert adjust_kwargs["target"] == "auto"
    assert adjust_kwargs["amount_percent"] == 5
    assert adjust_kwargs["context"].user_id == regular.id

    set_args, set_kwargs = set_router.await_args
    assert set_args == (hass, runtime)
    assert set_kwargs["volume"] == 37
    assert set_kwargs["target"] == "tivoo"
    assert set_kwargs["context"].user_id == regular.id


async def test_stop_listening_music_tool_delegates_once_with_user_context(
    hass, enable_custom_integrations, monkeypatch
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)
    api = await _assist_api(hass, regular)
    stop = AsyncMock(return_value={"status": "accepted", "receiver": "off"})
    monkeypatch.setattr(tivoo_llm, "async_stop_listening_music", stop)

    result = await api.async_call_tool(
        llm_helpers.ToolInput(tool_name="tivoo__StopListeningMusic", tool_args={})
    )

    assert result.data == {"status": "accepted", "receiver": "off"}
    stop.assert_awaited_once()
    assert stop.await_args.kwargs["context"].user_id == regular.id


async def test_stop_listening_music_tool_formats_receiver_failure_safely(
    hass, enable_custom_integrations, monkeypatch
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)
    api = await _assist_api(hass, regular)

    async def fail_stop(*args, **kwargs):
        try:
            raise RuntimeError("private-url=http://192.168.3.94 token=secret")
        except RuntimeError as raw:
            raise ReceiverFailure("receiver_power_off_failed", "功放关闭失败") from raw

    monkeypatch.setattr(tivoo_llm, "async_stop_listening_music", fail_stop)

    with pytest.raises(HomeAssistantError) as exc_info:
        await api.async_call_tool(
            llm_helpers.ToolInput(tool_name="tivoo__StopListeningMusic", tool_args={})
        )

    assert str(exc_info.value) == "receiver_power_off_failed: 功放关闭失败"
    assert "192.168.3.94" not in str(exc_info.value)
    assert "secret" not in str(exc_info.value)


async def test_stop_listening_music_tool_hides_generic_pause_failure_details(
    hass, enable_custom_integrations, monkeypatch
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)
    api = await _assist_api(hass, regular)

    async def fail_stop(*args, **kwargs):
        raise HomeAssistantError("pause failed token=secret host=192.168.3.94")

    monkeypatch.setattr(tivoo_llm, "async_stop_listening_music", fail_stop)

    with pytest.raises(HomeAssistantError) as exc_info:
        await api.async_call_tool(
            llm_helpers.ToolInput(tool_name="tivoo__StopListeningMusic", tool_args={})
        )

    assert str(exc_info.value) == "播放失败，请稍后再试"
    assert "192.168.3.94" not in str(exc_info.value)
    assert "secret" not in str(exc_info.value)


async def test_listening_volume_tool_formats_structured_failure_without_raw_cause(
    hass, enable_custom_integrations, monkeypatch
):
    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, regular = await _create_users(hass)
    api = await _assist_api(hass, regular)
    calls = []

    async def fail_router(*args, **kwargs):
        calls.append((args, kwargs))
        try:
            raise RuntimeError("private-url=http://192.168.3.94 token=secret")
        except RuntimeError as raw:
            raise ListeningVolumeFailure(
                "receiver_unavailable", "功放暂时无法连接"
            ) from raw

    monkeypatch.setattr(tivoo_llm, "async_adjust_listening_volume", fail_router)

    with pytest.raises(HomeAssistantError) as exc_info:
        await api.async_call_tool(
            llm_helpers.ToolInput(
                tool_name="tivoo__AdjustListeningVolume",
                tool_args={"direction": "down", "target": "auto"},
            )
        )

    assert str(exc_info.value) == "receiver_unavailable: 功放暂时无法连接"
    assert "192.168.3.94" not in str(exc_info.value)
    assert "secret" not in str(exc_info.value)
    assert len(calls) == 1
