"""Durable, short-lived task context; never an alternative Registry authority."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from .interaction import (
    ForegroundTaskState,
    PendingConfirmationV1,
    PendingSelectionV1,
    _date,
    _error,
    _finish_on_cancel,
    _now,
    _stamp,
    proposal_confirmation,
)

_ACTIVE = {"editing", "awaiting_user", "validating", "ready"}
_TERMINAL = {"committed", "discarded", "failed"}
_STATUSES = _ACTIVE | _TERMINAL | {"paused"}


class _JsonFile:
    """Same-directory close-before-replace, off the event loop (also for links)."""

    def __init__(self, hass: Any, name: str) -> None:
        self.hass = hass
        self.path = Path(hass.config.path("tivoo", "control-center", "workflows", name))

    async def load(self) -> dict[str, Any]:
        return await self.hass.async_add_executor_job(self._load)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("Expected object")
        return data

    async def commit(self, data: dict[str, Any]) -> None:
        await self.hass.async_add_executor_job(self._commit, data)

    def _commit(self, data: dict[str, Any]) -> None:
        encoded = json.dumps(
            data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f"{self.path.name}.tmp.{uuid4().hex}")
        try:
            with temp.open("w", encoding="utf-8") as stream:
                stream.write(encoded)
                stream.flush()
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class DraftRecordV1:
    draft_id: str
    task_session_id: str
    source_turn_id: str | None
    origin_endpoint_id: str | None
    status: str
    base_workflow_id: str | None
    base_revision: int | None
    current_candidate: dict[str, Any] | None
    pending_selection: PendingSelectionV1 | None
    pending_confirmation: PendingConfirmationV1 | None
    reasoning_trace_ids: tuple[str, ...]
    workspace_id: str | None
    created_at: str
    updated_at: str
    expires_at: str
    interaction_revision: int = 0
    consumed_interaction_ids: tuple[str, ...] = ()
    native_plan_input: dict[str, Any] | None = None
    planning_request_id: str | None = None
    planner_ms: float | None = None

    @property
    def proposal_id(self) -> str | None:
        return (self.current_candidate or {}).get("proposal_id")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DraftRecordV1:
        values = dict(data)
        if values["status"] not in _STATUSES:
            raise ValueError("Unknown draft status")
        for field in ("created_at", "updated_at", "expires_at"):
            _date(values[field])
        if values.get("pending_selection"):
            values["pending_selection"] = PendingSelectionV1.from_dict(
                values["pending_selection"]
            )
        if values.get("pending_confirmation"):
            values["pending_confirmation"] = PendingConfirmationV1(
                **values["pending_confirmation"]
            )
        values["reasoning_trace_ids"] = tuple(values["reasoning_trace_ids"])
        values["consumed_interaction_ids"] = tuple(
            values.get("consumed_interaction_ids", ())
        )
        values.setdefault("planning_request_id", None)
        values.setdefault("planner_ms", None)
        return cls(**values)


class DraftStore:
    """Serialize durable state transitions and transport receipts in one snapshot.

    Consumers call async_get/async_foreground at interaction boundaries; TTL is
    also swept by each write. No second-level polling or provider history needed.
    Background validating/ready work has no implicit idle timeout.
    """

    def __init__(
        self,
        hass: Any,
        *,
        foreground: ForegroundTaskState | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._file = _JsonFile(hass, "drafts.json")
        self.foreground = (
            foreground if foreground is not None else ForegroundTaskState()
        )
        self._clock = clock
        self._drafts: dict[str, DraftRecordV1] = {}
        self._receipts: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    @property
    def recent_draft_request_receipts(self) -> dict[str, Any]:
        return deepcopy(self._receipts)

    async def _publish(
        self, drafts: dict[str, DraftRecordV1], receipts: dict[str, Any]
    ) -> None:
        await self._file.commit(
            {
                "schema_version": 1,
                "drafts": {key: asdict(value) for key, value in drafts.items()},
                "recent_draft_request_receipts": receipts,
            }
        )
        self._drafts, self._receipts = drafts, receipts
        active_tasks = {
            d.task_session_id for d in drafts.values() if d.status in _ACTIVE
        }
        for old in list(self.foreground._bindings.values()):
            if old not in active_tasks:
                self.foreground.release(old)

    def _transition(
        self, draft: DraftRecordV1, status: str, now: datetime
    ) -> DraftRecordV1:
        expires = now + (
            timedelta(days=7)
            if status in _TERMINAL
            else timedelta(hours=24)
            if status == "paused"
            else timedelta(minutes=10)
        )
        changes: dict[str, Any] = {
            "status": status,
            "updated_at": _stamp(now),
            "expires_at": _stamp(expires),
            "interaction_revision": draft.interaction_revision + 1,
        }
        if status in _TERMINAL | {"paused"}:
            changes.update(pending_selection=None, pending_confirmation=None)
        if status in _TERMINAL:
            changes.update(
                current_candidate=None,
                workspace_id=None,
                native_plan_input=None,
                planning_request_id=None,
            )
        return replace(draft, **changes)

    async def _sweep(self) -> None:
        now = self._clock()
        drafts = dict(self._drafts)
        for key, draft in list(drafts.items()):
            if draft.status in {"editing", "awaiting_user"} and now >= _date(
                draft.updated_at
            ) + timedelta(minutes=10):
                # Anchor deadlines to actual inactivity, not to the time of next query.
                draft = self._transition(
                    draft, "paused", _date(draft.updated_at) + timedelta(minutes=10)
                )
            if draft.status == "paused" and now >= _date(draft.expires_at):
                draft = self._transition(draft, "discarded", _date(draft.expires_at))
            if draft.status in _TERMINAL and now >= _date(draft.expires_at):
                del drafts[key]
            else:
                drafts[key] = draft
        receipts = {
            key: row
            for key, row in self._receipts.items()
            if now < _date(row["created_at"]) + timedelta(hours=24)
        }
        if drafts != self._drafts or receipts != self._receipts:
            await self._publish(drafts, receipts)

    @_finish_on_cancel
    async def async_recover(self) -> None:
        async with self._lock:
            data = await self._file.load()
            if data and data.get("schema_version") != 1:
                raise ValueError("Unsupported draft schema")
            drafts = {
                key: DraftRecordV1.from_dict(row)
                for key, row in data.get("drafts", {}).items()
            }
            # Expire persisted TTL before granting a fresh resume window on restart.
            for key, draft in list(drafts.items()):
                if draft.status in _ACTIVE:
                    paused_at = (
                        min(
                            self._clock(),
                            _date(draft.updated_at) + timedelta(minutes=10),
                        )
                        if draft.status in {"editing", "awaiting_user"}
                        else self._clock()
                    )
                    draft = self._transition(draft, "paused", paused_at)
                else:
                    draft = replace(
                        draft, pending_selection=None, pending_confirmation=None
                    )
                drafts[key] = draft
            await self._publish(drafts, data.get("recent_draft_request_receipts", {}))
            await self._sweep()
            self.foreground.clear()

    @_finish_on_cancel
    async def async_create(
        self,
        *,
        request_id: str,
        operation: str,
        input_data: Any,
        base_workflow_id: str | None = None,
        base_revision: int | None = None,
        source_turn_id: str | None = None,
        origin_endpoint_id: str | None = None,
    ) -> DraftRecordV1:
        if (
            not isinstance(request_id, str)
            or not 1 <= len(request_id) <= 200
            or operation
            not in {
                "create",
                "update",
                "revise",
                "delete",
                "run",
                "read",
                "capability_build",
                "complex_reasoning",
            }
        ):
            raise _error("invalid_request")
        if operation == "revise" and (
            not base_workflow_id or type(base_revision) is not int or base_revision < 1
        ):
            raise _error("invalid_request")
        encoded = json.dumps(
            input_data,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        identity = {
            "operation": operation,
            "base_workflow_id": base_workflow_id,
            "base_revision": base_revision,
            "input_hash": hashlib.sha256(encoded.encode()).hexdigest(),
            "origin_endpoint_id": origin_endpoint_id,
        }
        async with self._lock:
            await self._sweep()
            receipt = self._receipts.get(request_id)
            if receipt:
                if any(receipt[key] != value for key, value in identity.items()):
                    raise _error("idempotency_conflict")
                return deepcopy(self._drafts[receipt["draft_id"]])
            now = self._clock()
            draft = DraftRecordV1(
                str(uuid4()),
                str(uuid4()),
                source_turn_id,
                origin_endpoint_id,
                "editing",
                base_workflow_id,
                base_revision,
                None,
                None,
                None,
                (),
                None,
                _stamp(now),
                _stamp(now),
                _stamp(now + timedelta(minutes=10)),
            )
            receipts = dict(self._receipts)
            receipts[request_id] = {
                **identity,
                "draft_id": draft.draft_id,
                "task_session_id": draft.task_session_id,
                "created_at": _stamp(now),
            }
            receipts = dict(list(receipts.items())[-512:])
            await self._publish({**self._drafts, draft.draft_id: draft}, receipts)
            if origin_endpoint_id is not None:
                self.foreground.bind(origin_endpoint_id, draft.task_session_id)
            return deepcopy(draft)

    @_finish_on_cancel
    async def async_get(self, draft_id: str) -> DraftRecordV1 | None:
        async with self._lock:
            await self._sweep()
            return deepcopy(self._drafts.get(draft_id))

    @_finish_on_cancel
    async def async_foreground(self, endpoint_id: str) -> DraftRecordV1 | None:
        async with self._lock:
            await self._sweep()
            task = self.foreground.get(endpoint_id)
            return deepcopy(
                next(
                    (
                        d
                        for d in self._drafts.values()
                        if d.task_session_id == task
                        and d.origin_endpoint_id == endpoint_id
                        and d.status in _ACTIVE
                    ),
                    None,
                )
            )

    @_finish_on_cancel
    async def async_update(
        self,
        draft_id: str,
        *,
        expected_revision: int | None = None,
        expected_planning_request_id: str | None = None,
        **changes: Any,
    ) -> DraftRecordV1:
        allowed = {
            "status",
            "current_candidate",
            "pending_selection",
            "pending_confirmation",
            "reasoning_trace_ids",
            "workspace_id",
            "native_plan_input",
            "planning_request_id",
            "planner_ms",
        }
        if (
            changes.keys() - allowed
            or changes.get("status", "editing") not in _STATUSES
        ):
            raise _error("invalid_request")
        async with self._lock:
            await self._sweep()
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise _error("not_found")
            if (
                draft.status in _TERMINAL
                or draft.status == "paused"
                and changes.get("status") not in {"discarded", "editing"}
            ):
                raise _error("invalid_state")
            if (
                expected_revision is not None
                and draft.interaction_revision != expected_revision
            ):
                raise _error("stale_interaction")
            if (
                expected_planning_request_id is not None
                and draft.planning_request_id != expected_planning_request_id
            ):
                raise _error("stale_interaction")
            updated = replace(draft, **deepcopy(changes))
            updated = self._transition(updated, updated.status, self._clock())
            if updated.pending_selection and updated.pending_confirmation:
                raise _error("invalid_state")
            if (
                updated.pending_selection or updated.pending_confirmation
            ) and updated.status != "awaiting_user":
                raise _error("invalid_state")
            for pending in (updated.pending_selection, updated.pending_confirmation):
                if pending:
                    token = (
                        pending.selection_id
                        if isinstance(pending, PendingSelectionV1)
                        else pending.confirmation_id
                    )
                    if token in draft.consumed_interaction_ids:
                        raise _error("interaction_consumed")
                    if self._clock() >= _date(pending.expires_at):
                        raise _error("interaction_expired")
            await self._publish(
                {**self._drafts, draft_id: updated}, dict(self._receipts)
            )
            if updated.status == "awaiting_user" and updated.origin_endpoint_id:
                self.foreground.bind(
                    updated.origin_endpoint_id, updated.task_session_id
                )
            return deepcopy(updated)

    async def async_pause(self, draft_id: str) -> DraftRecordV1:
        return await self.async_update(draft_id, status="paused")

    async def async_discard(self, draft_id: str) -> DraftRecordV1:
        return await self.async_update(draft_id, status="discarded")

    @_finish_on_cancel
    async def async_resume(self, draft_id: str, *, endpoint_id: str) -> DraftRecordV1:
        async with self._lock:
            await self._sweep()
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise _error("not_found")
            if draft.origin_endpoint_id != endpoint_id:
                raise _error("no_foreground")
            if draft.status != "paused":
                raise _error("invalid_state")
            updated = self._transition(draft, "editing", self._clock())
            await self._publish(
                {**self._drafts, draft_id: updated}, dict(self._receipts)
            )
            self.foreground.bind(endpoint_id, updated.task_session_id)
            return deepcopy(updated)

    @_finish_on_cancel
    async def _consume(
        self, draft_id: str, kind: str, token: str, endpoint_id: str
    ) -> Any:
        async with self._lock:
            await self._sweep()
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise _error("not_found")
            if (
                draft.origin_endpoint_id != endpoint_id
                or self.foreground.get(endpoint_id) != draft.task_session_id
            ):
                raise _error("no_foreground")
            pending = getattr(draft, kind)
            if pending is None:
                raise _error("no_pending_interaction")
            if kind == "pending_confirmation" and token != pending.confirmation_id:
                raise _error("invalid_confirmation")
            if kind == "pending_selection" and token != pending.selection_id:
                raise _error("stale_selection")
            # Publish token consumption before any authority read can yield/fail.
            if len(draft.consumed_interaction_ids) >= 512:
                raise _error("interaction_limit")
            updated = replace(
                draft,
                **{kind: None},
                updated_at=_stamp(self._clock()),
                interaction_revision=draft.interaction_revision + 1,
                consumed_interaction_ids=(*draft.consumed_interaction_ids, token),
            )
            await self._publish(
                {**self._drafts, draft_id: updated}, dict(self._receipts)
            )
            return deepcopy(pending), updated.interaction_revision

    @_finish_on_cancel
    async def _complete_interaction(
        self, draft_id: str, revision: int, endpoint_id: str, pending: Any, result: Any
    ) -> Any:
        async with self._lock:
            draft = self._drafts.get(draft_id)
            if (
                draft is None
                or draft.status != "awaiting_user"
                or draft.interaction_revision != revision
            ):
                raise _error("stale_interaction")
            if (
                draft.origin_endpoint_id != endpoint_id
                or self.foreground.get(endpoint_id) != draft.task_session_id
            ):
                raise _error("no_foreground")
            if self._clock() >= _date(pending.expires_at):
                raise _error("interaction_expired")
            if isinstance(pending, PendingSelectionV1) and isinstance(
                result, PendingConfirmationV1
            ):
                updated = replace(
                    draft,
                    pending_confirmation=deepcopy(result),
                    interaction_revision=revision + 1,
                )
                await self._publish(
                    {**self._drafts, draft_id: updated}, dict(self._receipts)
                )
                if self._clock() >= _date(pending.expires_at):
                    raise _error("interaction_expired")
            return result

    async def async_select(
        self,
        draft_id: str,
        presentation_id: str,
        *,
        selection_id: str,
        endpoint_id: str,
        resolver: Any,
    ) -> Any:
        pending, revision = await self._consume(
            draft_id, "pending_selection", selection_id, endpoint_id
        )
        result = await resolver.validate_selection(pending, presentation_id)
        return await self._complete_interaction(
            draft_id, revision, endpoint_id, pending, result
        )

    async def async_confirm(
        self, draft_id: str, confirmation_id: str, *, endpoint_id: str, resolver: Any
    ) -> PendingConfirmationV1:
        pending, revision = await self._consume(
            draft_id, "pending_confirmation", confirmation_id, endpoint_id
        )
        result = await resolver.validate_confirmation(pending)
        return await self._complete_interaction(
            draft_id, revision, endpoint_id, pending, result
        )

    async def async_stage_proposal(
        self,
        draft_id: str,
        proposal: dict[str, Any],
        *,
        expected_revision: int | None = None,
        expected_request_id: str | None = None,
        planner_ms: float | None = None,
    ) -> DraftRecordV1:
        from .interaction import NativeProposalResolver
        from .native_client import validate_proposal

        validate_proposal(proposal)
        return await self.async_update(
            draft_id,
            expected_revision=expected_revision,
            expected_planning_request_id=expected_request_id,
            status="awaiting_user",
            current_candidate=proposal,
            planner_ms=planner_ms,
            pending_selection=NativeProposalResolver(
                None, proposal, clock=self._clock
            ).selection()
            if proposal["ambiguities"]
            else None,
            pending_confirmation=None
            if proposal["ambiguities"]
            else proposal_confirmation(proposal, self._clock()),
        )
