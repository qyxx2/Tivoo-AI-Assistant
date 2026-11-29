"""O(1) lifecycle markers; no HA calls, I/O, audio data or business decisions."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from math import ceil, isfinite

from .models import (
    ConversationEvent,
    ResponseKind,
    Route,
    ToolRecord,
    TurnStatus,
    TurnSummary,
)
from .tools import LocalToolCall, QwenToolCall, _duration

_LOGGER = logging.getLogger(__name__)

_MARK_ORDER = {
    "speech_start": 0,
    "speech_end": 1,
    "stt_final": 2,
    "local_route": 3,
    "playing": 4,
    "completed": 5,
}


@dataclass(slots=True)
class _Draft:
    turn_id: str
    session_id: str
    parent_turn_id: str | None
    is_followup: bool
    started_at: datetime | None = None
    marks: dict[str, float] = field(default_factory=dict)
    route: Route = "unresolved"
    response_kind: ResponseKind = "none"
    user_text: str = ""
    assistant_text: str | None = None
    events: list[ConversationEvent] = field(default_factory=list)
    failure: dict[str, str] | None = None
    local_action_result: str | None = None
    tools: list[ToolRecord] = field(default_factory=list)
    local_calls: list[tuple[LocalToolCall, int]] = field(default_factory=list)

    qwen_calls: dict[str, tuple[QwenToolCall, int, int]] = field(default_factory=dict)
    milestones: dict[str, object] = field(default_factory=dict)
    turn_started_mono: float | None = None
    guard_times: dict[str, float] = field(default_factory=dict)
    guard_decisions: dict[str, int] = field(default_factory=dict)
    guard_latencies: list[int] = field(default_factory=list)
    guard_score_last: float | None = None
    guard_score_min: float | None = None
    guard_score_max: float | None = None
    qwen_final: bool = False

    def mark(self, name: str, mono: float) -> bool:
        """First valid observation wins; reject nonfinite or reversed clocks."""
        if name in self.marks or not isfinite(mono):
            return False
        if self.marks and mono < next(reversed(self.marks.values())):
            return False
        if self.marks and _MARK_ORDER[name] < _MARK_ORDER[next(reversed(self.marks))]:
            return False
        self.marks[name] = mono
        return True

    def event(self, *, mono: float, kind, source, text: str, result=None) -> None:
        start = self.marks.get("speech_start")
        self.events.append(
            ConversationEvent(
                offset_ms=round((mono - start) * 1000) if start is not None else None,
                kind=kind,
                source=source,
                text=text,
                result=result,
            )
        )


def _failure(value: dict | None) -> dict[str, str] | None:
    """Keep only the caller's brief reason, never provider payloads or tokens."""
    if value is None:
        return None
    category = value.get("category")
    summary = value.get("summary")
    return {
        "category": category[:64] if isinstance(category, str) else "unknown",
        "summary": summary[:256] if isinstance(summary, str) else "",
    }


