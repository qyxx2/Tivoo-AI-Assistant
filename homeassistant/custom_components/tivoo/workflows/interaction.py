"""Backend-owned candidate sets, endpoint foreground and reference-only links.

No method here mutates Registry or infers run success. Callers must still use
CommandService CAS after consuming a confirmation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any
from uuid import uuid4

from .command import WorkflowCommandError
from .models import StepSpecV1

_LOGGER = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _date(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("UTC timestamp required")
    return parsed.astimezone(UTC)


def _error(code: str) -> WorkflowCommandError:
    return WorkflowCommandError(code, code)


def _finish_on_cancel(method):
    """Keep an in-flight durable operation serialized after transport cancellation."""

    @wraps(method)
    async def guarded(*args, **kwargs):
        task = asyncio.create_task(method(*args, **kwargs))
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        # Retrieve any exception even when the caller has disappeared.
        result = task.result()
        if cancelled:
            raise asyncio.CancelledError
        return result

    return guarded


@dataclass(frozen=True)
class CandidateReferenceV1:
    presentation_id: str
    stable_ref: str
    workflow_id: str | None
    revision: int | None
    display_summary: dict[str, Any]
    run_id: str | None = None


@dataclass(frozen=True)
class PendingSelectionV1:
    selection_id: str
    purpose: str
    candidate_set_revision: str
    candidates: tuple[CandidateReferenceV1, ...]
    created_at: str
    expires_at: str

    def presentations(self) -> list[dict[str, Any]]:
        """Only these fields go to a model; stable references stay backend-owned."""
        return json.loads(
            json.dumps(
                [
                    {
                        "presentation_id": c.presentation_id,
                        "display_summary": c.display_summary,
                    }
                    for c in self.candidates
                ]
            )
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PendingSelectionV1:
        return cls(
            **{
                **data,
                "candidates": tuple(
                    CandidateReferenceV1(**row) for row in data["candidates"]
                ),
            }
        )


@dataclass(frozen=True)
class PendingConfirmationV1:
    confirmation_id: str
    operation: str
    workflow_id: str
    expected_revision: int
    candidate_snapshot_summary: dict[str, Any]
    side_effect_class: str
    created_at: str
    expires_at: str
    proposal_id: str | None = None
    proposal_digest: str | None = None
    source_config_hash: str | None = None


class ForegroundTaskState:
    """Ephemeral binding only; no fallback to the most recent draft."""

    def __init__(self) -> None:
        self._bindings: dict[str, str] = {}

    def bind(self, endpoint_id: str, task_session_id: str) -> None:
        self._bindings[endpoint_id] = task_session_id

    def get(self, endpoint_id: str) -> str | None:
        return self._bindings.get(endpoint_id)

    def release(self, task_session_id: str) -> None:
        for endpoint, task in list(self._bindings.items()):
            if task == task_session_id:
                del self._bindings[endpoint]

    def clear(self) -> None:
        self._bindings.clear()


def _selection(
    candidates: list[CandidateReferenceV1], purpose: str, now: datetime
) -> PendingSelectionV1:
    digest = hashlib.sha256(
        json.dumps([c.stable_ref for c in candidates]).encode()
    ).hexdigest()
    return PendingSelectionV1(
        str(uuid4()),
        purpose,
        digest,
        tuple(candidates),
        _stamp(now),
        _stamp(now + timedelta(minutes=2)),
    )


class CandidateResolver:
    """Read current facts, retain presentation order, and never auto-select N>1."""

    def __init__(
        self, reads: Any, *, clock: Callable[[], datetime] = _now, read_run: Any = None
    ) -> None:
        self._reads = reads
        self._clock = clock
        self._read_run = read_run

    async def _candidate(
        self, workflow_id: str, presentation_id: str
    ) -> CandidateReferenceV1:
        detail = await self._reads.async_get(workflow_id)
        definition = detail["definition"]
        pending_steps = [StepSpecV1.from_dict(step) for step in definition["steps"]]
        actions = []
        while pending_steps and len(actions) < 8:
            step = pending_steps.pop(0)
            raw = step.as_dict()
            actions.append(
                {
                    key: raw[key]
                    for key in (
                        "type",
                        "alias",
                        "service_binding_id",
                        "target_binding_ids",
                        "entity_binding_id",
                        "capability_binding_id",
                    )
                    if key in raw
                }
            )
            pending_steps[0:0] = step.child_steps()
        summary = {
            "name": definition["name"],
            "trigger": definition["trigger"],
            # Bounded display facts, never copy full action payloads into pending state.
            "actions": actions,
        }
        revision = definition["revision"]
        return CandidateReferenceV1(
            presentation_id,
            f"workflow:{workflow_id}@{revision}",
            workflow_id,
            revision,
            summary,
        )

    def confirmation(
        self,
        candidate: CandidateReferenceV1,
        *,
        operation: str = "delete",
        side_effect_class: str = "destructive",
    ) -> PendingConfirmationV1:
        if candidate.workflow_id is None or candidate.revision is None:
            raise _error("invalid_request")
        now = self._clock()
        return PendingConfirmationV1(
            str(uuid4()),
            operation,
            candidate.workflow_id,
            candidate.revision,
            candidate.display_summary,
            side_effect_class,
            _stamp(now),
            _stamp(now + timedelta(minutes=2)),
        )

    async def resolve_workflow(
        self, query: str, *, purpose: str = "revise"
    ) -> str | CandidateReferenceV1 | PendingSelectionV1 | PendingConfirmationV1:
        rows = await self._reads.async_search(query)
        if not rows:
            return "no_match"
        candidates = [
            await self._candidate(row["workflow_id"], str(i))
            for i, row in enumerate(rows, 1)
        ]
        if len(candidates) > 1:
            return _selection(candidates, purpose, self._clock())
        return (
            self.confirmation(candidates[0]) if purpose == "delete" else candidates[0]
        )

    async def validate_selection(
        self, pending: PendingSelectionV1, presentation_id: str
    ) -> CandidateReferenceV1 | PendingConfirmationV1:
        if self._clock() >= _date(pending.expires_at):
            raise _error("interaction_expired")
        # Validate the complete presented set, including candidates not selected.
        for candidate in pending.candidates:
            if candidate.run_id:
                if (
                    self._read_run is None
                    or await self._read_run(candidate.run_id) is None
                ):
                    raise _error("stale_selection")
                continue
            try:
                current = await self._reads.async_get(candidate.workflow_id)
            except WorkflowCommandError as err:
                if err.code != "not_found":
                    raise
                raise _error("stale_selection") from None
            if current["definition"]["revision"] != candidate.revision:
                raise _error("stale_selection")
        selected = next(
            (c for c in pending.candidates if c.presentation_id == presentation_id),
            None,
        )
        if selected is None:
            raise _error("invalid_selection")
        return self.confirmation(selected) if pending.purpose == "delete" else selected

    async def validate_confirmation(
        self, pending: PendingConfirmationV1
    ) -> PendingConfirmationV1:
        if self._clock() >= _date(pending.expires_at):
            raise _error("interaction_expired")
        try:
            current = await self._reads.async_get(pending.workflow_id)
        except WorkflowCommandError as err:
            if err.code != "not_found":
                raise
            raise _error("stale_confirmation") from None
        if current["definition"]["revision"] != pending.expected_revision:
            raise _error("stale_confirmation")
        return pending


class InteractionLinkIndex:
    """Rebuildable reference projection. IO failures only degrade references.

    read_run is an optional async Run Journal adapter; B9 does not wire the global
    runtime. Returned facts always come from ReadService/Journal, never the links.
    """

    def __init__(
        self,
        hass: Any,
        reads: Any,
        *,
        clock: Callable[[], datetime] = _now,
        read_run: Any = None,
    ) -> None:
        from .drafts import _JsonFile

        self._file = _JsonFile(hass, "interaction_links.json")
        self._resolver = CandidateResolver(reads, clock=clock, read_run=read_run)
        self._reads = reads
        self._read_run = read_run
        self._clock = clock
        self._links: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()
        self.degraded = False

    def _live(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        fields = {
            "turn_id",
            "task_session_id",
            "draft_id",
            "workflow_id",
            "revision",
            "run_ids",
            "operation",
            "endpoint_id",
            "created_at",
        }
        if not isinstance(rows, list):
            raise TypeError("Expected link rows")
        cutoff = self._clock() - timedelta(hours=24)
        result = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != fields:
                raise ValueError("Invalid link fields")
            if row["operation"] not in {"create", "revise", "delete", "run", "read"}:
                raise ValueError("Invalid link operation")
            if (
                not isinstance(row["task_session_id"], str)
                or not row["task_session_id"]
            ):
                raise ValueError("Missing task reference")
            for key in (
                "turn_id",
                "task_session_id",
                "draft_id",
                "workflow_id",
                "endpoint_id",
            ):
                if row[key] is not None and (
                    not isinstance(row[key], str) or not 1 <= len(row[key]) <= 300
                ):
                    raise ValueError("Invalid link reference")
            if row["revision"] is not None and (
                type(row["revision"]) is not int or row["revision"] < 1
            ):
                raise ValueError("Invalid link revision")
            if (
                not isinstance(row["run_ids"], list)
                or len(row["run_ids"]) > 50
                or any(
                    not isinstance(ref, str) or not 1 <= len(ref) <= 300
                    for ref in row["run_ids"]
                )
            ):
                raise ValueError("Invalid run reference")
            created = _date(row["created_at"])
            if cutoff < created <= self._clock():
                result.append(deepcopy(row))
        return result[-4096:]

    @_finish_on_cancel
    async def async_recover(self) -> None:
        async with self._lock:
            try:
                data = await self._file.load()
                if data and data.get("schema_version") != 1:
                    raise ValueError("Unsupported link schema")
                self._links = self._live(data.get("links", []))
                self.degraded = False
            except (OSError, ValueError, TypeError, KeyError):
                self._links = []
                self.degraded = True
                _LOGGER.warning("Workflow interaction links unavailable")

    @_finish_on_cancel
    async def async_rebuild(self, references: list[dict[str, Any]]) -> bool:
        """Replay references from mutation metadata/Draft/Run links, never facts.

        Owning runtime recovery supplies these rows; missing sources may yield a
        partial index. This does not write Registry or Run Journal.
        """
        async with self._lock:
            try:
                rows = self._live(references)
                await self._file.commit({"schema_version": 1, "links": rows})
            except (OSError, ValueError, TypeError, KeyError):
                self.degraded = True
                _LOGGER.warning("Workflow interaction link rebuild unavailable")
                return False
            self._links = rows
            self.degraded = False
            return True

    @_finish_on_cancel
    async def record(
        self,
        *,
        turn_id: str | None,
        task_session_id: str,
        draft_id: str | None,
        workflow_id: str | None,
        revision: int | None,
        run_ids: list[str],
        operation: str,
        endpoint_id: str | None,
    ) -> bool:
        async with self._lock:
            row = {
                "turn_id": turn_id,
                "task_session_id": task_session_id,
                "draft_id": draft_id,
                "workflow_id": workflow_id,
                "revision": revision,
                "run_ids": list(run_ids),
                "operation": operation,
                "endpoint_id": endpoint_id,
                "created_at": _stamp(self._clock()),
            }
            try:
                rows = self._live([*self._links, row])
                await self._file.commit({"schema_version": 1, "links": rows})
            except (OSError, ValueError, TypeError):
                self.degraded = True
                _LOGGER.warning("Workflow interaction link write unavailable")
                return False
            self._links = rows
            self.degraded = False
            return True

    async def resolve_recent(
        self, endpoint_id: str, reference: str, window: timedelta = timedelta(hours=24)
    ) -> Any:
        if reference not in {"刚刚", "最近", "just_now", "recent"} or not timedelta(
            0
        ) < window <= timedelta(hours=24):
            raise _error("invalid_request")
        cutoff = self._clock() - window
        rows = [
            r
            for r in self._links
            if r["endpoint_id"] == endpoint_id and _date(r["created_at"]) > cutoff
        ]
        candidates, facts, seen = [], {}, set()
        for row in rows:
            # A run link refers to the run; a mutation/read link refers to workflow.
            refs = [("run", r) for r in row["run_ids"]] or [
                ("workflow", row["workflow_id"])
            ]
            for kind, ref in refs:
                if ref is None or (kind, ref) in seen:
                    continue
                seen.add((kind, ref))
                pid = str(len(candidates) + 1)
                if kind == "run":
                    if self._read_run is None:
                        continue
                    fact = await self._read_run(ref)
                    if fact is None:
                        continue
                    candidate = CandidateReferenceV1(
                        pid,
                        f"run:{ref}",
                        row["workflow_id"],
                        row["revision"],
                        {"run_id": ref},
                        run_id=ref,
                    )
                else:
                    try:
                        candidate = await self._resolver._candidate(ref, pid)
                        fact = await self._reads.async_get(ref)
                    except WorkflowCommandError as err:
                        if err.code != "not_found":
                            raise
                        continue
                candidates.append(candidate)
                facts[candidate.stable_ref] = fact
        if not candidates:
            return "no_match"
        if len(candidates) > 1:
            return _selection(candidates, "read", self._clock())
        return facts[candidates[0].stable_ref]


def proposal_digest(proposal: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            proposal,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def proposal_confirmation(
    proposal: dict[str, Any], now: datetime
) -> PendingConfirmationV1:
    """Bind the one-shot token to the complete saved proposal, including its hash."""
    return PendingConfirmationV1(
        confirmation_id=str(uuid4()),
        operation=proposal["operation"],
        workflow_id=proposal.get("target_entity_id") or proposal["proposal_id"],
        expected_revision=0,
        candidate_snapshot_summary={
            "summary": proposal["summary"],
            "warnings": proposal["warnings"],
        },
        side_effect_class="destructive"
        if proposal["operation"] == "delete"
        else "configuration",
        created_at=_stamp(now),
        expires_at=_stamp(now + timedelta(minutes=2)),
        proposal_id=proposal["proposal_id"],
        proposal_digest=proposal_digest(proposal),
        source_config_hash=proposal.get("source_config_hash"),
    )


class NativeProposalResolver:
    """Reuse DraftStore's consumption/CAS/foreground gate with native HA hashes."""

    def __init__(self, client: Any, proposal: dict[str, Any], *, clock=_now) -> None:
        self._client = client
        self._proposal = deepcopy(proposal)
        self._clock = clock

    async def validate_confirmation(
        self, pending: PendingConfirmationV1
    ) -> PendingConfirmationV1:
        if self._clock() >= _date(pending.expires_at):
            raise _error("interaction_expired")
        if pending.proposal_id != self._proposal[
            "proposal_id"
        ] or pending.proposal_digest != proposal_digest(self._proposal):
            raise _error("stale_confirmation")
        if self._proposal["operation"] in {"update", "delete"}:
            current = await self._client.async_get(pending.workflow_id)
            if current.get("config_hash") != pending.source_config_hash:
                raise _error("conflict")
        return pending

    def selection(self) -> PendingSelectionV1 | None:
        candidates = []
        for ambiguity in self._proposal["ambiguities"]:
            ids = re.findall(r"(?<![\w.])[a-z_]+\.[a-z0-9_]+(?![\w.])", ambiguity)
            if len(ids) != 1:
                return None  # General clarifying questions remain awaiting_user.
            candidates.append(
                CandidateReferenceV1(
                    str(len(candidates) + 1), ids[0], None, None, {"name": ambiguity}
                )
            )
        return (
            _selection(candidates, "native_entity", self._clock())
            if len(candidates) > 1
            else None
        )

    async def validate_selection(
        self, pending: PendingSelectionV1, presentation_id: str
    ) -> CandidateReferenceV1:
        if self._clock() >= _date(pending.expires_at):
            raise _error("interaction_expired")
        current = self.selection()
        if (
            current is None
            or current.candidate_set_revision != pending.candidate_set_revision
        ):
            raise _error("stale_selection")
        selected = next(
            (c for c in pending.candidates if c.presentation_id == presentation_id),
            None,
        )
        if selected is None:
            raise _error("invalid_selection")
        # This is only a reference for replanning. The service revalidates discovery
        # and current entity facts before producing a confirmable proposal.
        return selected
