"""Bounded Home Assistant Assist LLM tools for MPD-Server."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)

from .client import MPDServerClient, MPDServerError
from .const import DOMAIN
from .coordinator import MPDServerCoordinator
from .receiver import DenonPlaybackGuard, ReceiverFailure
from .services import (
    V1_COLLECTION_TYPES,
    async_play_collection,
    async_play_song,
    async_random_library_play,
    async_search_music,
)


def _schema(fields: dict) -> probatio.Schema:
    return probatio.Schema(fields, extra=probatio.PREVENT_EXTRA)


def _strict_integer(value: object) -> int:
    if type(value) is not int:
        raise probatio.Invalid("value must be an integer")
    return value


def _annotations(*, read_only: bool) -> ToolAnnotations:
    return ToolAnnotations(
        read_only=read_only,
        destructive=False,
        idempotent=read_only,
        open_world=False,
    )


def _single_runtime(hass: HomeAssistant) -> Mapping[str, Any]:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict) or len(domain_data) != 1:
        count = len(domain_data) if isinstance(domain_data, dict) else 0
        raise HomeAssistantError(
            f"{DOMAIN} tool requires exactly one loaded config entry; found {count}"
        )
    runtime = next(iter(domain_data.values()))
    if not isinstance(runtime, Mapping):
        raise HomeAssistantError("MPD-Server runtime is unavailable")
    return runtime


def _runtime(
    hass: HomeAssistant,
) -> tuple[MPDServerClient, MPDServerCoordinator]:
    runtime = _single_runtime(hass)
    client = runtime.get("client")
    coordinator = runtime.get("coordinator")
    if client is None:
        raise HomeAssistantError("MPD-Server runtime client is unavailable")
    if coordinator is None:
        raise HomeAssistantError("MPD-Server coordinator is unavailable")
    return client, coordinator


def _playback_runtime(
    hass: HomeAssistant,
) -> tuple[MPDServerClient, DenonPlaybackGuard]:
    runtime = _single_runtime(hass)
    client = runtime.get("client")
    guard = runtime.get("receiver_guard")
    if client is None:
        raise HomeAssistantError("MPD-Server runtime client is unavailable")
    if guard is None:
        raise HomeAssistantError("MPD-Server receiver guard is unavailable")
    return client, guard


def _tool_error(err: MPDServerError) -> HomeAssistantError:
    return HomeAssistantError(f"{err.code}: {err.message}")


def _receiver_tool_error(err: ReceiverFailure) -> HomeAssistantError:
    return HomeAssistantError(f"{err.code}: {err.user_message}")


def _song_summary(
    payload: Mapping[str, Any],
    fallback_song_id: str,
) -> dict[str, Any]:
    song_id = payload.get("song_id")
    title = payload.get("title")
    artists = payload.get("artists")
    album = payload.get("album")
    return {
        "song_id": song_id
        if isinstance(song_id, str) and song_id
        else fallback_song_id,
        "title": title if isinstance(title, str) else "",
        "artists": [artist for artist in artists if isinstance(artist, str) and artist]
        if isinstance(artists, (list, tuple))
        else [],
        "album": album if isinstance(album, str) else None,
    }


def _position(item: Mapping[str, Any]) -> int | None:
    value = item.get("position")
    return value if type(value) is int else None


def _song_id(item: Mapping[str, Any]) -> str | None:
    value = item.get("song_id")
    return value if isinstance(value, str) and value else None


async def _playback_context(
    client: MPDServerClient,
    coordinator: MPDServerCoordinator,
) -> dict[str, Any]:
    snapshot = coordinator.snapshot
    if snapshot is None or coordinator.last_update_success is False:
        await coordinator.async_refresh_authoritative()
        snapshot = coordinator.snapshot
    if snapshot is None or coordinator.last_update_success is False:
        raise HomeAssistantError("MPD-Server authoritative state is unavailable")

    queue = snapshot.get("queue")
    raw_items = queue.get("items") if isinstance(queue, Mapping) else None
    items = (
        [item for item in raw_items if isinstance(item, Mapping)]
        if isinstance(raw_items, list)
        else []
    )

    current_item = next(
        (item for item in items if _position(item) == 0 and _song_id(item) is not None),
        None,
    )
    current_song = snapshot.get("current_song")
    current = None
    if current_item is not None and isinstance(current_song, Mapping):
        current_id = _song_id(current_item)
        if current_id is not None:
            current = _song_summary(current_song, current_id)

    negative = [item for item in items if (_position(item) or 0) < 0]
    positive = [
        item for item in items if (_position(item) is not None and _position(item) > 0)
    ]
    previous_item = max(negative, key=lambda item: _position(item) or 0, default=None)
    next_item = min(positive, key=lambda item: _position(item) or 0, default=None)

    previous = None
    if (
        previous_item is not None
        and (previous_id := _song_id(previous_item)) is not None
    ):
        previous = _song_summary(await client.async_get_song(previous_id), previous_id)

    next_song = None
    if next_item is not None and (next_id := _song_id(next_item)) is not None:
        next_song = _song_summary(await client.async_get_song(next_id), next_id)

    playback = snapshot.get("playback")
    state = playback.get("state") if isinstance(playback, Mapping) else None

    return {
        "state": state if isinstance(state, str) else None,
        "current": current,
        "previous": previous,
        "next": next_song,
        "queue_position": len(negative) + 1 if current is not None else None,
        "queue_count": len(raw_items) if isinstance(raw_items, list) else 0,
        "remaining": len(positive),
    }


class GetPlaybackContextTool(Tool):
    """Return a bounded authoritative playback summary."""

    name = "mpd_server__get_playback_context"
    title = "Get MPD playback context"
    description = (
        "Read the current MPD-Server playback context: current, previous and next "
        "song plus bounded queue counts. It never returns the full queue. For "
        "conditional next/previous control, inspect here, use the standard "
        "media_player next/previous control, then read this context again before "
        "deciding whether one more control is needed. After that optional second "
        "control, stop and answer; do not read a third time. If an ID from an earlier "
        "turn is no longer in conversation context, search again instead of guessing it."
    )
    parameters = _schema({})
    annotations = _annotations(read_only=True)
    integration = DOMAIN

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        client, coordinator = _runtime(hass)
        try:
            return ToolResult(data=await _playback_context(client, coordinator))
        except MPDServerError as err:
            raise _tool_error(err) from err


class SearchMusicTool(Tool):
    """Search music without changing playback."""

    name = "mpd_server__search_music"
    title = "Search MPD music"
    description = (
        "Use this as the authoritative playable library search when the user wants "
        "to find, select, or play music from their MPD library, including songs, "
        "artists, and albums; do not substitute generic web search for that task. "
        "Preserve the user's search phrase instead of rewriting it into web-style "
        "keywords, including Chinese particles and spacing. Search MPD-Server without "
        "changing playback. preview is only a bounded "
        "sample and preview count is not total; total is the true available match "
        "count. Never invent songs or groups that were not returned. Do not search "
        "for replacement music just to satisfy conditional next/previous/skip; those "
        "use standard media_player controls. If prior IDs are no longer in "
        "conversation context, search again instead of guessing."
    )
    parameters = _schema(
        {
            probatio.Required("query"): probatio.All(str, probatio.NonEmpty()),
            probatio.Optional("preview_limit", default=3): probatio.All(
                _strict_integer,
                probatio.Range(min=1, max=5),
            ),
        }
    )
    annotations = _annotations(read_only=True)
    integration = DOMAIN

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        client, _ = _runtime(hass)
        try:
            result = await async_search_music(
                client,
                tool_input.tool_args["query"],
                tool_input.tool_args.get("preview_limit", 3),
            )
        except MPDServerError as err:
            raise _tool_error(err) from err
        except (TypeError, ValueError) as err:
            raise HomeAssistantError(str(err)) from err
        return ToolResult(data=result)


class PlaySongTool(Tool):
    """Play one real MPD song ID."""

    name = "mpd_server__play_song"
    title = "Play MPD song"
    description = (
        "Play one song selected from MPD Tool results. song_id must be a real ID "
        "returned by a current or prior MPD Tool result; a song title is not a "
        "song_id. This is not a substitute for standard media_player next/previous/skip "
        "controls. If conversation context lost the ID, search again instead of "
        "guessing or substituting another song."
    )
    parameters = _schema(
        {probatio.Required("song_id"): probatio.All(str, probatio.NonEmpty())}
    )
    annotations = _annotations(read_only=False)
    integration = DOMAIN

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        client, guard = _playback_runtime(hass)
        try:
            result = await async_play_song(
                client,
                guard,
                tool_input.tool_args["song_id"],
                context=llm_context.context,
            )
        except ReceiverFailure as err:
            raise _receiver_tool_error(err) from err
        except MPDServerError as err:
            raise _tool_error(err) from err
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        return ToolResult(data=result)


class PlayCollectionTool(Tool):
    """Play one explicitly scoped MPD collection."""

    name = "mpd_server__play_collection"
    title = "Play MPD collection"
    description = (
        "Play a scoped ARTIST, ALBUM, PLAYLIST, FAVORITES, GENRE, TAG or SEARCH "
        "collection. source_id must come from a real MPD group result for ID-based "
        "scopes; SEARCH uses query. randomize only changes order inside that same "
        "scope and must never turn scoped random playback into full-library random. "
        "Do not construct a collection to satisfy conditional next/previous/skip; "
        "use standard media_player controls. If the prior group ID is no longer in "
        "context, search again."
    )
    parameters = _schema(
        {
            probatio.Required("source_type"): probatio.In(V1_COLLECTION_TYPES),
            probatio.Optional("source_id"): probatio.All(str, probatio.NonEmpty()),
            probatio.Optional("query"): probatio.All(str, probatio.NonEmpty()),
            probatio.Optional("randomize", default=False): bool,
        }
    )
    annotations = _annotations(read_only=False)
    integration = DOMAIN

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        client, guard = _playback_runtime(hass)
        try:
            result = await async_play_collection(
                client,
                guard,
                tool_input.tool_args["source_type"],
                source_id=tool_input.tool_args.get("source_id"),
                query=tool_input.tool_args.get("query"),
                randomize=tool_input.tool_args.get("randomize", False),
                context=llm_context.context,
            )
        except ReceiverFailure as err:
            raise _receiver_tool_error(err) from err
        except MPDServerError as err:
            raise _tool_error(err) from err
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        return ToolResult(data=result)


class RandomLibraryPlayTool(Tool):
    """Start full-library random playback from one available song."""

    name = "mpd_server__random_library_play"
    title = "Randomly play MPD library"
    description = (
        "Use only for full-library random playback when the user specified no "
        "artist, album, playlist, genre, tag or search scope. For any scoped "
        "random request use play_collection so the requested scope is preserved."
    )
    parameters = _schema({})
    annotations = _annotations(read_only=False)
    integration = DOMAIN

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: ToolInput,
        llm_context: LLMContext,
    ) -> ToolResult:
        client, guard = _playback_runtime(hass)
        try:
            result = await async_random_library_play(
                client, guard, context=llm_context.context
            )
        except ReceiverFailure as err:
            raise _receiver_tool_error(err) from err
        except MPDServerError as err:
            raise _tool_error(err) from err
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        return ToolResult(data=result)


def _tools() -> list[Tool]:
    return [
        GetPlaybackContextTool(),
        SearchMusicTool(),
        PlaySongTool(),
        PlayCollectionTool(),
        RandomLibraryPlayTool(),
    ]


@callback
def async_get_tools(
    hass: HomeAssistant,
    llm_context: LLMContext,
    api_id: str,
) -> LLMTools | None:
    """Expose MPD-Server tools only through Assist while the integration is loaded."""
    if api_id != LLM_API_ASSIST:
        return None
    if not hass.config_entries.async_loaded_entries(DOMAIN):
        return None
    return LLMTools(tools=_tools())