class ControlCenterObserver:
    """Observe already-correlated turn events and return one frozen terminal.

    Callers validate session/generation/response/playback identity before calling;
    this core additionally isolates drafts by Context id and ignores retired ids.
    It never reads a clock: every time comes from the same caller-owned clock.
    """

    def __init__(self, *, on_frozen: Callable[[TurnSummary], None] | None = None) -> None:
        self._on_frozen = on_frozen
        self._active: dict[str, _Draft] = {}

    def begin_turn(
        self,
        turn_id: str,
        session_id: str,
        *,
        parent_turn_id: str | None,
        is_followup: bool,
        mono: float | None = None,
    ) -> None:
        if turn_id not in self._active:
            self._active[turn_id] = _Draft(
                turn_id,
                session_id,
                parent_turn_id if is_followup else None,
                is_followup,
                turn_started_mono=(
                    mono if mono is not None and isfinite(mono) else None
                ),
            )

    def active(self, turn_id: str) -> bool:
        return turn_id in self._active

    def speech_started(
        self, turn_id: str, *, mono: float, started_at: datetime
    ) -> None:
        draft = self._active.get(turn_id)
        if draft is None or started_at.utcoffset() is None:
            return
        if draft.mark("speech_start", mono):
            draft.started_at = started_at.astimezone(UTC)

    def speech_ended(self, turn_id: str, *, mono: float) -> None:
        if (draft := self._active.get(turn_id)) is not None:
            draft.mark("speech_end", mono)

    def stt_final(self, turn_id: str, text: str, *, mono: float) -> None:
        draft = self._active.get(turn_id)
        if draft is None or not text.strip() or not draft.mark("stt_final", mono):
            return
        draft.user_text = text
        draft.event(mono=mono, kind="user", source="sherpa", text=text)

    def local_route_finished(
        self,
        turn_id: str,
        *,
        handled: bool,
        response_kind: str,
        speech: str | None,
        mono: float,
    ) -> None:
        draft = self._active.get(turn_id)
        if draft is None or not draft.mark("local_route", mono):
            return
        if not handled:
            draft.route = "qwen"
            draft.response_kind = "conversation"
            draft.event(
                mono=mono, kind="local", source="local", text="未匹配，交给 Qwen"
            )
            return
        draft.route = "local"
        if response_kind == "action_done" and draft.local_action_result is not None:
            response_kind = draft.local_action_result
        draft.response_kind = {
            "action_done": "action",
            "partial_action_done": "action",
            "query_answer": "query",
            "sentence": "sentence",
        }.get(response_kind, "none")
        if response_kind in {"partial_action_done", "error"}:
            text = "部分完成" if response_kind == "partial_action_done" else "操作失败"
            result = "partial" if response_kind == "partial_action_done" else "failed"
            draft.failure = {"category": "local", "summary": text}
        elif response_kind == "action_done":
            text, result = "已完成", "success"
        else:
            text, result = speech, None
            draft.assistant_text = speech
        if text:
            draft.event(
                mono=mono, kind="local", source="local", text=text, result=result
            )

    def record_service_call(
        self,
        turn_id: str,
        domain: str,
        service: str,
        service_data: dict,
        *,
        mono: float,
    ) -> None:
        """Record an exact-Context service start without inventing a terminal."""
        draft = self._active.get(turn_id)
        if draft is None or not isfinite(mono):
            return
        call = LocalToolCall.capture(domain, service, service_data)
        tool = call.record(f"local:{len(draft.tools) + 1}")
        start = draft.marks.get("speech_start")
        draft.local_calls.append((call, len(draft.events)))
        draft.tools.append(tool)
        draft.events.append(
            ConversationEvent(
                offset_ms=round((mono - start) * 1000) if start is not None else None,
                kind="tool",
                source="local",
                text=tool.display_text,
                result=tool.result,
                tool_call_id=tool.tool_call_id,
            )
        )

    def apply_local_intent_result(
        self, turn_id: str, intent_response, *, mono: float
    ) -> None:
        """Use actual typed target results; HA success is not a physical readback."""
        draft = self._active.get(turn_id)
        if draft is None or not isfinite(mono):
            return
        # Current Core uses ACTION_DONE even with failed targets; preserve the
        # same partial/failure observation as legacy partial_action_done.
        if (
            intent_response.response_type.value
            in {"action_done", "partial_action_done"}
            and intent_response.failed_results
        ):
            draft.local_action_result = (
                "partial_action_done" if intent_response.success_results else "error"
            )
        for index, (call, event_index) in enumerate(draft.local_calls):
            tool = call.record(draft.tools[index].tool_call_id, intent_response)
            draft.tools[index] = tool
            draft.events[event_index] = replace(
                draft.events[event_index],
                text=tool.display_text,
                result=tool.result,
            )

    def qwen_tool_event(self, turn_id: str, event: Mapping, *, mono: float) -> None:
        """Aggregate a bridge-validated lifecycle once per callId, in memory only."""
        draft = self._active.get(turn_id)
        call_id = event.get("callId")
        if (
            draft is None
            or not isfinite(mono)
            or event.get("type") != "tool.call"
            or not isinstance(call_id, str)
            or not 0 < len(call_id) <= 256
            or event.get("status") not in {"received", "running", "completed", "failed"}
        ):
            return
        item = draft.qwen_calls.get(call_id)
        if item is None:
            call = QwenToolCall(call_id)
            call.update(event, mono)
            tool = call.record()
            event_index, tool_index = len(draft.events), len(draft.tools)
            draft.qwen_calls[call_id] = (call, event_index, tool_index)
            draft.tools.append(tool)
            start = draft.marks.get("speech_start")
            draft.events.append(
                ConversationEvent(
                    offset_ms=round((mono - start) * 1000)
                    if start is not None
                    else None,
                    kind="tool",
                    source="qwen",
                    text=tool.display_text,
                    result=tool.result,
                    tool_call_id=tool.tool_call_id,
                )
            )
        else:
            call, event_index, tool_index = item
            call.update(event, mono)
            tool = call.record()
            draft.tools[tool_index] = tool
            draft.events[event_index] = replace(
                draft.events[event_index],
                text=tool.display_text,
                result=tool.result,
            )

    def qwen_result(
        self,
        turn_id: str,
        transcript: str,
        owner_timings: Mapping[str, int],
        *,
        mono: float,
    ) -> None:
        """Import only the validated final assistant reply and existing owner clock."""
        draft = self._active.get(turn_id)
        if draft is None or draft.qwen_final or not isfinite(mono):
            return
        draft.qwen_final = True
        if transcript.strip():
            draft.assistant_text = transcript
            draft.event(mono=mono, kind="assistant", source="qwen", text=transcript)
        for name in ("first_output", "playback_playing", "playback_completed"):
            value = _duration(owner_timings.get(name))
            if value is not None:
                draft.milestones[f"qwen_{name}_ms"] = value

    def endpoint_source(self, turn_id: str, source: str, *, mono: float) -> None:
        """Record the first terminal input classification for one active turn."""
        draft = self._active.get(turn_id)
        if (
            draft is None
            or source not in {"device", "server_target", "timeout", "cancel"}
            or not isfinite(mono)
            or "endpoint_source" in draft.milestones
        ):
            return
        draft.milestones["endpoint_source"] = source
        draft.guard_times.setdefault("endpoint_ms", mono)

    def guard_event(
        self,
        turn_id: str,
        event: str,
        summary: Mapping[str, object],
        *,
        mono: float,
    ) -> None:
        """Aggregate a bounded allow-list of Guard telemetry for one live turn."""
        draft = self._active.get(turn_id)
        if draft is None or not isfinite(mono) or not isinstance(summary, Mapping):
            return

        guard = draft.milestones.setdefault("guard", {})
        if not isinstance(guard, dict):
            return

        anchor = guard.setdefault("anchor", {})
        if not isinstance(anchor, dict):
            return

        root = summary.get("anchor_session_id")
        generation = summary.get("conversation_generation")
        if isinstance(root, str) and 0 < len(root) <= 128:
            anchor.setdefault("root_session_id", root)
        if type(generation) is int and generation >= 0:
            anchor.setdefault("generation", generation)

        anchor_events = {
            "anchor_ready": ("ready", "ready_ms"),
            "followup_anchor_reused": ("reused", "reused_ms"),
            "anchor_failed": ("failed", "failed_ms"),
            "anchor_replaced": ("replaced", "replaced_ms"),
            "anchor_destroyed": ("destroyed", "destroyed_ms"),
        }
        if event in anchor_events:
            status, timing = anchor_events[event]
            anchor["status"] = status
            draft.guard_times.setdefault(f"anchor.{timing}", mono)
            previous = summary.get("previous_anchor_session_id")
            if isinstance(previous, str) and 0 < len(previous) <= 128:
                anchor["previous_root_session_id"] = previous
            reason = summary.get("reason")
            if isinstance(reason, str) and reason:
                anchor["reason"] = reason[:128]
            return

        if event == "analysis":
            decision = summary.get("decision")
            if decision in {
                "target",
                "non_target",
                "uncertain",
                "insufficient_speech",
                "degraded",
            }:
                draft.guard_decisions[decision] = (
                    draft.guard_decisions.get(decision, 0) + 1
                )

            score = summary.get("score")
            if type(score) in (int, float) and isfinite(float(score)):
                value = float(score)
                draft.guard_score_last = value
                draft.guard_score_min = (
                    value
                    if draft.guard_score_min is None
                    else min(draft.guard_score_min, value)
                )
                draft.guard_score_max = (
                    value
                    if draft.guard_score_max is None
                    else max(draft.guard_score_max, value)
                )

            latency = summary.get("inference_ms")
            if (
                type(latency) is int
                and 0 <= latency <= 60_000
                and len(draft.guard_latencies) < 256
            ):
                draft.guard_latencies.append(latency)

            state = summary.get("state")
            if decision == "target" and state == "target_active":
                end_offset = summary.get("end_offset")
                if type(end_offset) is int and end_offset >= 0:
                    guard["last_target_offset"] = end_offset
            if state == "target_grace":
                draft.guard_times.setdefault("target_grace_ms", mono)
            return

        if event == "target_active":
            first = summary.get("first_target_offset")
            last = summary.get("last_target_offset")
            if type(first) is int and first >= 0:
                guard.setdefault("first_target_offset", first)
            if type(last) is int and last >= 0:
                guard["last_target_offset"] = last
            draft.guard_times.setdefault("first_target_ms", mono)
            return

        if event == "target_ended":
            last = summary.get("last_target_offset")
            requested = summary.get("requested_end_offset")
            if type(last) is int and last >= 0:
                guard["last_target_offset"] = last
            if type(requested) is int and requested >= 0:
                guard["requested_end_offset"] = requested
            draft.guard_times.setdefault("target_ended_ms", mono)
            return

        if event == "no_target":
            deadline = summary.get("deadline_ms")
            evidence = summary.get("evidence_ms")
            no_target: dict[str, int] = {}
            if type(deadline) is int and 0 < deadline <= 60_000:
                no_target["deadline_ms"] = deadline
            if type(evidence) is int and 0 <= evidence <= 60_000:
                no_target["evidence_ms"] = evidence
            if no_target:
                guard["no_target"] = no_target
            draft.guard_times.setdefault("no_target_ms", mono)
            return

        if event == "fallback":
            reason = summary.get("reason")
            if isinstance(reason, str) and reason:
                guard.setdefault("fallback_reason", reason[:128])
            draft.guard_times.setdefault("fallback_ms", mono)

    def playback_state(
        self, turn_id: str, state: str, *, mono: float
    ) -> TurnSummary | None:
        """Accept matching playback only; business failure uses explicit terminate."""
        draft = self._active.get(turn_id)
        if draft is None:
            return None
        if state == "playing":
            draft.mark("playing", mono)
        elif (
            state == "completed"
            and draft.user_text
            and draft.route != "unresolved"
            and draft.mark("completed", mono)
        ):
            return self._freeze(draft, "failed" if draft.failure else "success", mono)
        return None

    def terminate(
        self,
        turn_id: str,
        status: str,
        *,
        mono: float,
        failure: dict | None = None,
    ) -> TurnSummary | None:
        """Record an explicit failed/cancelled/interrupted business terminal."""
        draft = self._active.get(turn_id)
        if draft is None:
            return None
        if status not in {"failed", "cancelled", "interrupted"}:
            raise ValueError("terminate requires failed, cancelled or interrupted")
        if failure is not None:
            draft.failure = _failure(failure)
        return self._freeze(draft, status, mono)

    def _freeze(self, draft: _Draft, status: TurnStatus, mono: float) -> TurnSummary:
        marks = draft.marks
        start = marks.get("speech_start")
        valid_end = isfinite(mono) and (
            not marks or mono >= next(reversed(marks.values()))
        )
        total = (
            round((mono - start) * 1000) if start is not None and valid_end else None
        )
        prepare = "qwen_prepare_ms" if draft.route == "qwen" else "response_prepare_ms"
        boundaries = (
            ("speech_capture_ms", "speech_start", "speech_end"),
            ("stt_finalize_ms", "speech_end", "stt_final"),
            ("local_route_ms", "stt_final", "local_route"),
            (prepare, "local_route", "playing"),
            ("playback_ms", "playing", "completed"),
        )
        segments = {
            name: round((marks[end] - marks[begin]) * 1000)
            for name, begin, end in boundaries
            if begin in marks and end in marks
        }
        milestones = dict(draft.milestones)
        guard = milestones.get("guard")
        if isinstance(guard, dict):
            guard = dict(guard)
            anchor = guard.get("anchor")
            if isinstance(anchor, dict):
                anchor = dict(anchor)
                guard["anchor"] = anchor

            if draft.turn_started_mono is not None:
                for name, observed in draft.guard_times.items():
                    value = round((observed - draft.turn_started_mono) * 1000)
                    if name.startswith("anchor.") and isinstance(anchor, dict):
                        anchor[name.split(".", 1)[1]] = value
                    elif name != "endpoint_ms":
                        guard[name] = value

            backend: dict[str, object] = {}
            if draft.guard_decisions:
                backend["decisions"] = dict(draft.guard_decisions)
            if draft.guard_score_last is not None:
                backend["score"] = {
                    "last": draft.guard_score_last,
                    "min": draft.guard_score_min,
                    "max": draft.guard_score_max,
                }
            if draft.guard_latencies:
                ordered = sorted(draft.guard_latencies)

                def percentile(fraction: float) -> int:
                    return ordered[max(0, ceil(len(ordered) * fraction) - 1)]

                backend["inference_ms"] = {
                    "last": draft.guard_latencies[-1],
                    "p50": percentile(0.50),
                    "p95": percentile(0.95),
                }
            if backend:
                guard["backend"] = backend
            milestones["guard"] = guard

        if draft.qwen_calls:
            calls = [item[0] for item in draft.qwen_calls.values()]
            milestones["tool_count"] = len(calls)
            if all(
                call.started is not None
                and call.ended is not None
                and call.ended >= call.started
                for call in calls
            ):
                milestones["tool_span_ms"] = round(
                    (
                        max(call.ended for call in calls)
                        - min(call.started for call in calls)
                    )
                    * 1000
                )
        summary = TurnSummary(
            turn_id=draft.turn_id,
            session_id=draft.session_id,
            parent_turn_id=draft.parent_turn_id,
            is_followup=draft.is_followup,
            started_at=draft.started_at,
            route=draft.route,
            response_kind=draft.response_kind,
            status=status,
            user_text=draft.user_text,
            assistant_text=draft.assistant_text,
            total_ms=total,
            segments=segments,
            milestones={
                **milestones,
                "breakdown_partial": total is None or len(segments) != len(boundaries),
            },
            events=tuple(draft.events),
            tools=tuple(draft.tools),
            failure=draft.failure,
        )
        del self._active[draft.turn_id]
        if self._on_frozen is not None:
            try:
                self._on_frozen(summary)
            except Exception:
                _LOGGER.warning("Control Center frozen summary publication failed", exc_info=True)
        return summary
