"""B7 cross-layer acceptance for the MPD-Server HA integration."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from custom_components.mpd_server.const import DOMAIN
from custom_components.mpd_server.llm import (
    GetPlaybackContextTool,
    PlayCollectionTool,
    PlaySongTool,
    RandomLibraryPlayTool,
    SearchMusicTool,
)
from custom_components.mpd_server.media_player import MPDServerMediaPlayer
from custom_components.mpd_server.receiver import (
    DENON_ENTITY_ID,
    DENON_MUSIC_SOUND_MODE,
    DENON_MUSIC_SOURCE,
)
from custom_components.tivoo.assist_satellite import AudioSessionCoordinator
from homeassistant.components import conversation, media_player
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.llm import ToolInput
from pytest_homeassistant.common import MockConfigEntry

pytestmark = pytest.mark.enable_socket


@dataclass(frozen=True)
class WireRequest:
    method: str
    path: str
    body: object | None
    query: dict[str, str]
    idempotency_key: str | None


def _song(song_id: str, title: str, artist: str = "Artist One") -> dict:
    return {
        "song_id": song_id,
        "title": title,
        "artists": [artist],
        "album": "Album One",
        "duration": 180.0,
        "availability_status": "AVAILABLE",
    }


def _state(
    *,
    sequence: int = 1,
    song_id: str = "song-current",
    title: str = "Current Song",
    queue_item_id: str = "occ-current",
    token: str = "token-current",
    playback_state: str = "PLAYING",
    queue_revision: int = 9,
) -> dict:
    return {
        "epoch": "epoch-a",
        "sequence": sequence,
        "playback": {
            "song_id": song_id,
            "state": playback_state,
            "playback_context_id": "context-artist",
            "position_seconds": 12.0,
            "autoplay_enabled": True,
            "updated_at": "2026-11-29T12:00:00Z",
        },
        "current_song": _song(song_id, title),
        "playback_observation": {
            "actual_state": playback_state.lower(),
            "control_target": {
                "queue_item_id": queue_item_id,
                "token": token,
            },
            "position_seconds": 12.0,
            "duration_seconds": 180.0,
            "observed_at": "2026-11-29T12:00:00Z",
        },
        "queue": {
            "revision": queue_revision,
            "source_type": "ARTIST",
            "source_id": "artist-1",
            "items": [
                {"position": -1, "queue_item_id": "occ-prev", "song_id": "song-prev"},
                {"position": 0, "queue_item_id": queue_item_id, "song_id": song_id},
                {"position": 1, "queue_item_id": "occ-next", "song_id": "song-next"},
                {
                    "position": 2,
                    "queue_item_id": "occ-pending",
                    "song_id": "song-pending",
                },
            ],
        },
        "hardware_volume": {
            "state": {
                "status": "AVAILABLE",
                "volume_percent": 35,
                "stale": False,
            },
            "last_request": None,
        },
    }


class FakeMPDServer:
    """Minimal authoritative wire fixture; it records semantics, not server logic."""

    def __init__(self) -> None:
        self.state = _state()
        self.requests: list[WireRequest] = []
        self.drop_next_response_once = False
        self.seek_conflict_once = False
        self._websockets: set[web.WebSocketResponse] = set()
        self.ws_connected = asyncio.Event()
        self.search_ids = [f"search-{index}" for index in range(50)]
        self.songs = {
            "song-prev": _song("song-prev", "Previous Song"),
            "song-current": _song("song-current", "Current Song"),
            "song-next": _song("song-next", "Next Song"),
            "song-pending": _song("song-pending", "Pending Song"),
            "song-new": _song("song-new", "New Song"),
            "random-only": _song("random-only", "Random Song", "Another Artist"),
            **{
                song_id: _song(song_id, f"Search Result {index}")
                for index, song_id in enumerate(self.search_ids)
            },
        }

        app = web.Application()
        app.router.add_get("/api/state", self._get_state)
        app.router.add_get("/api/realtime", self._realtime)
        app.router.add_post("/api/playback/next", self._next)
        app.router.add_post("/api/playback/previous", self._ok)
        app.router.add_post("/api/playback/pause", self._ok)
        app.router.add_post("/api/playback/resume", self._ok)
        app.router.add_post("/api/playback/seek", self._seek)
        app.router.add_get("/api/library/search", self._search)
        app.router.add_get("/api/library/search/results", self._search_results)
        app.router.add_get("/api/library/songs", self._list_songs)
        app.router.add_get("/api/library/songs/{song_id}", self._get_song)
        app.router.add_post("/api/library/collections", self._build_collection)
        app.router.add_post("/api/playback/songs/{song_id}/play", self._play_song)
        app.router.add_post("/api/playback/tracks/{song_id}/play", self._start_track)
        app.router.add_post("/api/playback/collections/play", self._play_collection)
        self.app = app

    async def _record(self, request: web.Request) -> WireRequest:
        body = None
        if request.can_read_body:
            body = await request.json()
        item = WireRequest(
            method=request.method,
            path=request.path,
            body=body,
            query=dict(request.query),
            idempotency_key=request.headers.get("Idempotency-Key"),
        )
        self.requests.append(item)
        return item

    async def _get_state(self, request: web.Request) -> web.Response:
        await self._record(request)
        return web.json_response(deepcopy(self.state))

    async def _realtime(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._websockets.add(ws)
        self.ws_connected.set()
        try:
            async for _message in ws:
                pass
        finally:
            self._websockets.discard(ws)
        return ws

    async def push(self, payload: dict) -> None:
        await asyncio.wait_for(self.ws_connected.wait(), timeout=1)
        for ws in tuple(self._websockets):
            await ws.send_json(deepcopy(payload))

    async def _ok(self, request: web.Request) -> web.Response:
        await self._record(request)
        return web.json_response({"status": "ok"})

    async def _next(self, request: web.Request) -> web.Response:
        await self._record(request)
        if self.drop_next_response_once:
            self.drop_next_response_once = False
            transport = request.transport
            if transport is not None:
                transport.close()
            return web.Response(status=200)
        return web.json_response({"status": "ok"})

    async def _seek(self, request: web.Request) -> web.Response:
        await self._record(request)
        if self.seek_conflict_once:
            self.seek_conflict_once = False
            self.state = _state(
                sequence=self.state["sequence"] + 1,
                song_id="song-new",
                title="New Song",
                queue_item_id="occ-new",
                token="token-new",
                queue_revision=self.state["queue"]["revision"] + 1,
            )
            return web.json_response(
                {
                    "error": {
                        "code": "PLAYBACK_TARGET_CONFLICT",
                        "message": "current occurrence changed",
                    }
                },
                status=409,
            )
        return web.json_response({"status": "ok"})

    async def _search(self, request: web.Request) -> web.Response:
        await self._record(request)
        return web.json_response(
            {
                "source_type": "SEARCH",
                "source_id": None,
                "song_ids": list(self.search_ids),
                "unavailable_song_ids": [],
                "random_seed": None,
            }
        )

    async def _search_results(self, request: web.Request) -> web.Response:
        await self._record(request)
        return web.json_response(
            {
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
        )

    async def _get_song(self, request: web.Request) -> web.Response:
        await self._record(request)
        song_id = request.match_info["song_id"]
        song = self.songs.get(song_id)
        if song is None:
            return web.json_response(
                {"error": {"code": "NOT_FOUND", "message": "song not found"}},
                status=404,
            )
        return web.json_response(deepcopy(song))

    async def _list_songs(self, request: web.Request) -> web.Response:
        await self._record(request)
        return web.json_response(
            {
                "items": [
                    {"song_id": "missing", "availability_status": "MISSING"},
                    {"song_id": "random-only", "availability_status": "AVAILABLE"},
                ],
                "count": 2,
            }
        )

    async def _build_collection(self, request: web.Request) -> web.Response:
        item = await self._record(request)
        body = item.body if isinstance(item.body, dict) else {}
        return web.json_response(
            {
                "source_type": body.get("source_type"),
                "source_id": body.get("source_id"),
                "song_ids": ["artist-a", "artist-b", "artist-c"],
                "unavailable_song_ids": [],
                "random_seed": None,
            }
        )

    async def _play_song(self, request: web.Request) -> web.Response:
        await self._record(request)
        song_id = request.match_info["song_id"]
        return web.json_response(
            {
                "queue_item_id": "occ-point",
                "song_id": song_id,
                "position": 0,
                "source": "MANUAL",
                "playback_context_id": "context-point",
            }
        )

    async def _start_track(self, request: web.Request) -> web.Response:
        await self._record(request)
        song_id = request.match_info["song_id"]
        self.state = _state(
            sequence=self.state["sequence"] + 1,
            song_id=song_id,
            title=self.songs[song_id]["title"],
            queue_item_id="occ-random",
            token="token-random",
            queue_revision=self.state["queue"]["revision"] + 1,
        )
        self.state["playback"]["playback_context_id"] = "context-random"
        self.state["queue"] = {
            "revision": self.state["queue"]["revision"],
            "source_type": "TRACK",
            "source_id": song_id,
            "items": [
                {
                    "position": 0,
                    "queue_item_id": "occ-random",
                    "song_id": song_id,
                }
            ],
        }
        return web.json_response(
            {
                "context_id": "context-random",
                "source_type": "TRACK",
                "source_id": song_id,
                "ordered_song_ids": [song_id],
            }
        )

    async def _play_collection(self, request: web.Request) -> web.Response:
        item = await self._record(request)
        body = item.body if isinstance(item.body, dict) else {}
        return web.json_response(
            {
                "song_id": "artist-a",
                "state": "PLAYING",
                "playback_context_id": "context-collection",
                "source_type": body.get("source_type"),
                "source_id": body.get("source_id"),
            }
        )

    def path_requests(self, path: str) -> list[WireRequest]:
        return [item for item in self.requests if item.path == path]


async def _eventually(predicate, attempts: int = 100) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was not reached")


@asynccontextmanager
async def _loaded_runtime(hass):
    wire = FakeMPDServer()
    async with TestServer(wire.app) as server:
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="MPD Server",
            data={
                "host": server.host,
                "port": server.port,
                "name": "MPD Server",
            },
            unique_id="b7-mpd-server",
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        hass.states.async_set(
            DENON_ENTITY_ID,
            "on",
            {
                "source": DENON_MUSIC_SOURCE,
                "sound_mode": DENON_MUSIC_SOUND_MODE,
            },
        )
        try:
            yield wire, server, entry, hass.data[DOMAIN][entry.entry_id]
        finally:
            await hass.config_entries.async_unload(entry.entry_id)


def _tool_input(tool, **args) -> ToolInput:
    return ToolInput(tool_name=tool.name, tool_args=args)


def _entity_id(hass) -> str:
    registry = er.async_get(hass)
    matches = [
        entry.entity_id
        for entry in registry.entities.values()
        if entry.domain == media_player.DOMAIN and entry.platform == DOMAIN
    ]
    assert len(matches) == 1
    return matches[0]


async def test_state_invalidate_refresh_updates_entity_and_stale_snapshot_cannot_regress(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, runtime):
        entity_id = _entity_id(hass)
        await _eventually(lambda: hass.states.get(entity_id) is not None)
        assert hass.states.get(entity_id).attributes["media_title"] == "Current Song"

        wire.state = _state(
            sequence=2,
            song_id="song-new",
            title="New Song",
            queue_item_id="occ-new",
            token="token-new",
            queue_revision=10,
        )
        await wire.push(
            {
                "type": "invalidate",
                "protocol_version": 1,
                "epoch": "epoch-a",
                "sequence": 2,
                "domains": ["playback", "queue"],
                "revisions": {},
            }
        )
        await _eventually(lambda: runtime["coordinator"].snapshot["sequence"] == 2)
        await _eventually(
            lambda: (
                hass.states.get(entity_id).attributes.get("media_title") == "New Song"
            )
        )

        stale = _state(sequence=1, title="Stale Song")
        await wire.push(
            {
                "type": "snapshot",
                "protocol_version": 1,
                "epoch": "epoch-a",
                "sequence": 1,
                "state": stale,
            }
        )
        for _ in range(10):
            await asyncio.sleep(0)

        assert runtime["coordinator"].snapshot["sequence"] == 2
        assert hass.states.get(entity_id).attributes["media_title"] == "New Song"


async def test_next_transport_loss_replays_same_idempotency_key_then_new_call_uses_new_key(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, runtime):
        wire.drop_next_response_once = True
        await asyncio.wait_for(runtime["client"].async_next(), timeout=2)
        await runtime["client"].async_next()

        calls = wire.path_requests("/api/playback/next")
        assert len(calls) == 3
        assert calls[0].idempotency_key
        assert calls[0].idempotency_key == calls[1].idempotency_key
        assert calls[2].idempotency_key
        assert calls[2].idempotency_key != calls[0].idempotency_key


async def test_seek_conflict_does_not_apply_old_seek_to_new_occurrence(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, entry, runtime):
        wire.seek_conflict_once = True
        entity = MPDServerMediaPlayer(
            runtime["coordinator"],
            runtime["client"],
            runtime["receiver_guard"],
            entry_id=entry.entry_id,
            name="Acceptance Player",
        )

        with pytest.raises(HomeAssistantError, match="current track changed"):
            await entity.async_media_seek(42)

        calls = wire.path_requests("/api/playback/seek")
        assert len(calls) == 1
        assert calls[0].body == {
            "seconds": 42,
            "target": {
                "queue_item_id": "occ-current",
                "token": "token-current",
            },
        }
        assert (
            runtime["coordinator"].snapshot["playback_observation"]["control_target"][
                "queue_item_id"
            ]
            == "occ-new"
        )


async def test_search_tool_returns_true_total_three_preview_group_identity_without_queue_mutation(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, _runtime):
        before_revision = wire.state["queue"]["revision"]
        tool = SearchMusicTool()

        result = await tool.async_call(
            hass,
            _tool_input(tool, query="Artist One"),
            SimpleNamespace(),
        )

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
        assert wire.state["queue"]["revision"] == before_revision
        assert not any(item.path.startswith("/api/playback/") for item in wire.requests)


async def test_point_play_tool_uses_song_path_and_never_collection_path(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, _runtime):
        tool = PlaySongTool()

        result = await tool.async_call(
            hass,
            _tool_input(tool, song_id="search-7"),
            SimpleNamespace(context=Context()),
        )

        assert result.data["status"] == "accepted"
        assert result.data["song_id"] == "search-7"
        assert len(wire.path_requests("/api/playback/songs/search-7/play")) == 1
        assert not wire.path_requests("/api/playback/collections/play")
        assert not wire.path_requests("/api/playback/tracks/search-7/play")


async def test_random_library_from_artist_pending_uses_track_start_and_replaces_old_pending(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, _runtime):
        assert wire.state["queue"]["source_type"] == "ARTIST"
        assert [item["song_id"] for item in wire.state["queue"]["items"][1:]] == [
            "song-current",
            "song-next",
            "song-pending",
        ]
        tool = RandomLibraryPlayTool()

        result = await tool.async_call(
            hass,
            _tool_input(tool),
            SimpleNamespace(context=Context()),
        )

        assert result.data == {
            "status": "accepted",
            "song_id": "random-only",
            "playback_context_id": "context-random",
        }
        assert len(wire.path_requests("/api/playback/tracks/random-only/play")) == 1
        assert not wire.path_requests("/api/playback/songs/random-only/play")
        assert wire.state["queue"]["source_type"] == "TRACK"
        assert [item["song_id"] for item in wire.state["queue"]["items"]] == [
            "random-only"
        ]


async def test_scoped_artist_random_stays_one_collection_mutation_and_never_uses_random_library(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, _runtime):
        tool = PlayCollectionTool()

        result = await tool.async_call(
            hass,
            _tool_input(
                tool,
                source_type="ARTIST",
                source_id="artist-1",
                randomize=True,
            ),
            SimpleNamespace(context=Context()),
        )

        assert result.data["status"] == "accepted"
        assert result.data["source_type"] == "ARTIST"
        assert result.data["source_id"] == "artist-1"
        assert result.data["randomize"] is True
        mutations = wire.path_requests("/api/playback/collections/play")
        assert len(mutations) == 1
        assert mutations[0].body == {
            "randomize": True,
            "source_id": "artist-1",
            "source_type": "ARTIST",
        }
        assert not any(
            item.path.startswith("/api/playback/tracks/") for item in wire.requests
        )


async def test_playback_context_tool_uses_authoritative_snapshot_only_and_is_bounded(
    hass, enable_custom_integrations
) -> None:
    async with _loaded_runtime(hass) as (_wire, _server, _entry, _runtime):
        tool = GetPlaybackContextTool()

        result = await tool.async_call(
            hass,
            _tool_input(tool),
            SimpleNamespace(),
        )

        assert result.data == {
            "state": "PLAYING",
            "current": {
                "song_id": "song-current",
                "title": "Current Song",
                "artists": ["Artist One"],
                "album": "Album One",
            },
            "previous": {
                "song_id": "song-prev",
                "title": "Previous Song",
                "artists": ["Artist One"],
                "album": "Album One",
            },
            "next": {
                "song_id": "song-next",
                "title": "Next Song",
                "artists": ["Artist One"],
                "album": "Album One",
            },
            "queue_position": 2,
            "queue_count": 4,
            "remaining": 2,
        }
        assert "queue" not in result.data


async def test_tivoo_exact_next_uses_standard_media_player_and_returns_local_ack_path(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, _runtime):
        entity_id = _entity_id(hass)
        await _eventually(lambda: hass.states.get(entity_id) is not None)
        hass.states.async_set(
            DENON_ENTITY_ID,
            "on",
            {
                "source": DENON_MUSIC_SOURCE,
                "sound_mode": DENON_MUSIC_SOUND_MODE,
            },
        )
        pipeline = Mock(side_effect=AssertionError("Qwen/local pipeline must not run"))
        monkeypatch.setattr(
            "custom_components.tivoo.assist_satellite.async_get_pipeline",
            pipeline,
        )
        coordinator = SimpleNamespace(entity=SimpleNamespace(hass=hass))
        turn = SimpleNamespace(
            transcript="下一首",
            context=Context(),
            local_pipeline_id="unused",
        )

        result = await AudioSessionCoordinator._async_route_local_transcript(
            coordinator, turn
        )

        assert result.handled is True
        assert result.response_type == "action_done"
        assert result.speech == ""
        pipeline.assert_not_called()
        calls = wire.path_requests("/api/playback/next")
        assert len(calls) == 1
        assert calls[0].idempotency_key


def _install_local_miss_context(monkeypatch):
    pipeline = SimpleNamespace(
        language="zh-CN",
        conversation_language="zh-CN",
        conversation_engine="conversation.qwen",
        prefer_local_intents=True,
    )
    monkeypatch.setattr(
        "custom_components.tivoo.assist_satellite.async_get_pipeline",
        lambda _hass, _pipeline_id: pipeline,
    )

    @contextmanager
    def session_cm(*_args, **_kwargs):
        yield SimpleNamespace(conversation_id="b7-local-route")

    @contextmanager
    def log_cm(*_args, **_kwargs):
        yield SimpleNamespace()

    monkeypatch.setattr(chat_session, "async_get_chat_session", session_cm)
    monkeypatch.setattr(conversation, "async_get_chat_log", log_cm)
    monkeypatch.setattr(conversation, "async_prepare_intents", AsyncMock())
    sentence = AsyncMock(return_value=None)
    local = AsyncMock(return_value=None)
    monkeypatch.setattr(conversation, "async_handle_sentence_triggers", sentence)
    monkeypatch.setattr(conversation, "async_handle_intents", local)
    return sentence, local


async def test_tivoo_complex_conditional_next_is_unhandled_for_qwen_path(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    async with _loaded_runtime(hass) as (wire, _server, _entry, _runtime):
        sentence, local = _install_local_miss_context(monkeypatch)
        coordinator = SimpleNamespace(
            entity=SimpleNamespace(
                hass=hass,
                runtime=_runtime,
                registry_entry=None,
                entity_id="assist_satellite.tivoo",
            )
        )
        turn = SimpleNamespace(
            transcript="下一首如果还是这个歌手就再跳一个",
            context=Context(),
            local_pipeline_id="pipeline-local",
        )

        result = await AudioSessionCoordinator._async_route_local_transcript(
            coordinator, turn
        )

        assert result.handled is False
        assert result.speech == ""
        assert result.response_type is None
        sentence.assert_awaited_once()
        local.assert_awaited_once()
        assert not any(item.path.startswith("/api/playback/") for item in wire.requests)
