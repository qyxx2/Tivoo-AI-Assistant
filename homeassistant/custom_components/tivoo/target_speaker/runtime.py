"""Conversation-scoped runtime for the Wake-Anchored Target Activity Guard."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from ..local_pipeline import resolve_tivoo_device_stt_service
from .backend import AnchorReady, TargetActivityClient
from .models import (
    GuardDecision,
    GuardState,
    GuardTransition,
    SpeakerAnalysis,
    TargetSpeakerStateConfig,
)
from .reference import WakeReference, WakeReferenceFailure
from .state import TargetSpeakerStateMachine
from .window import (
    DEFAULT_FRESHNESS_MS,
    DEFAULT_STEP_MS,
    DEFAULT_WINDOW_MS,
    BoundedWindowScheduler,
)

_BYTES_PER_SECOND = 16_000 * 2
_DEFAULT_TARGET_CONFIRMATIONS = 2
_DEFAULT_END_CONFIRMATIONS = 3
_DEFAULT_TARGET_END_GRACE_MS = 500
_DEFAULT_TAIL_MS = 250
_DEFAULT_PERSISTENT_UNCERTAIN_MS = 2_000
# Calibrated from the 2026-11-29 human/TV corpus.  The deadline leaves the
# entire legal S3 speech-start budget, two 1 s / 250 ms-step identity windows,
# and one scheduler freshness budget before no-target can cancel a turn.
_DEFAULT_NO_TARGET_FIRST_MS = 4_750
_DEFAULT_NO_TARGET_FOLLOWUP_MS = 5_750
_DEFAULT_NO_TARGET_MIN_EVIDENCE_MS = 2_000

TargetEndedCallback = Callable[
    [str, int], bool | None | Awaitable[bool | None]
]
NoTargetCallback = Callable[[str], bool | None | Awaitable[bool | None]]
GuardEventCallback = Callable[[str, str, dict[str, object]], None | Awaitable[None]]
ServiceResolver = Callable[[Any, str], tuple[str, int]]
ClientFactory = Callable[[str, int], TargetActivityClient]


class TargetSpeakerGuardRuntime:
    """Own one ephemeral WakeAnchor and one fresh state machine per MIC session."""

    def __init__(
        self,
        hass: Any,
        entry_id: str,
        *,
        service_resolver: ServiceResolver = resolve_tivoo_device_stt_service,
        client_factory: ClientFactory = TargetActivityClient,
        on_target_ended: TargetEndedCallback | None = None,
        on_no_target: NoTargetCallback | None = None,
        on_guard_event: GuardEventCallback | None = None,
        target_confirmations: int = _DEFAULT_TARGET_CONFIRMATIONS,
        end_confirmations: int = _DEFAULT_END_CONFIRMATIONS,
        target_end_grace_ms: int = _DEFAULT_TARGET_END_GRACE_MS,
        tail_ms: int = _DEFAULT_TAIL_MS,
        persistent_uncertain_ms: int = _DEFAULT_PERSISTENT_UNCERTAIN_MS,
        no_target_enabled: bool = False,
        no_target_first_ms: int = _DEFAULT_NO_TARGET_FIRST_MS,
        no_target_followup_ms: int = _DEFAULT_NO_TARGET_FOLLOWUP_MS,
        no_target_min_evidence_ms: int = _DEFAULT_NO_TARGET_MIN_EVIDENCE_MS,
        window_ms: int = DEFAULT_WINDOW_MS,
        step_ms: int = DEFAULT_STEP_MS,
        freshness_ms: int = DEFAULT_FRESHNESS_MS,
    ) -> None:
        for name, value in (
            ("target_confirmations", target_confirmations),
            ("end_confirmations", end_confirmations),
            ("target_end_grace_ms", target_end_grace_ms),
            ("tail_ms", tail_ms),
            ("persistent_uncertain_ms", persistent_uncertain_ms),
            ("no_target_first_ms", no_target_first_ms),
            ("no_target_followup_ms", no_target_followup_ms),
            ("no_target_min_evidence_ms", no_target_min_evidence_ms),
            ("window_ms", window_ms),
            ("step_ms", step_ms),
            ("freshness_ms", freshness_ms),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")

        if type(no_target_enabled) is not bool:
            raise ValueError("no_target_enabled must be a boolean")

        self._hass = hass
        self._entry_id = entry_id
        self._service_resolver = service_resolver
        self._client_factory = client_factory
        self._on_target_ended = on_target_ended
        self._on_no_target = on_no_target
        self._on_guard_event = on_guard_event

        self._state_config = TargetSpeakerStateConfig(
            target_confirmations=target_confirmations,
            end_confirmations=end_confirmations,
            target_end_grace_bytes=self._ms_to_bytes(target_end_grace_ms),
        )
        self._tail_bytes = self._ms_to_bytes(tail_ms)
        self._persistent_uncertain_bytes = self._ms_to_bytes(persistent_uncertain_ms)
        self._no_target_enabled = no_target_enabled
        self._no_target_first_ms = no_target_first_ms
        self._no_target_followup_ms = no_target_followup_ms
        self._no_target_min_evidence_bytes = self._ms_to_bytes(
            no_target_min_evidence_ms
        )
        self._window_ms = window_ms
        self._window_bytes = self._ms_to_bytes(window_ms)
        self._step_ms = step_ms
        self._freshness_ms = freshness_ms
        self._freshness_bytes = self._ms_to_bytes(freshness_ms)

        self._anchor_session_id: str | None = None
        self._anchor_ready = False
        self._anchor_failed = False
        self._client: TargetActivityClient | None = None
        self._anchor_task: asyncio.Task[None] | None = None
        self._conversation_generation = 0

        self._session_id: str | None = None
        self._session_generation = 0
        self._handoff_parent_session_id: str | None = None
        self._machine: TargetSpeakerStateMachine | None = None
        self._scheduler: BoundedWindowScheduler | None = None
        self._pre_anchor = bytearray()
        self._pre_anchor_start: int | None = None
        self._pre_anchor_end: int | None = None
        self._uncertain_start_offset: int | None = None
        self._target_end_dispatched = False
        self._session_is_followup = False
        self._latest_pcm_end_offset: int | None = None
        self._no_target_eligible = False
        self._no_target_evidence_start: int | None = None
        self._no_target_evidence_end: int | None = None
        self._no_target_timer: asyncio.TimerHandle | None = None
        self._no_target_dispatched = False

        self._tasks: set[asyncio.Task[Any]] = set()
        self._callback_tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    @staticmethod
    def _ms_to_bytes(milliseconds: int) -> int:
        value = _BYTES_PER_SECOND * milliseconds
        if value % 1000:
            raise ValueError("Guard timing must align to S16LE byte offsets")
        return value // 1000

    @property
    def current_state(self) -> GuardState | None:
        """Return the current MIC-session Guard state, if any."""

        return self._machine.state if self._machine is not None else None

    @property
    def anchor_session_id(self) -> str | None:
        """Return the wake session that owns the current ephemeral anchor."""

        return self._anchor_session_id

    def set_target_ended_callback(self, callback: TargetEndedCallback | None) -> None:
        """Bind the future endpoint owner without transferring ingress ownership."""

        self._on_target_ended = callback

    def set_no_target_callback(self, callback: NoTargetCallback | None) -> None:
        """Bind the optional B13 no-target owner."""

        self._on_no_target = callback

    def set_guard_event_callback(self, callback: GuardEventCallback | None) -> None:
        """Bind the observation-only Guard event consumer."""

        self._on_guard_event = callback

    def on_local_start(
        self,
        session_id: str,
        *,
        parent_session_id: str | None,
        is_followup: bool,
    ) -> None:
        """Start a new Guard session from a validated local MIC session."""

        if self._closed:
            return
        self._retire_current_session()

        if is_followup:
            self._start_followup(session_id, parent_session_id)
            return

        previous_anchor_session_id = self._anchor_session_id
        previous_generation = self._conversation_generation
        self._destroy_anchor()
        self._conversation_generation += 1
        self._anchor_session_id = session_id
        self._anchor_failed = False
        self._handoff_parent_session_id = None
        self._start_session(session_id, anchor_ready=False, is_followup=False)
        if previous_anchor_session_id is not None:
            self._emit(
                session_id,
                "anchor_replaced",
                {
                    "previous_anchor_session_id": previous_anchor_session_id,
                    "previous_generation": previous_generation,
                },
            )
        self._emit(session_id, "wait_anchor", {"anchor_session_id": session_id})

    def _start_followup(self, session_id: str, parent_session_id: str | None) -> None:
        valid_parent = (
            parent_session_id is not None
            and parent_session_id == self._handoff_parent_session_id
        )
        self._handoff_parent_session_id = None
        anchor_ready = (
            valid_parent
            and self._anchor_ready
            and not self._anchor_failed
            and self._client is not None
        )
        self._start_session(
            session_id, anchor_ready=anchor_ready, is_followup=True
        )
        if not anchor_ready:
            self._fallback("followup_anchor_unavailable")
            return
        self._install_scheduler()
        self._emit(
            session_id,
            "followup_anchor_reused",
            {
                "anchor_session_id": self._anchor_session_id or "",
                "parent_session_id": parent_session_id or "",
            },
        )

    def _start_session(
        self, session_id: str, *, anchor_ready: bool, is_followup: bool
    ) -> None:
        self._session_generation += 1
        self._session_id = session_id
        self._machine = TargetSpeakerStateMachine(self._state_config)
        self._machine.begin_session(anchor_ready=anchor_ready)
        self._pre_anchor.clear()
        self._pre_anchor_start = None
        self._pre_anchor_end = None
        self._uncertain_start_offset = None
        self._target_end_dispatched = False
        self._session_is_followup = is_followup
        self._latest_pcm_end_offset = None
        self._no_target_eligible = self._no_target_enabled
        self._no_target_evidence_start = None
        self._no_target_evidence_end = None
        self._no_target_dispatched = False
        self._cancel_no_target_timer()

    def on_reference(self, reference: WakeReference | WakeReferenceFailure) -> None:
        """Accept only the current wake generation's bounded reference."""

        if self._closed or self._anchor_session_id is None:
            return
        reference_session_id = reference.session_id
        if (
            reference_session_id is not None
            and reference_session_id != self._anchor_session_id
        ):
            return
        if self._anchor_failed or self._anchor_ready or self._anchor_task is not None:
            return

        if isinstance(reference, WakeReferenceFailure):
            self._anchor_failed = True
            reason = f"reference_failure:{reference.reason}"
            self._emit(self._session_id, "anchor_failed", {"reason": reason})
            self._fallback(reason)
            return

        if reference.session_id != self._anchor_session_id:
            return

        try:
            host, port = self._service_resolver(self._hass, self._entry_id)
            client = self._client_factory(host, port)
        except Exception as err:  # noqa: BLE001 - Guard is fail-open
            self._anchor_failed = True
            reason = f"anchor_setup_error:{type(err).__name__}"
            self._emit(self._session_id, "anchor_failed", {"reason": reason})
            self._fallback(reason)
            return

        self._client = client
        generation = self._conversation_generation
        task = self._spawn(
            self._open_anchor(generation, reference, client),
            "Tivoo target speaker anchor setup",
        )
        self._anchor_task = task

    async def _open_anchor(
        self,
        generation: int,
        reference: WakeReference,
        client: TargetActivityClient,
    ) -> None:
        try:
            ready: AnchorReady = await client.async_open(reference)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - backend is optional
            if self._anchor_is_current(generation, reference.session_id, client):
                self._anchor_failed = True
                reason = f"anchor_open_error:{type(err).__name__}"
                self._emit(self._session_id, "anchor_failed", {"reason": reason})
                self._fallback(reason)
                self._client = None
            await self._close_client(client)
            return
        finally:
            if self._anchor_task is asyncio.current_task():
                self._anchor_task = None

        if not self._anchor_is_current(generation, reference.session_id, client):
            await self._close_client(client)
            return
        if ready.status != "ready":
            self._anchor_failed = True
            reason = f"anchor_degraded:{ready.reason or 'degraded'}"
            self._emit(self._session_id, "anchor_failed", {"reason": reason})
            self._fallback(reason)
            self._client = None
            await self._close_client(client)
            return

        self._anchor_ready = True
        machine = self._machine
        if machine is not None and machine.state is GuardState.WAIT_ANCHOR:
            machine.anchor_ready()
            self._install_scheduler()
            self._replay_pre_anchor()
            self._emit(
                self._session_id,
                "anchor_ready",
                {
                    "anchor_session_id": reference.session_id,
                    "model_id": ready.model_id or "",
                    "model_hash": ready.model_hash or "",
                },
            )

    def _anchor_is_current(
        self,
        generation: int,
        anchor_session_id: str,
        client: TargetActivityClient,
    ) -> bool:
        return (
            not self._closed
            and generation == self._conversation_generation
            and anchor_session_id == self._anchor_session_id
            and client is self._client
            and not self._anchor_failed
        )

    def on_gate(self, session_id: str) -> None:
        """Observe COMMAND_GATE and arm the independent no-target deadline."""

        if session_id != self._session_id or self._machine is None:
            return
        self._emit(session_id, "command_gate", {})
        self._arm_no_target_deadline(session_id)

    def on_activity(self, session_id: str, state: str) -> None:
        """Observe device VAD while keeping it independent from target identity."""

        if session_id != self._session_id or self._machine is None:
            return
        if state == "speech_start":
            self._emit(session_id, "speech_start", {})
            return
        if state != "speech_end":
            return

        self._emit(session_id, "device_speech_end", {})
        if self._machine.state not in (GuardState.TARGET_ENDED, GuardState.FALLBACK):
            self._fallback("device_endpoint")

    def on_pcm(self, session_id: str, start_offset: int, pcm: bytes) -> None:
        """Observe accepted ingress PCM without ever becoming its consumer."""

        if (
            self._closed
            or session_id != self._session_id
            or self._machine is None
            or self._machine.state
            in (GuardState.FALLBACK, GuardState.TARGET_ENDED, GuardState.NO_TARGET)
        ):
            return

        if (
            type(start_offset) is int
            and isinstance(pcm, bytes)
            and start_offset >= 0
            and not start_offset % 2
            and pcm
            and not len(pcm) % 2
        ):
            self._latest_pcm_end_offset = start_offset + len(pcm)

        scheduler = self._scheduler
        if scheduler is not None:
            scheduler.on_pcm(session_id, start_offset, pcm)
            return

        if self._machine.state is not GuardState.WAIT_ANCHOR:
            self._fallback("scheduler_unavailable")
            return

        try:
            self._buffer_pre_anchor(start_offset, pcm)
        except Exception as err:  # noqa: BLE001 - observer must never break ingress
            self._fallback(f"pre_anchor_error:{type(err).__name__}")

    def _buffer_pre_anchor(self, start_offset: int, pcm: bytes) -> None:
        if (
            type(start_offset) is not int
            or start_offset < 0
            or start_offset % 2
            or not isinstance(pcm, bytes)
            or not pcm
            or len(pcm) % 2
        ):
            raise ValueError("invalid pre-anchor PCM")

        if self._pre_anchor_start is None:
            self._pre_anchor_start = start_offset
            self._pre_anchor_end = start_offset
        if start_offset != self._pre_anchor_end:
            raise ValueError("pre-anchor PCM is discontinuous")

        self._pre_anchor.extend(pcm)
        self._pre_anchor_end = start_offset + len(pcm)
        if len(self._pre_anchor) > self._window_bytes:
            self._pre_anchor.clear()
            self._pre_anchor_start = None
            self._pre_anchor_end = None
            self._anchor_failed = True
            self._fallback("anchor_late")
            return

    def _install_scheduler(self) -> None:
        if (
            self._scheduler is not None
            or self._client is None
            or self._session_id is None
            or self._machine is None
            or self._machine.state
            in (GuardState.FALLBACK, GuardState.TARGET_ENDED, GuardState.NO_TARGET)
        ):
            return

        session_id = self._session_id
        conversation_generation = self._conversation_generation
        session_generation = self._session_generation

        def on_analysis(callback_session_id: str, analysis: SpeakerAnalysis) -> None:
            if not self._session_is_current(
                callback_session_id, conversation_generation, session_generation
            ):
                return
            self._accept_analysis(callback_session_id, analysis)

        def on_degraded(callback_session_id: str, reason: str) -> None:
            if not self._session_is_current(
                callback_session_id, conversation_generation, session_generation
            ):
                return
            self._fallback(f"scheduler:{reason}")

        self._scheduler = BoundedWindowScheduler(
            self._client,
            on_analysis=on_analysis,
            on_degraded=on_degraded,
            window_ms=self._window_ms,
            step_ms=self._step_ms,
            freshness_ms=self._freshness_ms,
        )
        if session_id != self._session_id:
            self._retire_scheduler()

    def _replay_pre_anchor(self) -> None:
        scheduler = self._scheduler
        session_id = self._session_id
        if scheduler is None or session_id is None or not self._pre_anchor:
            self._pre_anchor.clear()
            self._pre_anchor_start = None
            self._pre_anchor_end = None
            return

        start = self._pre_anchor_start
        pcm = bytes(self._pre_anchor)
        self._pre_anchor.clear()
        self._pre_anchor_start = None
        self._pre_anchor_end = None
        if start is not None:
            scheduler.on_pcm(session_id, start, pcm)

    def _accept_analysis(self, session_id: str, analysis: SpeakerAnalysis) -> None:
        machine = self._machine
        if machine is None or session_id != self._session_id:
            return
        if machine.state in (
            GuardState.FALLBACK,
            GuardState.TARGET_ENDED,
            GuardState.NO_TARGET,
        ):
            return

        if (
            self._no_target_eligible
            and analysis.decision is not GuardDecision.NON_TARGET
        ):
            self._disqualify_no_target(analysis.decision.value)

        if analysis.decision is GuardDecision.UNCERTAIN:
            if self._uncertain_start_offset is None:
                self._uncertain_start_offset = analysis.start_offset
            elif (
                analysis.end_offset - self._uncertain_start_offset
                >= self._persistent_uncertain_bytes
            ):
                self._emit(
                    session_id,
                    "analysis",
                    {
                        "decision": analysis.decision.value,
                        "score": analysis.score,
                        "inference_ms": analysis.inference_ms,
                        "start_offset": analysis.start_offset,
                        "end_offset": analysis.end_offset,
                    },
                )
                self._fallback("persistent_uncertain")
                return
        else:
            self._uncertain_start_offset = None

        transition = machine.push(analysis)
        self._emit(
            session_id,
            "analysis",
            {
                "decision": analysis.decision.value,
                "score": analysis.score,
                "inference_ms": analysis.inference_ms,
                "start_offset": analysis.start_offset,
                "end_offset": analysis.end_offset,
            },
        )
        if transition is GuardTransition.FALLBACK:
            self._emit(session_id, "fallback", {"reason": analysis.reason or "state"})
            self._retire_scheduler()
            return

        if (
            analysis.decision is GuardDecision.NON_TARGET
            and self._no_target_eligible
            and machine.state is GuardState.WAIT_TARGET
        ):
            if self._no_target_evidence_start is None:
                self._no_target_evidence_start = analysis.start_offset
            self._no_target_evidence_end = analysis.end_offset

        if transition is GuardTransition.TARGET_CONFIRMED:
            self._emit(
                session_id,
                "target_active",
                {
                    "first_target_offset": machine.first_target_offset or 0,
                    "last_target_offset": machine.last_target_offset or 0,
                },
            )
            return
        if transition is not GuardTransition.TARGET_ENDED:
            return

        last_target = machine.last_target_offset
        if last_target is None or self._target_end_dispatched:
            return
        self._target_end_dispatched = True
        requested_end = last_target + self._tail_bytes
        self._emit(
            session_id,
            "target_ended",
            {
                "last_target_offset": last_target,
                "requested_end_offset": requested_end,
            },
        )
        self._retire_scheduler()
        self._dispatch_target_ended(session_id, requested_end)

    def _arm_no_target_deadline(self, session_id: str) -> None:
        if not self._no_target_enabled or not self._no_target_eligible:
            return
        self._cancel_no_target_timer()
        budget_ms = (
            self._no_target_followup_ms
            if self._session_is_followup
            else self._no_target_first_ms
        )
        conversation_generation = self._conversation_generation
        session_generation = self._session_generation

        def expired() -> None:
            self._no_target_timer = None
            if not self._session_is_current(
                session_id, conversation_generation, session_generation
            ):
                return
            self._evaluate_no_target_deadline(session_id, budget_ms)

        self._no_target_timer = asyncio.get_running_loop().call_later(
            budget_ms / 1000, expired
        )
        self._emit(session_id, "no_target_armed", {"deadline_ms": budget_ms})

    def _evaluate_no_target_deadline(
        self, session_id: str, budget_ms: int
    ) -> None:
        machine = self._machine
        if (
            machine is None
            or machine.state is not GuardState.WAIT_TARGET
            or not self._no_target_eligible
            or self._no_target_dispatched
            or not self._anchor_ready
            or self._on_no_target is None
        ):
            return

        start = self._no_target_evidence_start
        end = self._no_target_evidence_end
        latest = self._latest_pcm_end_offset
        if start is None or end is None or latest is None:
            return
        evidence_bytes = end - start
        if evidence_bytes < self._no_target_min_evidence_bytes:
            return
        if latest < end or latest - end > self._freshness_bytes:
            return

        if machine.no_target() is not GuardTransition.NO_TARGET:
            return
        self._no_target_dispatched = True
        self._retire_scheduler()
        self._emit(
            session_id,
            "no_target",
            {
                "deadline_ms": budget_ms,
                "evidence_ms": evidence_bytes * 1000 // _BYTES_PER_SECOND,
                "last_analysis_end_offset": end,
            },
        )
        self._dispatch_no_target(session_id)

    def _disqualify_no_target(self, reason: str) -> None:
        if not self._no_target_eligible:
            return
        self._no_target_eligible = False
        self._cancel_no_target_timer()
        self._emit(
            self._session_id,
            "no_target_disqualified",
            {"reason": reason},
        )

    def _cancel_no_target_timer(self) -> None:
        timer = self._no_target_timer
        self._no_target_timer = None
        if timer is not None:
            timer.cancel()

    def _dispatch_no_target(self, session_id: str) -> None:
        callback = self._on_no_target
        if callback is None:
            return
        conversation_generation = self._conversation_generation
        session_generation = self._session_generation

        async def invoke() -> None:
            await asyncio.sleep(0)
            if not self._session_is_current(
                session_id, conversation_generation, session_generation
            ):
                return
            try:
                result = callback(session_id)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - semantic consumer is isolated
                self._emit(session_id, "no_target_callback_error", {})

        task = asyncio.create_task(invoke(), name="Tivoo no target callback")
        self._callback_tasks.add(task)
        task.add_done_callback(self._callback_tasks.discard)

    def _dispatch_target_ended(self, session_id: str, requested_end: int) -> None:
        callback = self._on_target_ended
        if callback is None:
            return
        conversation_generation = self._conversation_generation
        session_generation = self._session_generation

        async def invoke() -> None:
            await asyncio.sleep(0)
            if not self._session_is_current(
                session_id, conversation_generation, session_generation
            ):
                return
            try:
                result = callback(session_id, requested_end)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - semantic consumer is isolated
                self._emit(session_id, "target_ended_callback_error", {})

        task = asyncio.create_task(invoke(), name="Tivoo target ended callback")
        self._callback_tasks.add(task)
        task.add_done_callback(self._callback_tasks.discard)

    def _fallback(self, reason: str) -> None:
        machine = self._machine
        session_id = self._session_id
        if machine is None or session_id is None:
            return
        transition = machine.fallback(reason)
        if transition is not GuardTransition.FALLBACK:
            return
        self._pre_anchor.clear()
        self._pre_anchor_start = None
        self._pre_anchor_end = None
        self._uncertain_start_offset = None
        self._no_target_eligible = False
        self._cancel_no_target_timer()
        self._retire_scheduler()
        self._emit(session_id, "fallback", {"reason": reason})

    def on_session_end(self, session_id: str, reason: str) -> None:
        """Retire a MIC session; only a validated follow-up handoff keeps the anchor."""

        if session_id != self._session_id:
            return

        self._retire_current_session()
        if reason == "followup":
            self._handoff_parent_session_id = session_id
            self._emit(session_id, "followup_handoff", {})
            return

        self._handoff_parent_session_id = None
        if self._anchor_session_id is not None:
            self._emit(session_id, "anchor_destroyed", {"reason": reason})
        self._destroy_anchor()
        self._conversation_generation += 1

    def _retire_current_session(self) -> None:
        self._session_generation += 1
        self._cancel_callback_tasks()
        self._retire_scheduler()
        self._session_id = None
        self._machine = None
        self._pre_anchor.clear()
        self._pre_anchor_start = None
        self._pre_anchor_end = None
        self._uncertain_start_offset = None
        self._target_end_dispatched = False
        self._session_is_followup = False
        self._latest_pcm_end_offset = None
        self._no_target_eligible = False
        self._no_target_evidence_start = None
        self._no_target_evidence_end = None
        self._no_target_dispatched = False
        self._cancel_no_target_timer()

    def _retire_scheduler(self) -> None:
        scheduler = self._scheduler
        self._scheduler = None
        if scheduler is not None:
            self._spawn(
                scheduler.async_close(),
                "Tivoo target speaker scheduler cleanup",
            )

    def _destroy_anchor(self) -> None:
        task = self._anchor_task
        self._anchor_task = None
        if task is not None and not task.done():
            task.cancel()

        client = self._client
        self._client = None
        if client is not None:
            self._spawn(
                self._close_client(client),
                "Tivoo target speaker client cleanup",
            )

        self._anchor_session_id = None
        self._anchor_ready = False
        self._anchor_failed = False

    def _session_is_current(
        self,
        session_id: str,
        conversation_generation: int,
        session_generation: int,
    ) -> bool:
        return (
            not self._closed
            and session_id == self._session_id
            and conversation_generation == self._conversation_generation
            and session_generation == self._session_generation
            and self._machine is not None
        )

    def _emit(
        self,
        session_id: str | None,
        event: str,
        summary: dict[str, object],
    ) -> None:
        callback = self._on_guard_event
        if callback is None or session_id is None:
            return
        payload = dict(summary)
        payload.setdefault("conversation_generation", self._conversation_generation)
        payload.setdefault("session_generation", self._session_generation)
        if self._machine is not None and session_id == self._session_id:
            payload.setdefault("state", self._machine.state.value)
        if self._anchor_session_id is not None:
            payload.setdefault("anchor_session_id", self._anchor_session_id)
        try:
            result = callback(session_id, event, payload)
        except Exception:  # noqa: BLE001 - observation is best-effort
            return
        if inspect.isawaitable(result):
            self._spawn(
                self._consume_observer(result),
                "Tivoo target speaker observation",
            )

    @staticmethod
    async def _consume_observer(result: Awaitable[None]) -> None:
        try:
            await result
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - observation is best-effort
            return

    def _spawn(self, awaitable: Awaitable[Any], name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(awaitable, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _cancel_callback_tasks(self) -> None:
        current = asyncio.current_task()
        keep: set[asyncio.Task[Any]] = set()
        for task in tuple(self._callback_tasks):
            if task is current:
                keep.add(task)
            elif not task.done():
                task.cancel()
        self._callback_tasks = keep

    @staticmethod
    async def _close_client(client: TargetActivityClient) -> None:
        try:
            await client.async_close()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - cleanup is best-effort
            return

    async def async_close(self) -> None:
        """Release all Guard-owned tasks, buffers and the ephemeral anchor."""

        if self._closed:
            return
        self._closed = True
        self._conversation_generation += 1
        self._session_generation += 1
        self._cancel_callback_tasks()
        self._cancel_no_target_timer()

        scheduler = self._scheduler
        self._scheduler = None
        if scheduler is not None:
            await scheduler.async_close()

        anchor_task = self._anchor_task
        self._anchor_task = None
        if anchor_task is not None and not anchor_task.done():
            anchor_task.cancel()

        client = self._client
        self._client = None
        if client is not None:
            await self._close_client(client)

        self._session_id = None
        self._machine = None
        self._anchor_session_id = None
        self._anchor_ready = False
        self._anchor_failed = False
        self._handoff_parent_session_id = None
        self._pre_anchor.clear()
        self._pre_anchor_start = None
        self._pre_anchor_end = None
        self._uncertain_start_offset = None
        self._latest_pcm_end_offset = None
        self._no_target_eligible = False
        self._no_target_evidence_start = None
        self._no_target_evidence_end = None
        self._no_target_dispatched = False

        pending = tuple(task for task in self._tasks if not task.done())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
