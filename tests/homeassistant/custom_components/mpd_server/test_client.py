"""Tests for the MPD-Server authoritative API client."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import WSMsgType
from custom_components.mpd_server.client import MPDServerClient, MPDServerError

HOST = "mpd-server.example"
PORT = 8000
TARGET = {
    "queue_item_id": "queue-1",
    "song_id": "song-1",
    "playback_context_id": "context-1",
}


class FakeResponse:
    def __init__(
        self,
        *,
        status: int = 200,
        payload: object | None = None,
        json_error: Exception | None = None,
        text: str = "",
    ) -> None:
        self.status = status
        self._payload = {} if payload is None else payload
        self._json_error = json_error
        self._text = text

    async def json(self, *, content_type: str | None = None) -> object:
        del content_type
        if self._json_error is not None:
            raise self._json_error
        return self._payload

    async def text(self) -> str:
        return self._text


class FakeRequestContext:
    def __init__(self, result: FakeResponse | Exception) -> None:
        self._result = result

    async def __aenter__(self) -> FakeResponse:
        if isinstance(self._result, Exception):
            raise self._result
        return self._result

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        del exc_type, exc, traceback


class FakeWebSocket:
    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self._messages = [
            SimpleNamespace(type=WSMsgType.TEXT, json=lambda payload=payload: payload)
            for payload in payloads
        ]

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class FakeWebSocketContext:
    def __init__(self, websocket: FakeWebSocket) -> None:
        self._websocket = websocket

    async def __aenter__(self) -> FakeWebSocket:
        return self._websocket

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        del exc_type, exc, traceback


class FakeSession:
    def __init__(
        self,
        request_results: list[FakeResponse | Exception] | None = None,
        *,
        websocket: FakeWebSocket | None = None,
    ) -> None:
        self.request_results = list(request_results or [])
        self.websocket = websocket
        self.calls: list[dict[str, Any]] = []
        self.ws_calls: list[dict[str, Any]] = []

    def request(self, method: str, url, **kwargs):
        self.calls.append({"method": method, "url": str(url), **kwargs})
        result = self.request_results.pop(0) if self.request_results else FakeResponse()
        return FakeRequestContext(result)

    def ws_connect(self, url, **kwargs):
        self.ws_calls.append({"url": str(url), **kwargs})
        assert self.websocket is not None
        return FakeWebSocketContext(self.websocket)


def _body(call: dict[str, Any]) -> object | None:
    data = call.get("data")
    return None if data is None else json.loads(data.decode("utf-8"))


ReadCall = Callable[[MPDServerClient], Awaitable[dict[str, Any]]]


@pytest.mark.parametrize(
    ("invoke", "path", "params"),
    [
        (lambda client: client.async_get_state(), "/api/state", None),
        (
            lambda client: client.async_search("周杰伦"),
            "/api/library/search",
            {"q": "周杰伦"},
        ),
        (
            lambda client: client.async_search_results("周杰伦"),
            "/api/library/search/results",
            {"q": "周杰伦"},
        ),
        (
            lambda client: client.async_get_song("song-1"),
            "/api/library/songs/song-1",
            None,
        ),
        (lambda client: client.async_list_songs(), "/api/library/songs", None),
    ],
)
async def test_read_methods_use_expected_get_wire_contract(
    invoke: ReadCall,
    path: str,
    params: dict[str, str] | None,
) -> None:
    session = FakeSession([FakeResponse(payload={"ok": True})])
    client = MPDServerClient(session, HOST, PORT)

    assert await invoke(client) == {"ok": True}

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == f"http://{HOST}:{PORT}{path}"
    assert call.get("params") == params
    assert "Idempotency-Key" not in call.get("headers", {})


async def test_build_collection_is_read_like_post_without_idempotency_key() -> None:
    session = FakeSession([FakeResponse(payload={"song_ids": ["song-1"]})])
    client = MPDServerClient(session, HOST, PORT)

    result = await client.async_build_collection("ARTIST", source_id="artist-1")

    assert result == {"song_ids": ["song-1"]}
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"http://{HOST}:{PORT}/api/library/collections"
    assert _body(call) == {"source_type": "ARTIST", "source_id": "artist-1"}
    assert "Idempotency-Key" not in call["headers"]


MutationCall = Callable[[MPDServerClient], Awaitable[dict[str, Any] | None]]


@pytest.mark.parametrize(
    ("invoke", "method", "path", "body"),
    [
        (lambda client: client.async_pause(), "POST", "/api/playback/pause", None),
        (
            lambda client: client.async_resume(TARGET),
            "POST",
            "/api/playback/resume",
            {"target": TARGET},
        ),
        (lambda client: client.async_next(), "POST", "/api/playback/next", None),
        (
            lambda client: client.async_previous(),
            "POST",
            "/api/playback/previous",
            None,
        ),
        (
            lambda client: client.async_seek(12.5, TARGET),
            "POST",
            "/api/playback/seek",
            {"seconds": 12.5, "target": TARGET},
        ),
        (
            lambda client: client.async_set_hardware_volume(73),
            "PUT",
            "/api/system/hardware-volume",
            {"volumePercent": 73},
        ),
        (
            lambda client: client.async_play_song("song-1"),
            "POST",
            "/api/playback/songs/song-1/play",
            None,
        ),
        (
            lambda client: client.async_start_track("song-1"),
            "POST",
            "/api/playback/tracks/song-1/play",
            None,
        ),
        (
            lambda client: client.async_play_collection(
                "ARTIST", source_id="artist-1", randomize=True
            ),
            "POST",
            "/api/playback/collections/play",
            {
                "source_type": "ARTIST",
                "source_id": "artist-1",
                "randomize": True,
            },
        ),
    ],
)
async def test_mutation_methods_use_expected_wire_contract_and_idempotency(
    invoke: MutationCall,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    session = FakeSession([FakeResponse(payload={"ok": True})])
    client = MPDServerClient(session, HOST, PORT)

    assert await invoke(client) == {"ok": True}

    call = session.calls[0]
    assert call["method"] == method
    assert call["url"] == f"http://{HOST}:{PORT}{path}"
    assert _body(call) == body
    assert call["headers"]["Idempotency-Key"]


async def test_search_collection_payload_uses_query_and_randomize_only() -> None:
    session = FakeSession([FakeResponse(payload={"ok": True})])
    client = MPDServerClient(session, HOST, PORT)

    await client.async_play_collection("SEARCH", query="晴天", randomize=False)

    assert _body(session.calls[0]) == {
        "source_type": "SEARCH",
        "query": "晴天",
        "randomize": False,
    }


async def test_ipv6_host_is_bracketed_by_url_builder() -> None:
    session = FakeSession([FakeResponse(payload={"ok": True})])
    client = MPDServerClient(session, "2001:db8::1234", PORT)

    await client.async_get_state()

    assert session.calls[0]["url"] == "http://[2001:db8::1234]:8000/api/state"


async def test_realtime_uses_ws_endpoint_and_yields_json_messages() -> None:
    websocket = FakeWebSocket([{"type": "snapshot", "sequence": 4}])
    session = FakeSession(websocket=websocket)
    client = MPDServerClient(session, HOST, PORT)

    messages = client.async_realtime_messages()
    assert await anext(messages) == {"type": "snapshot", "sequence": 4}
    await messages.aclose()

    assert session.ws_calls == [{"url": f"ws://{HOST}:{PORT}/api/realtime"}]


async def test_transport_retry_reuses_idempotency_key_and_serialized_payload() -> None:
    session = FakeSession(
        [
            aiohttp.ClientConnectionError("connection reset"),
            FakeResponse(payload={"ok": True}),
        ]
    )
    client = MPDServerClient(session, HOST, PORT)

    assert await client.async_resume(TARGET) == {"ok": True}

    assert len(session.calls) == 2
    first, second = session.calls
    assert first["headers"]["Idempotency-Key"] == second["headers"]["Idempotency-Key"]
    assert first["data"] == second["data"]
    assert first["method"] == second["method"] == "POST"
    assert first["url"] == second["url"] == f"http://{HOST}:{PORT}/api/playback/resume"


async def test_independent_mutations_use_different_idempotency_keys() -> None:
    session = FakeSession(
        [FakeResponse(payload={}), FakeResponse(payload={})]
    )
    client = MPDServerClient(session, HOST, PORT)

    await client.async_next()
    await client.async_next()

    assert (
        session.calls[0]["headers"]["Idempotency-Key"]
        != session.calls[1]["headers"]["Idempotency-Key"]
    )


async def test_business_conflict_is_not_retried() -> None:
    session = FakeSession(
        [
            FakeResponse(
                status=409,
                payload={
                    "detail": {
                        "code": "PLAYBACK_TARGET_CONFLICT",
                        "message": "stale target",
                        "details": {"actual": "queue-2"},
                    }
                },
            ),
            FakeResponse(payload={"unexpected": "retry"}),
        ]
    )
    client = MPDServerClient(session, HOST, PORT)

    with pytest.raises(MPDServerError) as raised:
        await client.async_resume(TARGET)

    assert raised.value.status == 409
    assert raised.value.code == "PLAYBACK_TARGET_CONFLICT"
    assert raised.value.details == {"actual": "queue-2"}
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    ("status", "envelope_key", "code", "details"),
    [
        (409, "error", "IDEMPOTENCY_KEY_CONFLICT", {"stored": "abc"}),
        (404, "detail", "SONG_NOT_FOUND", None),
        (502, "detail", "PLAYER_COMMAND_FAILED", {"command": "next"}),
        (503, "error", "PLAYER_UNAVAILABLE", {"source": "mpd"}),
    ],
)
async def test_http_json_errors_preserve_status_code_message_and_details(
    status: int,
    envelope_key: str,
    code: str,
    details: object | None,
) -> None:
    session = FakeSession(
        [
            FakeResponse(
                status=status,
                payload={
                    envelope_key: {
                        "code": code,
                        "message": f"message for {code}",
                        "details": details,
                    }
                },
            )
        ]
    )
    client = MPDServerClient(session, HOST, PORT)

    with pytest.raises(MPDServerError) as raised:
        await client.async_next()

    error = raised.value
    assert error.status == status
    assert error.code == code
    assert error.message == f"message for {code}"
    assert error.details == details


async def test_non_json_server_failure_is_not_treated_as_business_success() -> None:
    session = FakeSession(
        [
            FakeResponse(
                status=502,
                json_error=ValueError("not json"),
                text="upstream proxy error",
            )
        ]
    )
    client = MPDServerClient(session, HOST, PORT)

    with pytest.raises(MPDServerError) as raised:
        await client.async_next()

    assert raised.value.status == 502
    assert raised.value.code == "HTTP_ERROR"
    assert "502" in raised.value.message
    assert len(session.calls) == 1


async def test_socket_failure_maps_to_transport_error_after_single_retry() -> None:
    session = FakeSession(
        [
            aiohttp.ClientConnectionError("reset one"),
            aiohttp.ClientConnectionError("reset two"),
        ]
    )
    client = MPDServerClient(session, HOST, PORT)

    with pytest.raises(MPDServerError) as raised:
        await client.async_next()

    assert raised.value.status is None
    assert raised.value.code == "TRANSPORT_ERROR"
    assert len(session.calls) == 2


async def test_read_socket_failure_is_not_hidden_as_null() -> None:
    session = FakeSession([aiohttp.ClientConnectionError("reset")])
    client = MPDServerClient(session, HOST, PORT)

    with pytest.raises(MPDServerError) as raised:
        await client.async_get_state()

    assert raised.value.status is None
    assert raised.value.code == "TRANSPORT_ERROR"
    assert len(session.calls) == 1
