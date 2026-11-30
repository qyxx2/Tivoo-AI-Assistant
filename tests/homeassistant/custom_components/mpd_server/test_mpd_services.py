"""B4 tests for bounded MPD-Server search and playback services."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

import pytest
import voluptuous as vol
from custom_components.mpd_server.const import DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

SEARCH_IDS = [f"song-{index}" for index in range(50)]


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.search_payload: dict[str, Any] = {
            "source_type": "SEARCH",
            "source_id": None,
            "song_ids": list(SEARCH_IDS),
            "unavailable_song_ids": [],
            "random_seed": None,
        }
        self.search_results_payload: dict[str, Any] = {
            "groups": [
                {
                    "kind": "artists",
                    "source_id": "artist-1",
                    "name": "Artist One",
                    "song_ids": list(SEARCH_IDS),
                }
            ],
            "song_ids": [],
        }
        self.songs: dict[str, dict[str, Any]] = {
            song_id: {
                "song_id": song_id,
                "title": f"Title {index}",
                "artists": ["Artist One"],
                "album": "Album One",
                "file_uri": f"file:///{song_id}.flac",
                "lyrics": "must not leak",
                "availability_status": "AVAILABLE",
            }
            for index, song_id in enumerate(SEARCH_IDS)
        }
        self.collection_payload: dict[str, Any] = {
            "source_type": "ARTIST",
            "source_id": "artist-1",
            "song_ids": ["song-1", "song-2"],
            "unavailable_song_ids": [],
            "random_seed": None,
        }
        self.play_song_payload: dict[str, Any] = {
            "queue_item_id": "queue-1",
            "song_id": "song-2",
            "position": 0,
            "source": "MANUAL",
            "playback_context_id": "context-old",
        }
        self.play_collection_payload: dict[str, Any] = {
            "song_id": "song-1",
            "state": "PLAYING",
            "playback_context_id": "context-collection",
            "position_seconds": 0.0,
            "autoplay_enabled": True,
            "updated_at": "2026-11-29T12:00:00Z",
        }
        self.list_songs_payload: dict[str, Any] = {"items": [], "count": 0}
        self.start_track_payload: dict[str, Any] = {
            "context_id": "context-random",
            "source_type": "TRACK",
            "source_id": "song-b",
            "ordered_song_ids": ["song-b"],
            "random_seed": None,
        }

    async def async_search(self, query: str) -> dict[str, Any]:
        self.calls.append(("search", query))
        return deepcopy(self.search_payload)

    async def async_search_results(self, query: str) -> dict[str, Any]:
        self.calls.append(("search_results", query))
        return deepcopy(self.search_results_payload)

    async def async_get_song(self, song_id: str) -> dict[str, Any]:
        self.calls.append(("get_song", song_id))
        return deepcopy(self.songs[song_id])

    async def async_play_song(self, song_id: str) -> dict[str, Any]:
        self.calls.append(("play_song", song_id))
        payload = deepcopy(self.play_song_payload)
        payload["song_id"] = song_id
        return payload

    async def async_build_collection(
        self,
        source_type: str,
        *,
        source_id: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("build_collection", (source_type, source_id, query)))
        payload = deepcopy(self.collection_payload)
        payload["source_type"] = source_type
        payload["source_id"] = source_id
        return payload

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
        return deepcopy(self.play_collection_payload)

    async def async_list_songs(self) -> dict[str, Any]:
        self.calls.append(("list_songs", None))
        return deepcopy(self.list_songs_payload)

    async def async_start_track(self, song_id: str) -> dict[str, Any]:
        self.calls.append(("start_track", song_id))
        payload = deepcopy(self.start_track_payload)
        payload["source_id"] = song_id
        payload["ordered_song_ids"] = [song_id]
        return payload


class FakeGuard:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls: list[Context | None] = []
        self.error = error

    async def async_prepare(self, *, context: Context | None = None) -> None:
        self.calls.append(context)
        if self.error is not None:
            raise self.error


async def test_search_uses_canonical_total_bounded_preview_and_real_groups() -> None:
    from custom_components.mpd_server.services import async_search_music

    client = FakeClient()

    result = await async_search_music(client, "  Artist One  ", 3)

    assert result["query"] == "Artist One"
    assert result["total"] == 50
    assert result["has_more"] is True
    assert [item["song_id"] for item in result["preview"]] == SEARCH_IDS[:3]
    assert result["preview"][0] == {
        "song_id": "song-0",
        "title": "Title 0",
        "artists": ["Artist One"],
        "album": "Album One",
    }
    assert result["groups"] == [
        {
            "kind": "artists",
            "source_id": "artist-1",
            "name": "Artist One",
            "song_count": 50,
        }
    ]
    assert "song_ids" not in result["groups"][0]
    assert [call for call in client.calls if call[0] == "get_song"] == [
        ("get_song", "song-0"),
        ("get_song", "song-1"),
        ("get_song", "song-2"),
    ]
    assert not any(
        call[0] in {"play_song", "play_collection", "start_track"}
        for call in client.calls
    )


@pytest.mark.parametrize(
    ("query", "preview_limit"),
    [("", 3), ("   ", 3), ("ok", 0), ("ok", 6)],
)
async def test_search_rejects_invalid_query_or_preview_limit(
    query: str, preview_limit: int
) -> None:
    from custom_components.mpd_server.services import async_search_music

    with pytest.raises(ValueError):
        await async_search_music(FakeClient(), query, preview_limit)


async def test_play_song_validates_before_guard_and_blocks_mutation_on_guard_failure() -> (
    None
):
    from custom_components.mpd_server.services import async_play_song

    client = FakeClient()
    guard = FakeGuard(error=HomeAssistantError("prepare failed"))

    with pytest.raises(ValueError, match="song_id must be a non-empty string"):
        await async_play_song(client, guard, "   ")
    assert guard.calls == []
    assert client.calls == []

    context = Context()
    with pytest.raises(HomeAssistantError, match="prepare failed"):
        await async_play_song(client, guard, "song-2", context=context)
    assert guard.calls == [context]
    assert client.calls == []


async def test_play_song_guards_then_uses_normal_song_play() -> None:
    from custom_components.mpd_server.services import async_play_song

    client = FakeClient()
    guard = FakeGuard()
    context = Context()

    result = await async_play_song(client, guard, "song-2", context=context)

    assert guard.calls == [context]
    assert client.calls == [("play_song", "song-2")]
    assert result == {
        "status": "accepted",
        "song_id": "song-2",
        "queue_item_id": "queue-1",
        "playback_context_id": "context-old",
    }


@pytest.mark.parametrize(
    ("source_type", "source_id", "query"),
    [
        ("LIBRARY", None, None),
        ("SONGS", None, None),
        ("YEAR", "2026", None),
        ("ARTIST", None, None),
        ("ARTIST", "artist-1", "query"),
        ("SEARCH", None, None),
        ("SEARCH", "artist-1", "query"),
        ("FAVORITES", "unexpected", None),
    ],
)
async def test_play_collection_rejects_non_v1_or_invalid_argument_shapes(
    source_type: str, source_id: str | None, query: str | None
) -> None:
    from custom_components.mpd_server.services import async_play_collection

    with pytest.raises(ValueError):
        await async_play_collection(
            FakeClient(),
            FakeGuard(),
            source_type,
            source_id=source_id,
            query=query,
        )


@pytest.mark.parametrize(
    ("source_type", "source_id", "query"),
    [
        ("ARTIST", "artist-1", None),
        ("ALBUM", "album-1", None),
        ("PLAYLIST", "playlist-1", None),
        ("GENRE", "genre-1", None),
        ("TAG", "tag-1", None),
        ("FAVORITES", None, None),
        ("SEARCH", None, "Artist One"),
    ],
)
async def test_play_collection_accepts_each_v1_argument_shape(
    source_type: str,
    source_id: str | None,
    query: str | None,
) -> None:
    from custom_components.mpd_server.services import async_play_collection

    client = FakeClient()
    guard = FakeGuard()
    context = Context()

    result = await async_play_collection(
        client,
        guard,
        source_type,
        source_id=source_id,
        query=query,
        context=context,
    )

    assert guard.calls == [context]
    assert client.calls == [
        ("build_collection", (source_type, source_id, query)),
        ("play_collection", (source_type, source_id, query, False)),
    ]
    assert result["status"] == "accepted"
    assert result["source_type"] == source_type
    if source_id is not None:
        assert result["source_id"] == source_id
    if query is not None:
        assert result["query"] == query


async def test_empty_collection_preflight_returns_no_match_without_mutation() -> None:
    from custom_components.mpd_server.services import async_play_collection

    client = FakeClient()
    guard = FakeGuard()
    client.collection_payload["song_ids"] = []

    result = await async_play_collection(client, guard, "ARTIST", source_id="artist-1")

    assert result == {
        "status": "no_match",
        "source_type": "ARTIST",
        "source_id": "artist-1",
        "randomize": False,
    }
    assert guard.calls == []
    assert client.calls == [
        ("build_collection", ("ARTIST", "artist-1", None)),
    ]


async def test_nonempty_collection_is_played_once_with_scope_and_randomize() -> None:
    from custom_components.mpd_server.services import async_play_collection

    client = FakeClient()
    guard = FakeGuard()
    context = Context()

    result = await async_play_collection(
        client,
        guard,
        "ARTIST",
        source_id="artist-1",
        randomize=True,
        context=context,
    )

    assert guard.calls == [context]
    assert client.calls == [
        ("build_collection", ("ARTIST", "artist-1", None)),
        ("play_collection", ("ARTIST", "artist-1", None, True)),
    ]
    assert result == {
        "status": "accepted",
        "source_type": "ARTIST",
        "source_id": "artist-1",
        "randomize": True,
        "song_id": "song-1",
        "playback_context_id": "context-collection",
        "playback_state": "PLAYING",
    }


async def test_random_library_filters_available_and_starts_new_track_context() -> None:
    from custom_components.mpd_server.services import async_random_library_play

    client = FakeClient()
    guard = FakeGuard()
    context = Context()
    client.list_songs_payload = {
        "items": [
            {"song_id": "song-a", "availability_status": "MISSING"},
            {"song_id": "song-b", "availability_status": "AVAILABLE"},
            {"song_id": "song-c", "availability_status": "UNREADABLE"},
            {"song_id": "song-d", "availability_status": "AVAILABLE"},
        ],
        "count": 4,
    }

    result = await async_random_library_play(
        client,
        guard,
        chooser=lambda candidates: (
            "song-b" if list(candidates) == ["song-b", "song-d"] else "wrong"
        ),
        context=context,
    )

    assert guard.calls == [context]
    assert client.calls == [
        ("list_songs", None),
        ("start_track", "song-b"),
    ]
    assert result == {
        "status": "accepted",
        "song_id": "song-b",
        "playback_context_id": "context-random",
    }


async def test_random_library_empty_available_set_has_no_mutation() -> None:
    from custom_components.mpd_server.services import async_random_library_play

    client = FakeClient()
    guard = FakeGuard()
    client.list_songs_payload = {
        "items": [
            {"song_id": "song-a", "availability_status": "MISSING"},
            {"song_id": "song-b", "availability_status": "UNREADABLE"},
        ],
        "count": 2,
    }

    result = await async_random_library_play(client, guard)

    assert result == {"status": "no_match"}
    assert guard.calls == []
    assert client.calls == [("list_songs", None)]


async def test_public_services_use_only_runtime_and_return_bounded_responses(
    hass: HomeAssistant,
) -> None:
    from custom_components.mpd_server.services import register_services

    client = FakeClient()
    hass.data[DOMAIN] = {"entry-1": {"client": client}}
    register_services(hass)

    result = await hass.services.async_call(
        DOMAIN,
        "search",
        {"query": "Artist One"},
        blocking=True,
        return_response=True,
    )

    assert result is not None
    assert result["total"] == 50
    assert len(result["preview"]) == 3


async def test_play_song_service_uses_runtime_guard_and_preserves_context(
    hass: HomeAssistant,
) -> None:
    from custom_components.mpd_server.services import register_services

    client = FakeClient()
    guard = FakeGuard()
    hass.data[DOMAIN] = {"entry-1": {"client": client, "receiver_guard": guard}}
    register_services(hass)
    context = Context()

    result = await hass.services.async_call(
        DOMAIN,
        "play_song",
        {"song_id": "song-2"},
        blocking=True,
        return_response=True,
        context=context,
    )

    assert result is not None
    assert result["song_id"] == "song-2"
    assert guard.calls == [context]
    assert client.calls == [("play_song", "song-2")]


async def test_public_service_refuses_when_no_entry_is_loaded(
    hass: HomeAssistant,
) -> None:
    from custom_components.mpd_server.services import register_services

    register_services(hass)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "play_song",
            {"song_id": "song-1"},
            blocking=True,
            return_response=True,
        )


async def test_public_service_refuses_ambiguous_multiple_loaded_entries(
    hass: HomeAssistant,
) -> None:
    from custom_components.mpd_server.services import register_services

    hass.data[DOMAIN] = {
        "entry-1": {"client": FakeClient()},
        "entry-2": {"client": FakeClient()},
    }
    register_services(hass)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "play_song",
            {"song_id": "song-1"},
            blocking=True,
            return_response=True,
        )


async def test_play_collection_service_schema_rejects_non_v1_source_type(
    hass: HomeAssistant,
) -> None:
    from custom_components.mpd_server.services import register_services

    hass.data[DOMAIN] = {"entry-1": {"client": FakeClient()}}
    register_services(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "play_collection",
            {"source_type": "LIBRARY"},
            blocking=True,
            return_response=True,
        )


async def test_entry_lifecycle_registers_and_removes_public_services(
    hass: HomeAssistant,
    enable_custom_integrations,
    monkeypatch,
) -> None:
    class RuntimeClient:
        def __init__(self, session, host: str, port: int) -> None:
            del session, host, port

        async def async_get_state(self) -> dict[str, Any]:
            return {
                "epoch": "epoch-service-lifecycle",
                "sequence": 1,
                "playback": {"state": "STOPPED"},
            }

        async def async_realtime_messages(self):
            await asyncio.Event().wait()
            if False:
                yield {}

    monkeypatch.setattr("custom_components.mpd_server.MPDServerClient", RuntimeClient)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom Music",
        data={"host": "mpd.local", "port": 8000, "name": "Bedroom Music"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert hass.services.has_service(DOMAIN, "search")
    assert hass.services.has_service(DOMAIN, "play_song")
    assert hass.services.has_service(DOMAIN, "play_collection")
    assert not hass.services.has_service(DOMAIN, "random_library_play")

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "search")
    assert not hass.services.has_service(DOMAIN, "play_song")
    assert not hass.services.has_service(DOMAIN, "play_collection")
