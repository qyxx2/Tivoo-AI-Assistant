"""B5 tests for bounded MPD-Server Assist LLM tools."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

import pytest
from custom_components.mpd_server.client import MPDServerError
from custom_components.mpd_server.const import DOMAIN
from custom_components.mpd_server.receiver import ReceiverFailure
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components.mcp_server.server import async_get_api_instance
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import llm as llm_helpers
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

TOOL_NAMES = {
    "mpd_server__get_playback_context",
    "mpd_server__search_music",
    "mpd_server__play_song",
    "mpd_server__play_collection",
    "mpd_server__random_library_play",
}


def _song(song_id: str, title: str) -> dict[str, Any]:
    return {
        "song_id": song_id,
        "title": title,
        "file_uri": f"file:///{song_id}.flac",
        "artists": ["Artist One"],
        "album_id": "album-1",
        "album": "Album One",
        "album_artists": ["Artist One"],
        "track_number": 1,
        "disc_number": 1,
        "year": 2026,
        "date": "2026",
        "genres": ["Pop"],
        "tag_names": [],
        "duration": 180.0,
        "lyrics": "must not leak",
        "lyrics_format": "text",
        "lyrics_source": "embedded",
        "lyrics_status": "AVAILABLE",
        "bit_depth": 24,
        "sample_rate_hz": 96000,
        "channel_count": 2,
        "codec": "FLAC",
        "metadata_status": "READY",
        "last_scanned_at": "2026-11-29T12:00:00Z",
        "file_size": 123,
        "file_mtime_ns": 456,
        "content_hash": "hash",
        "availability_status": "AVAILABLE",
        "last_seen_at": "2026-11-29T12:00:00Z",
        "artwork": None,
    }


def _snapshot() -> dict[str, Any]:
    items = [
        {
            "queue_item_id": f"item-{position}",
            "song_id": f"song-{position}",
            "position": position,
            "source": "MANUAL",
            "playback_context_id": "context-1",
        }
        for position in (-2, -1, 0, 1, 2)
    ]
    return {
        "epoch": "epoch-a",
        "sequence": 7,
        "captured_at": "2026-11-29T12:00:00Z",
        "revisions": {"library": 1, "playlist": 1},
        "playback": {
            "song_id": "song-0",
            "state": "PLAYING",
            "playback_context_id": "context-1",
            "position_seconds": 12.5,
            "autoplay_enabled": True,
            "updated_at": "2026-11-29T12:00:00Z",
        },
        "current_song": _song("song-0", "Current Song"),
        "queue": {"revision": 3, "items": items},
        "playback_observation": {},
        "hardware_volume": {"state": {"status": "AVAILABLE", "volume_percent": 30}},
    }


class FakeClient:
    def __init__(self) -> None:
        self.state = _snapshot()
        self.calls: list[tuple[str, Any]] = []
        self.songs = {
            "song--1": _song("song--1", "Previous Song"),
            "song-1": _song("song-1", "Next Song"),
        }
        self.search_ids = [f"search-{index}" for index in range(50)]
        self.search_songs = {
            song_id: _song(song_id, f"Search Result {index}")
            for index, song_id in enumerate(self.search_ids)
        }
        self.play_song_error: MPDServerError | None = None

    async def async_get_state(self) -> dict[str, Any]:
        self.calls.append(("get_state", None))
        return deepcopy(self.state)

    async def async_realtime_messages(self):
        await asyncio.Event().wait()
        if False:
            yield {}

    async def async_get_song(self, song_id: str) -> dict[str, Any]:
        self.calls.append(("get_song", song_id))
        source = self.search_songs if song_id in self.search_songs else self.songs
        return deepcopy(source[song_id])

    async def async_search(self, query: str) -> dict[str, Any]:
        self.calls.append(("search", query))
        return {"source_type": "SEARCH", "song_ids": list(self.search_ids)}

    async def async_search_results(self, query: str) -> dict[str, Any]:
        self.calls.append(("search_results", query))
        return {
            "groups": [
                {
                    "kind": "artists",
                    "source_id": "artist-1",
                    "name": "Artist One",
                    "song_ids": list(self.search_ids),
                }
            ],
            "song_ids": [],
        }

    async def async_play_song(self, song_id: str) -> dict[str, Any]:
        self.calls.append(("play_song", song_id))
        if self.play_song_error is not None:
            raise self.play_song_error
        return {
            "queue_item_id": "queue-selected",
            "song_id": song_id,
            "position": 0,
            "source": "MANUAL",
            "playback_context_id": "context-song",
        }

    async def async_build_collection(
        self,
        source_type: str,
        *,
        source_id: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("build_collection", (source_type, source_id, query)))
        return {
            "source_type": source_type,
            "source_id": source_id,
            "song_ids": ["song-a", "song-b"],
        }

    async def async_play_collection(
        self,
        source_type: str,
        *,
        source_id: str | None = None,
        query: str | None = None,
        randomize: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(
            ("play_collection", (source_type, source_id, query, randomize))
        )
        return {
            "song_id": "song-a",
            "state": "PLAYING",
            "playback_context_id": "context-collection",
        }

    async def async_list_songs(self) -> dict[str, Any]:
        self.calls.append(("list_songs", None))
        return {
            "items": [
                {"song_id": "missing", "availability_status": "MISSING"},
                {"song_id": "random-a", "availability_status": "AVAILABLE"},
            ],
            "count": 2,
        }

    async def async_start_track(self, song_id: str) -> dict[str, Any]:
        self.calls.append(("start_track", song_id))
        return {
            "context_id": "context-random",
            "source_type": "TRACK",
            "source_id": song_id,
            "ordered_song_ids": [song_id],
        }


class FakeGuard:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls: list[Context | None] = []
        self.error = error

    async def async_prepare(self, *, context: Context | None = None) -> None:
        self.calls.append(context)
        if self.error is not None:
            raise self.error


async def _setup_llm(hass) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "llm", {})
    await hass.async_block_till_done()


async def _create_users(hass):
    admin = await hass.auth.async_create_user("mpd_admin", group_ids=[GROUP_ID_ADMIN])
    regular = await hass.auth.async_create_user("mpd_member", group_ids=[GROUP_ID_USER])
    return admin, regular


def _llm_context(user):
    return llm_helpers.LLMContext(
        platform="mcp_server",
        context=Context(user_id=user.id),
        language="en",
        assistant="mcp_server",
        device_id=None,
    )


async def _assist_api(hass, user):
    return await async_get_api_instance(
        hass,
        llm_helpers.LLM_API_ASSIST,
        _llm_context(user),
        read_only=False,
    )


async def _loaded_entry(
    hass, monkeypatch, client: FakeClient, guard: FakeGuard | None = None
):
    monkeypatch.setattr(
        "custom_components.mpd_server.MPDServerClient", lambda *_: client
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MPD Server",
        data={"host": "mpd.local", "port": 8000, "name": "MPD Server"},
        unique_id="mpd-server-test",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    hass.data[DOMAIN][entry.entry_id]["receiver_guard"] = guard or FakeGuard()
    return entry


async def test_assist_discovers_exact_tools_only_while_entry_is_loaded(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    await _setup_llm(hass)
    admin, regular = await _create_users(hass)

    before = await _assist_api(hass, regular)
    assert TOOL_NAMES.isdisjoint({tool.name for tool in before.tools})

    client = FakeClient()
    entry = await _loaded_entry(hass, monkeypatch, client)
    api = await _assist_api(hass, regular)
    tools = {tool.name: tool for tool in api.tools if tool.name in TOOL_NAMES}
    assert set(tools) == TOOL_NAMES
    context_description = tools["mpd_server__get_playback_context"].description.lower()
    search_description = tools["mpd_server__search_music"].description.lower()
    play_song_description = tools["mpd_server__play_song"].description.lower()
    play_collection_description = tools[
        "mpd_server__play_collection"
    ].description.lower()
    assert "standard media_player next/previous" in context_description
    assert "read this context again" in context_description
    assert "do not read a third time" in context_description
    assert "authoritative playable library search" in search_description
    assert "generic web search" in search_description
    assert "preserve the user's search phrase" in search_description
    assert "conditional next/previous/skip" in search_description
    assert (
        "not a substitute for standard media_player next/previous/skip"
        in play_song_description
    )
    assert "conditional next/previous/skip" in play_collection_description
    for name, tool in tools.items():
        assert tool.integration == DOMAIN
        assert tool.annotations.destructive is False
        assert tool.annotations.open_world is False
        if name in {
            "mpd_server__get_playback_context",
            "mpd_server__search_music",
        }:
            assert tool.annotations.read_only is True
            assert tool.annotations.idempotent is True
        else:
            assert tool.annotations.read_only is False
            assert tool.annotations.idempotent is False

    management = await async_get_api_instance(
        hass,
        llm_helpers.LLM_API_HOME_ASSISTANT,
        _llm_context(admin),
        read_only=False,
    )
    assert TOOL_NAMES.isdisjoint({tool.name for tool in management.tools})
    with pytest.raises(Unauthorized):
        await async_get_api_instance(
            hass,
            llm_helpers.LLM_API_HOME_ASSISTANT,
            _llm_context(regular),
            read_only=False,
        )

    assert await hass.config_entries.async_unload(entry.entry_id)
    after = await _assist_api(hass, regular)
    assert TOOL_NAMES.isdisjoint({tool.name for tool in after.tools})


async def test_playback_context_is_bounded_and_uses_nearest_occurrences(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    await _setup_llm(hass)
    _, regular = await _create_users(hass)
    client = FakeClient()
    await _loaded_entry(hass, monkeypatch, client)

    api = await _assist_api(hass, regular)
    result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="mpd_server__get_playback_context", tool_args={}
        )
    )

    assert result.error is False
    assert result.data == {
        "state": "PLAYING",
        "current": {
            "song_id": "song-0",
            "title": "Current Song",
            "artists": ["Artist One"],
            "album": "Album One",
        },
        "previous": {
            "song_id": "song--1",
            "title": "Previous Song",
            "artists": ["Artist One"],
            "album": "Album One",
        },
        "next": {
            "song_id": "song-1",
            "title": "Next Song",
            "artists": ["Artist One"],
            "album": "Album One",
        },
        "queue_position": 3,
        "queue_count": 5,
        "remaining": 2,
    }
    assert [call for call in client.calls if call[0] == "get_song"] == [
        ("get_song", "song--1"),
        ("get_song", "song-1"),
    ]
    assert "queue" not in result.data
    assert "lyrics" not in repr(result.data)


async def test_playback_context_without_current_does_not_guess_current_or_position(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    await _setup_llm(hass)
    _, regular = await _create_users(hass)
    client = FakeClient()
    client.state["current_song"] = None
    client.state["playback"]["song_id"] = None
    await _loaded_entry(hass, monkeypatch, client)

    api = await _assist_api(hass, regular)
    result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="mpd_server__get_playback_context", tool_args={}
        )
    )

    assert result.data["current"] is None
    assert result.data["queue_position"] is None


async def test_search_tool_preserves_true_total_bounded_preview_and_group_identity(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    await _setup_llm(hass)
    _, regular = await _create_users(hass)
    client = FakeClient()
    await _loaded_entry(hass, monkeypatch, client)

    api = await _assist_api(hass, regular)
    result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="mpd_server__search_music",
            tool_args={"query": "Artist One"},
        )
    )

    assert result.error is False
    assert result.data["total"] == 50
    assert len(result.data["preview"]) == 3
    assert result.data["has_more"] is True
    assert result.data["groups"] == [
        {
            "kind": "artists",
            "source_id": "artist-1",
            "name": "Artist One",
            "song_count": 50,
        }
    ]
    assert "song_ids" not in repr(result.data["groups"])
    assert "lyrics" not in repr(result.data)


async def test_play_song_tool_uses_runtime_guard_with_exact_llm_context(hass) -> None:
    from custom_components.mpd_server.llm import PlaySongTool

    client = FakeClient()
    guard = FakeGuard()
    hass.data[DOMAIN] = {
        "entry-1": {"client": client, "coordinator": object(), "receiver_guard": guard}
    }
    context = Context(user_id="user-1")
    llm_context = llm_helpers.LLMContext(
        platform="mcp_server",
        context=context,
        language="en",
        assistant="mcp_server",
        device_id=None,
    )

    result = await PlaySongTool().async_call(
        hass,
        llm_helpers.ToolInput(
            tool_name="mpd_server__play_song", tool_args={"song_id": "song-selected"}
        ),
        llm_context,
    )

    assert result.data["song_id"] == "song-selected"
    assert guard.calls == [context]
    assert ("play_song", "song-selected") in client.calls


async def test_play_song_tool_receiver_failure_is_safe_and_blocks_client(hass) -> None:
    from custom_components.mpd_server.llm import PlaySongTool

    client = FakeClient()
    failure = ReceiverFailure("receiver_unavailable", "功放暂时无法连接")
    failure.diagnostic = "do-not-leak"
    guard = FakeGuard(error=failure)
    hass.data[DOMAIN] = {
        "entry-1": {"client": client, "coordinator": object(), "receiver_guard": guard}
    }
    context = Context(user_id="user-1")
    llm_context = llm_helpers.LLMContext(
        platform="mcp_server",
        context=context,
        language="en",
        assistant="mcp_server",
        device_id=None,
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await PlaySongTool().async_call(
            hass,
            llm_helpers.ToolInput(
                tool_name="mpd_server__play_song",
                tool_args={"song_id": "song-selected"},
            ),
            llm_context,
        )

    assert str(exc_info.value) == "receiver_unavailable: 功放暂时无法连接"
    assert "do-not-leak" not in str(exc_info.value)
    assert guard.calls == [context]
    assert not any(call[0] == "play_song" for call in client.calls)


async def test_play_tools_reuse_existing_helpers_and_keep_random_library_distinct(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    await _setup_llm(hass)
    _, regular = await _create_users(hass)
    client = FakeClient()
    guard = FakeGuard()
    await _loaded_entry(hass, monkeypatch, client, guard)
    api = await _assist_api(hass, regular)

    song_result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="mpd_server__play_song", tool_args={"song_id": "song-selected"}
        )
    )
    collection_result = await api.async_call_tool(
        llm_helpers.ToolInput(
            tool_name="mpd_server__play_collection",
            tool_args={
                "source_type": "ARTIST",
                "source_id": "artist-1",
                "randomize": True,
            },
        )
    )
    random_result = await api.async_call_tool(
        llm_helpers.ToolInput(tool_name="mpd_server__random_library_play", tool_args={})
    )

    assert song_result.data["song_id"] == "song-selected"
    assert collection_result.data["source_type"] == "ARTIST"
    assert collection_result.data["source_id"] == "artist-1"
    assert collection_result.data["randomize"] is True
    assert random_result.data == {
        "status": "accepted",
        "song_id": "random-a",
        "playback_context_id": "context-random",
    }
    assert ("play_song", "song-selected") in client.calls
    assert (
        "play_collection",
        ("ARTIST", "artist-1", None, True),
    ) in client.calls
    assert ("start_track", "random-a") in client.calls
    assert len(guard.calls) == 3
    assert guard.calls[0] is guard.calls[1] is guard.calls[2]
    assert guard.calls[0] is api.llm_context.context


@pytest.mark.parametrize(
    "tool_args",
    [
        {"source_type": "LIBRARY"},
        {"source_type": "ARTIST", "query": "Artist One"},
        {"source_type": "SEARCH", "source_id": "artist-1"},
        {"source_type": "FAVORITES", "source_id": "artist-1"},
    ],
)
async def test_play_collection_rejects_out_of_scope_or_invalid_identity_shapes(
    hass, enable_custom_integrations, monkeypatch, tool_args
) -> None:
    await _setup_llm(hass)
    _, regular = await _create_users(hass)
    client = FakeClient()
    await _loaded_entry(hass, monkeypatch, client)
    api = await _assist_api(hass, regular)
    assert "mpd_server__play_collection" in {tool.name for tool in api.tools}

    with pytest.raises(HomeAssistantError):
        await api.async_call_tool(
            llm_helpers.ToolInput(
                tool_name="mpd_server__play_collection", tool_args=tool_args
            )
        )
    assert not any(call[0] == "play_collection" for call in client.calls)


async def test_helper_server_error_is_exposed_as_tool_error_not_success_text(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    await _setup_llm(hass)
    _, regular = await _create_users(hass)
    client = FakeClient()
    client.play_song_error = MPDServerError(
        404, "PLAYBACK_REQUEST_INVALID", "song is unavailable", {"song_id": "gone"}
    )
    await _loaded_entry(hass, monkeypatch, client)
    api = await _assist_api(hass, regular)

    with pytest.raises(HomeAssistantError, match="PLAYBACK_REQUEST_INVALID"):
        await api.async_call_tool(
            llm_helpers.ToolInput(
                tool_name="mpd_server__play_song", tool_args={"song_id": "gone"}
            )
        )
