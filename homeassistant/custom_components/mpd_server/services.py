"""Bounded business helpers and Home Assistant services for MPD-Server."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import voluptuous as vol
from homeassistant.core import Context, HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .client import MPDServerClient, MPDServerError
from .const import DOMAIN
from .receiver import DenonPlaybackGuard

SERVICE_SEARCH = "search"
SERVICE_PLAY_SONG = "play_song"
SERVICE_PLAY_COLLECTION = "play_collection"

V1_COLLECTION_TYPES = (
    "ARTIST",
    "ALBUM",
    "PLAYLIST",
    "FAVORITES",
    "GENRE",
    "TAG",
    "SEARCH",
)
_ID_COLLECTION_TYPES = frozenset({"ARTIST", "ALBUM", "PLAYLIST", "GENRE", "TAG"})


def _non_empty_string(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise vol.Invalid(f"{field} must be a string")
    normalized = value.strip()
    if not normalized:
        raise vol.Invalid(f"{field} must not be empty")
    return normalized


def _preview_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise vol.Invalid("preview_limit must be an integer")
    if not 1 <= value <= 5:
        raise vol.Invalid("preview_limit must be between 1 and 5")
    return value


def _normalize_collection_args(
    source_type: str,
    *,
    source_id: str | None,
    query: str | None,
) -> tuple[str, str | None, str | None]:
    if source_type not in V1_COLLECTION_TYPES:
        raise ValueError(f"unsupported collection source_type: {source_type}")

    normalized_source_id = (
        source_id.strip() if isinstance(source_id, str) and source_id.strip() else None
    )
    normalized_query = (
        query.strip() if isinstance(query, str) and query.strip() else None
    )

    if source_id is not None and normalized_source_id is None:
        raise ValueError("source_id must be a non-empty string")
    if query is not None and normalized_query is None:
        raise ValueError("query must be a non-empty string")

    if source_type in _ID_COLLECTION_TYPES:
        if normalized_source_id is None or query is not None:
            raise ValueError(f"{source_type} requires source_id and forbids query")
    elif source_type == "SEARCH":
        if normalized_query is None or source_id is not None:
            raise ValueError("SEARCH requires query and forbids source_id")
    else:
        if source_id is not None or query is not None:
            raise ValueError("FAVORITES forbids source_id and query")

    return source_type, normalized_source_id, normalized_query


def _collection_service_data(data: dict[str, Any]) -> dict[str, Any]:
    try:
        source_type, source_id, query = _normalize_collection_args(
            data["source_type"],
            source_id=data.get("source_id"),
            query=data.get("query"),
        )
    except ValueError as exc:
        raise vol.Invalid(str(exc)) from exc
    normalized = dict(data)
    normalized["source_type"] = source_type
    if source_id is None:
        normalized.pop("source_id", None)
    else:
        normalized["source_id"] = source_id
    if query is None:
        normalized.pop("query", None)
    else:
        normalized["query"] = query
    return normalized


SEARCH_SCHEMA = vol.Schema(
    {
        vol.Required("query"): lambda value: _non_empty_string(value, "query"),
        vol.Optional("preview_limit", default=3): _preview_limit,
    },
    extra=vol.PREVENT_EXTRA,
)

PLAY_SONG_SCHEMA = vol.Schema(
    {
        vol.Required("song_id"): lambda value: _non_empty_string(value, "song_id"),
    },
    extra=vol.PREVENT_EXTRA,
)

PLAY_COLLECTION_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("source_type"): vol.In(V1_COLLECTION_TYPES),
            vol.Optional("source_id"): lambda value: _non_empty_string(
                value, "source_id"
            ),
            vol.Optional("query"): lambda value: _non_empty_string(value, "query"),
            vol.Optional("randomize", default=False): bool,
        },
        extra=vol.PREVENT_EXTRA,
    ),
    _collection_service_data,
)


def _ordered_song_ids(payload: Mapping[str, Any]) -> list[str]:
    raw_ids = payload.get("song_ids")
    if not isinstance(raw_ids, list):
        return []
    return list(
        dict.fromkeys(
            song_id for song_id in raw_ids if isinstance(song_id, str) and song_id
        )
    )


def _has_collection_members(payload: Mapping[str, Any]) -> bool:
    raw_ids = payload.get("song_ids")
    return isinstance(raw_ids, list) and any(
        isinstance(song_id, str) and song_id for song_id in raw_ids
    )


def _song_summary(payload: Mapping[str, Any], requested_id: str) -> dict[str, Any]:
    song_id = payload.get("song_id")
    artists = payload.get("artists")
    return {
        "song_id": song_id if isinstance(song_id, str) and song_id else requested_id,
        "title": payload.get("title") if isinstance(payload.get("title"), str) else "",
        "artists": [artist for artist in artists if isinstance(artist, str)]
        if isinstance(artists, (list, tuple))
        else [],
        "album": payload.get("album")
        if isinstance(payload.get("album"), str)
        else None,
    }


def _group_summaries(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return []

    result: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        kind = group.get("kind")
        source_id = group.get("source_id")
        name = group.get("name")
        song_ids = group.get("song_ids")
        if not (
            isinstance(kind, str)
            and isinstance(source_id, str)
            and source_id
            and isinstance(name, str)
            and isinstance(song_ids, list)
        ):
            continue
        result.append(
            {
                "kind": kind,
                "source_id": source_id,
                "name": name,
                "song_count": len(song_ids),
            }
        )
    return result


async def async_search_music(
    client: MPDServerClient,
    query: str,
    preview_limit: int,
) -> dict[str, Any]:
    """Return bounded search results without mutating playback."""
    normalized_query = query.strip() if isinstance(query, str) else ""
    if not normalized_query:
        raise ValueError("query must be a non-empty string")
    if isinstance(preview_limit, bool) or not isinstance(preview_limit, int):
        raise TypeError("preview_limit must be an integer")
    if not 1 <= preview_limit <= 5:
        raise ValueError("preview_limit must be between 1 and 5")

    canonical = await client.async_search(normalized_query)
    song_ids = _ordered_song_ids(canonical)
    preview_ids = song_ids[:preview_limit]

    previews = await asyncio.gather(
        *(client.async_get_song(song_id) for song_id in preview_ids)
    )
    group_payload = await client.async_search_results(normalized_query)

    return {
        "query": normalized_query,
        "total": len(song_ids),
        "preview": [
            _song_summary(metadata, song_id)
            for song_id, metadata in zip(preview_ids, previews, strict=True)
        ],
        "has_more": len(song_ids) > len(preview_ids),
        "groups": _group_summaries(group_payload),
    }


async def async_play_song(
    client: MPDServerClient,
    guard: DenonPlaybackGuard,
    song_id: str,
    *,
    context: Context | None = None,
) -> dict[str, Any]:
    """Start one selected song using the normal queue-preserving path."""
    normalized_song_id = song_id.strip() if isinstance(song_id, str) else ""
    if not normalized_song_id:
        raise ValueError("song_id must be a non-empty string")

    await guard.async_prepare(context=context)
    result = await client.async_play_song(normalized_song_id)
    response: dict[str, Any] = {
        "status": "accepted",
        "song_id": normalized_song_id,
    }
    queue_item_id = result.get("queue_item_id")
    context_id = result.get("playback_context_id")
    if isinstance(queue_item_id, str):
        response["queue_item_id"] = queue_item_id
    if isinstance(context_id, str):
        response["playback_context_id"] = context_id
    return response


def _collection_response_base(
    source_type: str,
    source_id: str | None,
    query: str | None,
    randomize: bool,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source_type": source_type,
        "randomize": randomize,
    }
    if source_id is not None:
        result["source_id"] = source_id
    if query is not None:
        result["query"] = query
    return result


async def async_play_collection(
    client: MPDServerClient,
    guard: DenonPlaybackGuard,
    source_type: str,
    *,
    source_id: str | None = None,
    query: str | None = None,
    randomize: bool = False,
    context: Context | None = None,
) -> dict[str, Any]:
    """Preflight one scoped collection and play it as a single mutation."""
    source_type, source_id, query = _normalize_collection_args(
        source_type,
        source_id=source_id,
        query=query,
    )
    preflight = await client.async_build_collection(
        source_type,
        source_id=source_id,
        query=query,
    )
    response = _collection_response_base(
        source_type,
        source_id,
        query,
        bool(randomize),
    )

    if not _has_collection_members(preflight):
        return {"status": "no_match", **response}

    await guard.async_prepare(context=context)
    result = await client.async_play_collection(
        source_type,
        source_id=source_id,
        query=query,
        randomize=bool(randomize),
    )
    accepted: dict[str, Any] = {"status": "accepted", **response}
    if isinstance(result, Mapping):
        song_id = result.get("song_id")
        context_id = result.get("playback_context_id")
        state = result.get("state")
        if isinstance(song_id, str):
            accepted["song_id"] = song_id
        if isinstance(context_id, str):
            accepted["playback_context_id"] = context_id
        if isinstance(state, str):
            accepted["playback_state"] = state
    return accepted


async def async_random_library_play(
    client: MPDServerClient,
    guard: DenonPlaybackGuard,
    *,
    chooser: Callable[[Sequence[str]], str] | None = None,
    context: Context | None = None,
) -> dict[str, Any]:
    """Choose one available library song and start a new TRACK context."""
    payload = await client.async_list_songs()
    items = payload.get("items")
    candidates: list[str] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            song_id = item.get("song_id")
            if (
                item.get("availability_status") == "AVAILABLE"
                and isinstance(song_id, str)
                and song_id
            ):
                candidates.append(song_id)

    if not candidates:
        return {"status": "no_match"}

    choose = chooser or secrets.choice
    song_id = choose(candidates)
    if song_id not in candidates:
        raise ValueError("chooser returned a song outside the available library")

    await guard.async_prepare(context=context)
    result = await client.async_start_track(song_id)
    response: dict[str, Any] = {"status": "accepted", "song_id": song_id}
    context_id = result.get("context_id")
    if isinstance(context_id, str):
        response["playback_context_id"] = context_id
    return response


def _single_runtime(hass: HomeAssistant) -> Mapping[str, Any]:
    domain_data = hass.data.get(DOMAIN)
    if not isinstance(domain_data, dict) or len(domain_data) != 1:
        count = len(domain_data) if isinstance(domain_data, dict) else 0
        raise HomeAssistantError(
            f"{DOMAIN} service requires exactly one loaded config entry; found {count}"
        )
    runtime = next(iter(domain_data.values()))
    if not isinstance(runtime, Mapping):
        raise HomeAssistantError("MPD-Server runtime is unavailable")
    return runtime


def _single_runtime_client(hass: HomeAssistant) -> MPDServerClient:
    client = _single_runtime(hass).get("client")
    if client is None:
        raise HomeAssistantError("MPD-Server runtime client is unavailable")
    return client


def _single_runtime_playback(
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


def _service_error(err: MPDServerError) -> HomeAssistantError:
    return HomeAssistantError(f"{err.code}: {err.message}")


def register_services(hass: HomeAssistant) -> None:
    """Register public MPD-Server services once for loaded entries."""

    async def async_handle_search(call: ServiceCall) -> dict[str, Any]:
        try:
            return await async_search_music(
                _single_runtime_client(hass),
                call.data["query"],
                call.data["preview_limit"],
            )
        except MPDServerError as err:
            raise _service_error(err) from err

    async def async_handle_play_song(call: ServiceCall) -> dict[str, Any]:
        try:
            client, guard = _single_runtime_playback(hass)
            return await async_play_song(
                client,
                guard,
                call.data["song_id"],
                context=call.context,
            )
        except MPDServerError as err:
            raise _service_error(err) from err

    async def async_handle_play_collection(call: ServiceCall) -> dict[str, Any]:
        try:
            client, guard = _single_runtime_playback(hass)
            return await async_play_collection(
                client,
                guard,
                call.data["source_type"],
                source_id=call.data.get("source_id"),
                query=call.data.get("query"),
                randomize=call.data["randomize"],
                context=call.context,
            )
        except MPDServerError as err:
            raise _service_error(err) from err

    registrations = (
        (
            SERVICE_SEARCH,
            async_handle_search,
            SEARCH_SCHEMA,
            SupportsResponse.ONLY,
        ),
        (
            SERVICE_PLAY_SONG,
            async_handle_play_song,
            PLAY_SONG_SCHEMA,
            SupportsResponse.OPTIONAL,
        ),
        (
            SERVICE_PLAY_COLLECTION,
            async_handle_play_collection,
            PLAY_COLLECTION_SCHEMA,
            SupportsResponse.OPTIONAL,
        ),
    )
    for service, handler, schema, supports_response in registrations:
        if not hass.services.has_service(DOMAIN, service):
            hass.services.async_register(
                DOMAIN,
                service,
                handler,
                schema=schema,
                supports_response=supports_response,
            )


def unregister_services(hass: HomeAssistant) -> None:
    """Remove public services after the final MPD-Server entry unloads."""
    for service in (SERVICE_SEARCH, SERVICE_PLAY_SONG, SERVICE_PLAY_COLLECTION):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
