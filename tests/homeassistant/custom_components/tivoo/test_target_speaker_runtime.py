"""Conversation-scoped WakeAnchor runtime contracts for Target Speaker Guard V1."""

from __future__ import annotations

import asyncio
from collections import deque

import pytest
from custom_components.tivoo.target_speaker.backend import AnchorReady
from custom_components.tivoo.target_speaker.models import (
    GuardDecision,
    GuardState,
    SpeakerAnalysis,
)
from custom_components.tivoo.target_speaker.reference import (
    WakeReference,
    WakeReferenceFailure,
)
from custom_components.tivoo.target_speaker.runtime import TargetSpeakerGuardRuntime

FIRST = "11111111-1111-4111-8111-111111111111"
FOLLOWUP = "22222222-2222-4222-8222-222222222222"
SECOND_WAKE = "33333333-3333-4333-8333-333333333333"


def _reference(session_id: str) -> WakeReference:
    return WakeReference(
        session_id=session_id,
        total_pcm_bytes=64_000,
        wake_word_length_samples=8_000,
        wake_event_offset_samples=16_000,
        reference_start_afe_sample=123_456,
        pcm=b"\x01\x00" * 32_000,
    )


class _FakeClient:
    def __init__(self, decisions=()) -> None:
        self.decisions = deque(decisions)
        self.opened: list[str] = []
        self.closed = False
        self.calls: list[tuple[str, int, int]] = []
        self.opened_event = asyncio.Event()
        self.analysis_started = asyncio.Event()
        self.release_analysis: asyncio.Event | None = None

    async def async_open(self, anchor: WakeReference) -> AnchorReady:
        self.opened.append(anchor.session_id)
        self.opened_event.set()
        return AnchorReady("ready", "campplus.onnx", "hash", None)

    async def async_analyze(self, session_id, start_offset, end_offset, pcm):
        self.calls.append((session_id, start_offset, end_offset))
        self.analysis_started.set()
        if self.release_analysis is not None:
            await self.release_analysis.wait()
        decision = self.decisions.popleft() if self.decisions else GuardDecision.TARGET
        if isinstance(decision, BaseException):
            raise decision
        return SpeakerAnalysis(
            decision=decision,
            start_offset=start_offset,
            end_offset=end_offset,
            score=0.8 if decision is GuardDecision.TARGET else 0.1,
        )

    async def async_close(self) -> None:
        self.closed = True


class _Factory:
    def __init__(self, decision_sets) -> None:
        self._decision_sets = deque(decision_sets)
        self.clients: list[_FakeClient] = []

    def __call__(self, _host: str, _port: int) -> _FakeClient:
        decisions = self._decision_sets.popleft() if self._decision_sets else ()
        client = _FakeClient(decisions)
        self.clients.append(client)
        return client


async def _spin_until(predicate, *, turns: int = 50) -> None:
    for _ in range(turns):
        if predicate():
            return
        await asyncio.sleep(0)
    assert predicate()


async def _feed(
    runtime: TargetSpeakerGuardRuntime,
    session_id: str,
    frames: int,
    *,
    first_frame: int = 0,
) -> None:
    for index in range(first_frame, first_frame + frames):
        runtime.on_pcm(session_id, index * 640, b"\x01\x00" * 320)
        await asyncio.sleep(0)


def _runtime(
    factory: _Factory, *, ended=None, no_target=None, events=None, **kwargs
) -> TargetSpeakerGuardRuntime:
    return TargetSpeakerGuardRuntime(
        object(),
        "entry",
        service_resolver=lambda *_: ("127.0.0.1", 10400),
        client_factory=factory,
        on_target_ended=ended,
        on_no_target=no_target,
        on_guard_event=events,
        **kwargs,
    )


async def test_first_turn_opens_anchor_and_emits_one_target_end_semantic_callback() -> (
    None
):
    factory = _Factory(
        [
            [
                GuardDecision.TARGET,
                GuardDecision.TARGET,
                GuardDecision.NON_TARGET,
                GuardDecision.NON_TARGET,
                GuardDecision.NON_TARGET,
            ]
        ]
    )
    ended: list[tuple[str, int]] = []
    runtime = _runtime(
        factory, ended=lambda session_id, offset: ended.append((session_id, offset))
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        assert runtime.current_state is GuardState.WAIT_ANCHOR

        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)

        await _feed(runtime, FIRST, 100)
        await _spin_until(lambda: bool(ended))

        assert runtime.current_state is GuardState.TARGET_ENDED
        assert ended == [(FIRST, 48_000)]
    finally:
        await runtime.async_close()


