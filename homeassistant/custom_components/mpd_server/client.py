"""HTTP/WebSocket client for the authoritative MPD-Server API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any
from uuid import uuid4

import aiohttp
from aiohttp import WSMsgType
from yarl import URL


class MPDServerError(Exception):
    """Structured MPD-Server API or transport failure."""

    def __init__(
        self,
        status: int | None,
        code: str,
        message: str,
        details: object | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)


class MPDServerClient:
    """Call MPD-Server public HTTP and realtime APIs."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
    ) -> None:
        normalized_host = host.strip()
        if normalized_host.startswith("[") and normalized_host.endswith("]"):
            normalized_host = normalized_host[1:-1]
        self._session = session
        self._base_url = URL.build(
            scheme="http",
            host=normalized_host,
            port=port,
        )

    async def async_get_state(self) -> dict[str, Any]:
        return await self._read("GET", "/api/state")

    async def async_realtime_messages(self) -> AsyncIterator[dict[str, Any]]:
        url = self._url("/api/realtime").with_scheme("ws")
        try:
            async with self._session.ws_connect(url) as websocket:
                async for message in websocket:
                    if message.type == WSMsgType.TEXT:
                        try:
                            payload = message.json()
                        except (TypeError, ValueError) as exc:
                            raise MPDServerError(
                                None,
                                "INVALID_RESPONSE",
                                "MPD-Server realtime message is not valid JSON",
                            ) from exc
                        if not isinstance(payload, dict):
                            raise MPDServerError(
                                None,
                                "INVALID_RESPONSE",
                                "MPD-Server realtime message is not a JSON object",
                            )
                        yield payload
                    elif message.type == WSMsgType.ERROR:
                        raise MPDServerError(
                            None,
                            "TRANSPORT_ERROR",
                            "MPD-Server realtime connection failed",
                        )
                    elif message.type in {
                        WSMsgType.CLOSE,
                        WSMsgType.CLOSED,
                        WSMsgType.CLOSING,
                    }:
                        break
        except MPDServerError:
            raise
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise MPDServerError(
                None,
                "TRANSPORT_ERROR",
                "MPD-Server realtime connection failed",
            ) from exc

    async def async_pause(self) -> dict[str, Any] | None:
        return await self._mutation("POST", "/api/playback/pause")

    async def async_resume(self, target: Mapping[str, Any]) -> dict[str, Any]:
        result = await self._mutation(
            "POST",
            "/api/playback/resume",
            {"target": dict(target)},
        )
        return self._require_dict(result)

    async def async_next(self) -> dict[str, Any] | None:
        return await self._mutation("POST", "/api/playback/next")

    async def async_previous(self) -> dict[str, Any] | None:
        return await self._mutation("POST", "/api/playback/previous")

    async def async_seek(
        self,
        seconds: float,
        target: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        return await self._mutation(
            "POST",
            "/api/playback/seek",
            {"seconds": seconds, "target": dict(target)},
        )

    async def async_set_hardware_volume(
        self,
        volume_percent: int,
    ) -> dict[str, Any]:
        result = await self._mutation(
            "PUT",
            "/api/system/hardware-volume",
            {"volumePercent": volume_percent},
        )
        return self._require_dict(result)

    async def async_search(self, query: str) -> dict[str, Any]:
        return await self._read(
            "GET",
            "/api/library/search",
            params={"q": query},
        )

    async def async_search_results(self, query: str) -> dict[str, Any]:
        return await self._read(
            "GET",
            "/api/library/search/results",
            params={"q": query},
        )

    async def async_get_song(self, song_id: str) -> dict[str, Any]:
        return await self._read(
            "GET",
            f"/api/library/songs/{song_id}",
        )

    async def async_list_songs(self) -> dict[str, Any]:
        return await self._read("GET", "/api/library/songs")

    async def async_build_collection(
        self,
        source_type: str,
        *,
        source_id: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        result = await self._request(
            "POST",
            "/api/library/collections",
            body=self._collection_body(
                source_type,
                source_id=source_id,
                query=query,
            ),
            mutation=False,
        )
        return self._require_dict(result)

    async def async_play_song(self, song_id: str) -> dict[str, Any]:
        result = await self._mutation(
            "POST",
            f"/api/playback/songs/{song_id}/play",
        )
        return self._require_dict(result)

    async def async_start_track(self, song_id: str) -> dict[str, Any]:
        result = await self._mutation(
            "POST",
            f"/api/playback/tracks/{song_id}/play",
        )
        return self._require_dict(result)

    async def async_play_collection(
        self,
        source_type: str,
        *,
        source_id: str | None = None,
        query: str | None = None,
        randomize: bool = False,
    ) -> dict[str, Any] | None:
        return await self._mutation(
            "POST",
            "/api/playback/collections/play",
            self._collection_body(
                source_type,
                source_id=source_id,
                query=query,
                randomize=randomize,
            ),
        )

    def _url(self, path: str) -> URL:
        return self._base_url.with_path(path)

    async def _read(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        result = await self._request(
            method,
            path,
            params=params,
            mutation=False,
        )
        return self._require_dict(result)

    async def _mutation(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        return await self._request(
            method,
            path,
            body=body,
            mutation=True,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
        mutation: bool,
    ) -> dict[str, Any] | None:
        headers: dict[str, str] = {}
        encoded_body: bytes | None = None

        if body is not None:
            encoded_body = json.dumps(
                body,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"

        if mutation:
            headers["Idempotency-Key"] = str(uuid4())

        attempts = 2 if mutation else 1
        for attempt in range(attempts):
            request_kwargs: dict[str, Any] = {"headers": dict(headers)}
            if params is not None:
                request_kwargs["params"] = dict(params)
            if encoded_body is not None:
                request_kwargs["data"] = encoded_body

            try:
                async with self._session.request(
                    method,
                    self._url(path),
                    **request_kwargs,
                ) as response:
                    if not 200 <= response.status < 300:
                        raise await self._http_error(response)
                    return await self._success_payload(response)
            except MPDServerError:
                raise
            except (TimeoutError, aiohttp.ClientError) as exc:
                if attempt + 1 < attempts:
                    continue
                raise MPDServerError(
                    None,
                    "TRANSPORT_ERROR",
                    "MPD-Server request failed at the transport layer",
                ) from exc

        raise AssertionError("request retry loop exhausted unexpectedly")

    async def _http_error(self, response: aiohttp.ClientResponse) -> MPDServerError:
        payload: object | None = None
        try:
            payload = await response.json(content_type=None)
        except (TypeError, ValueError):
            pass

        if isinstance(payload, dict):
            for envelope_name in ("error", "detail"):
                envelope = payload.get(envelope_name)
                if not isinstance(envelope, dict):
                    continue
                code = envelope.get("code")
                message = envelope.get("message")
                if isinstance(code, str) and isinstance(message, str):
                    return MPDServerError(
                        response.status,
                        code,
                        message,
                        envelope.get("details"),
                    )

        return MPDServerError(
            response.status,
            "HTTP_ERROR",
            f"MPD-Server returned HTTP {response.status}",
        )

    async def _success_payload(
        self,
        response: aiohttp.ClientResponse,
    ) -> dict[str, Any] | None:
        if response.status == 204:
            return None

        try:
            payload = await response.json(content_type=None)
        except (TypeError, ValueError) as exc:
            raise MPDServerError(
                response.status,
                "INVALID_RESPONSE",
                "MPD-Server returned a non-JSON success response",
            ) from exc

        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise MPDServerError(
                response.status,
                "INVALID_RESPONSE",
                "MPD-Server returned a non-object JSON response",
            )
        return payload

    @staticmethod
    def _collection_body(
        source_type: str,
        *,
        source_id: str | None = None,
        query: str | None = None,
        randomize: bool | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"source_type": source_type}
        if source_id is not None:
            body["source_id"] = source_id
        if query is not None:
            body["query"] = query
        if randomize is not None:
            body["randomize"] = randomize
        return body

    @staticmethod
    def _require_dict(result: dict[str, Any] | None) -> dict[str, Any]:
        if result is None:
            raise MPDServerError(
                None,
                "INVALID_RESPONSE",
                "MPD-Server returned an empty response",
            )
        return result