async def test_reference_failure_late_anchor_and_backend_error_are_fail_open() -> None:
    factory = _Factory([])

    runtime = _runtime(factory)
    runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
    runtime.on_reference(WakeReferenceFailure(FIRST, "corrupt reference"))
    assert runtime.current_state is GuardState.FALLBACK
    runtime.on_reference(_reference(FIRST))
    await asyncio.sleep(0)
    assert factory.clients == []
    await runtime.async_close()

    runtime = _runtime(factory)
    runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
    await _feed(runtime, FIRST, 51)
    assert runtime.current_state is GuardState.FALLBACK
    runtime.on_reference(_reference(FIRST))
    await asyncio.sleep(0)
    assert factory.clients == []
    await runtime.async_close()

    factory = _Factory([[RuntimeError("boom")]])
    runtime = _runtime(factory)
    runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
    runtime.on_reference(_reference(FIRST))
    await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
    await _feed(runtime, FIRST, 50)
    await _spin_until(lambda: runtime.current_state is GuardState.FALLBACK)
    await runtime.async_close()


async def test_persistent_uncertain_falls_back_without_target_end() -> None:
    factory = _Factory([[GuardDecision.UNCERTAIN] * 5])
    ended: list[tuple[str, int]] = []
    events: list[tuple[str, str, dict[str, object]]] = []
    runtime = _runtime(
        factory,
        ended=lambda *args: ended.append(args),
        events=lambda session_id, event, payload: events.append(
            (session_id, event, payload)
        ),
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _feed(runtime, FIRST, 100)
        await _spin_until(lambda: runtime.current_state is GuardState.FALLBACK)
        analyses = [payload for _, event, payload in events if event == "analysis"]
        assert len(analyses) == len(factory.clients[0].calls)
        assert all(payload["decision"] == "uncertain" for payload in analyses)
        assert ended == []
    finally:
        await runtime.async_close()


async def test_followup_reuses_anchor_but_resets_session_hysteresis() -> None:
    factory = _Factory([[GuardDecision.TARGET] * 4])
    runtime = _runtime(factory)
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _feed(runtime, FIRST, 63)
        await _spin_until(lambda: runtime.current_state is GuardState.TARGET_ACTIVE)

        # Device EOF remains authoritative and fail-opens only this MIC session.
        runtime.on_activity(FIRST, "speech_end")
        assert runtime.current_state is GuardState.FALLBACK

        runtime.on_session_end(FIRST, "followup")
        runtime.on_local_start(FOLLOWUP, parent_session_id=FIRST, is_followup=True)

        assert len(factory.clients) == 1
        assert runtime.current_state is GuardState.WAIT_TARGET

        await _feed(runtime, FOLLOWUP, 50)
        await _spin_until(lambda: len(factory.clients[0].calls) >= 3)
        assert runtime.current_state is GuardState.WAIT_TARGET

        await _feed(runtime, FOLLOWUP, 13, first_frame=50)
        await _spin_until(lambda: runtime.current_state is GuardState.TARGET_ACTIVE)
        assert len(factory.clients) == 1
    finally:
        await runtime.async_close()


async def test_new_wake_supersedes_old_anchor_and_old_result_reference_are_stale() -> (
    None
):
    factory = _Factory(
        [[GuardDecision.TARGET], [GuardDecision.TARGET, GuardDecision.TARGET]]
    )
    runtime = _runtime(factory)
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        factory.clients[0].release_analysis = asyncio.Event()
        await _feed(runtime, FIRST, 50)
        await asyncio.wait_for(factory.clients[0].analysis_started.wait(), 1)

        runtime.on_session_end(FIRST, "superseded")
        runtime.on_local_start(SECOND_WAKE, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.sleep(0)
        assert len(factory.clients) == 1

        runtime.on_reference(_reference(SECOND_WAKE))
        await _spin_until(lambda: len(factory.clients) == 2)
        await asyncio.wait_for(factory.clients[1].opened_event.wait(), 1)
        await _spin_until(lambda: factory.clients[0].closed)

        factory.clients[0].release_analysis.set()
        await asyncio.sleep(0)
        assert runtime.current_state is GuardState.WAIT_TARGET

        await _feed(runtime, SECOND_WAKE, 63)
        await _spin_until(lambda: runtime.current_state is GuardState.TARGET_ACTIVE)
    finally:
        await runtime.async_close()


async def test_supersede_cancels_inflight_target_end_callback() -> None:
    factory = _Factory(
        [
            [
                GuardDecision.TARGET,
                GuardDecision.TARGET,
                GuardDecision.NON_TARGET,
                GuardDecision.NON_TARGET,
                GuardDecision.NON_TARGET,
            ]
        ]
    )
    started = asyncio.Event()
    cancelled = asyncio.Event()
    completed: list[str] = []

    async def ended(session_id: str, _requested_end: int) -> None:
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
        completed.append(session_id)

    runtime = _runtime(factory, ended=ended)
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _feed(runtime, FIRST, 100)
        await asyncio.wait_for(started.wait(), 1)

        runtime.on_session_end(FIRST, "superseded")
        runtime.on_local_start(SECOND_WAKE, parent_session_id=None, is_followup=False)
        await asyncio.wait_for(cancelled.wait(), 1)

        assert completed == []
        assert runtime.current_state is GuardState.WAIT_ANCHOR
    finally:
        await runtime.async_close()


@pytest.mark.parametrize(
    "reason", ["conversation_complete", "disconnected", "ha_unload", "command_timeout"]
)
async def test_terminal_cleanup_closes_anchor_and_late_callbacks_cannot_reanimate_session(
    reason: str,
) -> None:
    factory = _Factory([[GuardDecision.TARGET, GuardDecision.TARGET]])
    ended: list[tuple[str, int]] = []
    runtime = _runtime(factory, ended=lambda *args: ended.append(args))
    runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
    runtime.on_reference(_reference(FIRST))
    await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
    await _feed(runtime, FIRST, 50)

    runtime.on_session_end(FIRST, reason)
    await _spin_until(lambda: factory.clients[0].closed)

    assert runtime.current_state is None
    runtime.on_reference(_reference(FIRST))
    runtime.on_pcm(FIRST, 32_000, b"\x01\x00" * 320)
    await asyncio.sleep(0)
    assert len(factory.clients) == 1
    assert ended == []
    await runtime.async_close()


async def test_guard_events_include_bounded_analysis_telemetry() -> None:
    factory = _Factory([[GuardDecision.TARGET]])
    events: list[tuple[str, str, dict[str, object]]] = []
    runtime = _runtime(
        factory,
        events=lambda session_id, event, payload: events.append(
            (session_id, event, payload)
        ),
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _feed(runtime, FIRST, 50)
        await _spin_until(lambda: any(event == "analysis" for _, event, _ in events))

        analysis = next(payload for _, event, payload in events if event == "analysis")
        assert analysis["decision"] == "target"
        assert analysis["score"] == 0.8
        assert isinstance(analysis["inference_ms"], int)
        assert analysis["inference_ms"] >= 0
        assert analysis["conversation_generation"] == 1
        assert analysis["session_generation"] >= 1
        assert "pcm" not in analysis
        assert "embedding" not in analysis
    finally:
        await runtime.async_close()


async def test_guard_events_cover_anchor_failure_replacement_and_destroy() -> None:
    factory = _Factory([[]])
    events: list[tuple[str, str, dict[str, object]]] = []
    runtime = _runtime(
        factory,
        events=lambda session_id, event, payload: events.append(
            (session_id, event, payload)
        ),
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(WakeReferenceFailure(FIRST, "bad_reference"))

        runtime.on_local_start(SECOND_WAKE, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(SECOND_WAKE))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)
        runtime.on_session_end(SECOND_WAKE, "conversation_complete")

        failed = next(
            payload for _, event, payload in events if event == "anchor_failed"
        )
        replaced = next(
            payload for _, event, payload in events if event == "anchor_replaced"
        )
        ready = next(payload for _, event, payload in events if event == "anchor_ready")
        destroyed = next(
            payload for _, event, payload in events if event == "anchor_destroyed"
        )

        assert failed["anchor_session_id"] == FIRST
        assert failed["conversation_generation"] == 1
        assert failed["reason"] == "reference_failure:bad_reference"
        assert replaced["previous_anchor_session_id"] == FIRST
        assert replaced["previous_generation"] == 1
        assert replaced["anchor_session_id"] == SECOND_WAKE
        assert replaced["conversation_generation"] == 2
        assert ready["anchor_session_id"] == SECOND_WAKE
        assert ready["conversation_generation"] == 2
        assert destroyed["anchor_session_id"] == SECOND_WAKE
        assert destroyed["conversation_generation"] == 2
        assert destroyed["reason"] == "conversation_complete"
    finally:
        await runtime.async_close()


async def test_no_target_deadline_cancels_only_sustained_confident_non_target() -> None:
    factory = _Factory([[GuardDecision.NON_TARGET] * 8])
    cancelled: list[str] = []
    events: list[tuple[str, str, dict[str, object]]] = []
    runtime = _runtime(
        factory,
        no_target=cancelled.append,
        events=lambda session_id, event, payload: events.append(
            (session_id, event, payload)
        ),
        no_target_enabled=True,
        no_target_first_ms=40,
        no_target_followup_ms=60,
        no_target_min_evidence_ms=2_000,
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)
        runtime.on_gate(FIRST)
        await _feed(runtime, FIRST, 125)
        await _spin_until(lambda: len(factory.clients[0].calls) >= 5)
        await asyncio.sleep(0.06)

        assert cancelled == [FIRST]
        assert runtime.current_state is GuardState.NO_TARGET
        no_target_event = next(
            payload for _, event, payload in events if event == "no_target"
        )
        assert no_target_event["evidence_ms"] >= 2_000
        assert no_target_event["deadline_ms"] == 40
    finally:
        await runtime.async_close()


@pytest.mark.parametrize(
    "breaker",
    [GuardDecision.TARGET, GuardDecision.UNCERTAIN, GuardDecision.INSUFFICIENT_SPEECH],
)
async def test_no_target_is_permanently_disqualified_by_any_ambiguous_or_target_evidence(
    breaker: GuardDecision,
) -> None:
    factory = _Factory(
        [[GuardDecision.NON_TARGET, breaker, *([GuardDecision.NON_TARGET] * 12)]]
    )
    cancelled: list[str] = []
    runtime = _runtime(
        factory,
        no_target=cancelled.append,
        no_target_enabled=True,
        no_target_first_ms=40,
        no_target_followup_ms=60,
        no_target_min_evidence_ms=1_000,
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)
        runtime.on_gate(FIRST)
        await _feed(runtime, FIRST, 150)
        await _spin_until(lambda: len(factory.clients[0].calls) >= 4)
        await asyncio.sleep(0.06)

        assert cancelled == []
        assert runtime.current_state is not GuardState.NO_TARGET
    finally:
        await runtime.async_close()


async def test_no_target_deadline_without_fresh_minimum_evidence_fails_open() -> None:
    factory = _Factory([[GuardDecision.NON_TARGET]])
    cancelled: list[str] = []
    runtime = _runtime(
        factory,
        no_target=cancelled.append,
        no_target_enabled=True,
        no_target_first_ms=30,
        no_target_followup_ms=50,
        no_target_min_evidence_ms=2_000,
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)
        runtime.on_gate(FIRST)
        await _feed(runtime, FIRST, 50)
        await asyncio.sleep(0.05)
        assert cancelled == []
        assert runtime.current_state is GuardState.WAIT_TARGET
    finally:
        await runtime.async_close()


async def test_no_target_timer_is_session_fenced_and_followup_uses_own_budget() -> None:
    factory = _Factory([[GuardDecision.NON_TARGET] * 20])
    cancelled: list[str] = []
    events: list[tuple[str, str, dict[str, object]]] = []
    runtime = _runtime(
        factory,
        no_target=cancelled.append,
        events=lambda session_id, event, payload: events.append(
            (session_id, event, payload)
        ),
        no_target_enabled=True,
        no_target_first_ms=30,
        no_target_followup_ms=70,
        no_target_min_evidence_ms=1_000,
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)
        runtime.on_gate(FIRST)
        await _feed(runtime, FIRST, 50)
        runtime.on_session_end(FIRST, "followup")
        runtime.on_local_start(FOLLOWUP, parent_session_id=FIRST, is_followup=True)
        runtime.on_gate(FOLLOWUP)
        await _feed(runtime, FOLLOWUP, 75)
        await asyncio.sleep(0.045)
        assert cancelled == []
        armed = [
            payload for sid, event, payload in events
            if sid == FOLLOWUP and event == "no_target_armed"
        ]
        assert armed[-1]["deadline_ms"] == 70
        await asyncio.sleep(0.05)
        assert cancelled == [FOLLOWUP]
    finally:
        await runtime.async_close()

async def test_no_target_callback_can_end_its_own_session_without_self_cancellation() -> None:
    factory = _Factory([[GuardDecision.NON_TARGET] * 8])
    completed: list[str] = []
    runtime: TargetSpeakerGuardRuntime

    async def cancel(session_id: str) -> None:
        runtime.on_session_end(session_id, "no_target_speaker")
        await asyncio.sleep(0)
        completed.append(session_id)

    runtime = _runtime(
        factory,
        no_target=cancel,
        no_target_enabled=True,
        no_target_first_ms=30,
        no_target_followup_ms=50,
        no_target_min_evidence_ms=1_000,
    )
    try:
        runtime.on_local_start(FIRST, parent_session_id=None, is_followup=False)
        runtime.on_reference(_reference(FIRST))
        await asyncio.wait_for(factory.clients[0].opened_event.wait(), 1)
        await _spin_until(lambda: runtime.current_state is GuardState.WAIT_TARGET)
        runtime.on_gate(FIRST)
        await _feed(runtime, FIRST, 75)
        await asyncio.sleep(0.06)

        assert completed == [FIRST]
        assert runtime.current_state is None
    finally:
        await runtime.async_close()
