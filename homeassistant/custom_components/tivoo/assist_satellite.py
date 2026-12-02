"""Assist Satellite backed by a persistent Tivoo microphone upload."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from homeassistant.components import conversation, wake_word
from homeassistant.components.assist_pipeline import async_get_pipeline
from homeassistant.components.assist_pipeline.error import SpeechToTextError
from homeassistant.components.assist_pipeline.models import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
from homeassistant.components.assist_pipeline.pipeline import PipelineInput, PipelineRun
from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import chat_session
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .audio_resource import PipelineTtsEvents
from .audio_session import AudioSessionManager
from .const import DOMAIN
from .control_center.observer import ControlCenterObserver
from .diagnostics import TYPE_FOLLOWUP_OPEN, TYPE_STT_READY
from .display_state import (
    FAILURE_DISPLAY_TTL_SECONDS,
    DisplayState,
    ExpressionCoordinator,
    build_expression_command,
)
from .local_music import async_handle_music_quick_command
from .local_pipeline import validate_tivoo_local_pipeline
from .local_volume import (
    ListeningVolumeFailure,
    async_handle_listening_volume_command,
)
from .prompt_audio import PromptSoundPlayer
from .target_speaker.runtime import TargetSpeakerGuardRuntime
from .transport import Esp32ConnectionAdapter
from .workflows.orchestrator import AuthoritativeSpeechFacts, WorkflowOrchestrator
from .workflows.router import ConversationRouter, RouteDecision

if TYPE_CHECKING:
    from .qwen_realtime import QwenRealtimeBridge, QwenResult, QwenTurnOwner
    from .receiver_duck import ReceiverVolumeDuck

_LOGGER = logging.getLogger(__name__)
_WAKE_WORD_ID = "tivoo-wake"
# P7A measured NAS RTF <= 0.099. The shared single worker can be
# decoding one legacy request (service cap 300 s) ahead of a 15 s
# command: ~31.2 s extrapolated, plus headroom for load and transport.
_LOCAL_STT_FINALIZE_SECONDS = 45
# Listen by event name without making Tivoo depend on the AstrBot installation.
_ASTRBOT_PHASE_EVENT = "astrbot_phase"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Register a satellite for the configured ESP32."""
    runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            TivooAssistSatellite(
                entry.entry_id,
                runtime["audio_session_manager"],
                runtime["connection_adapter"],
                runtime["display_coordinator"],
                qwen_bridge=runtime["qwen_bridge"],
                control_center=runtime.get("control_center"),
                target_speaker_guard=runtime.get("target_speaker_guard"),
                runtime=runtime,
                receiver_volume_duck=runtime.get("receiver_volume_duck"),
            )
        ]
    )


@dataclass(frozen=True, slots=True)
class LocalRouteResult:
    """Result of HA-only sentence/local-intent routing."""

    handled: bool
    speech: str
    continue_conversation: bool
    response_type: str | None = None


@dataclass(eq=False, slots=True)
class _Turn:
    """Identity and playback state for one Pipeline generation."""

    session_id: str
    context: Context
    tts: PipelineTtsEvents | QwenTurnOwner
    waiting_for_wake: bool
    task: asyncio.Task | None = None
    pipeline_id: str | None = None
    watcher: asyncio.Task | None = None
    watcher_consumer: object | None = None
    error: bool = False
    command_started: bool = False
    playback_completed: bool = False
    playback_completed_mono: float | None = None
    interrupted: bool = False
    confirmed: bool = False
    prompt_before_command: bool = False
    continue_conversation: bool = False
    local_phrase: str | None = None
    local_mode: bool = False
    valid_stt: bool = False
    intent_finished: bool = False
    run_end: bool = False
    run_returned: bool = False
    tts_attempted: bool = False
    response_finished: bool = False
    playback_terminal: bool = False
    stop_unconfirmed: bool = False
    local_pipeline_id: str | None = None
    stt_started: bool = False
    transcript: str | None = None
    local_ack_playback_id: str | None = None
    qwen_parent_session_id: str | None = None
    workflow_route: RouteDecision | None = None
    workflow_request: dict | None = None
    stt_final_mono: float | None = None
    receiver_duck_owned: bool = False


@dataclass(slots=True)
class _WorkflowNotice:
    draft_id: str
    request_id: str
    speech: str
    planner_ms: float | None


_QWEN_FAILURE_DISPLAY_TOOLS = frozenset(
    {
        "mpd_server__play_song",
        "mpd_server__play_collection",
        "mpd_server__random_library_play",
        "tivoo__AdjustListeningVolume",
        "tivoo__SetListeningVolume",
        "tivoo__StopListeningMusic",
    }
)


def _is_failure_display_tool(name: object) -> bool:
    if not isinstance(name, str):
        return False
    return any(
        name == expected or name.endswith(f"__{expected}")
        for expected in _QWEN_FAILURE_DISPLAY_TOOLS
    )



class AudioSessionCoordinator:
    """Own Pipeline turns and speech timers independently of network ingress."""

    def __init__(
        self,
        entity: TivooAssistSatellite,
        ingress: AudioSessionManager,
        display: ExpressionCoordinator,
        *,
        receiver_volume_duck: ReceiverVolumeDuck | None = None,
    ) -> None:
        self.entity = entity
        self.ingress = ingress
        self.display = display
        self.receiver_volume_duck = receiver_volume_duck
        self._session_id: str | None = None
        self._turn: _Turn | None = None
        self._timers: dict[str, Callable[[], None]] = {}
        self._followup = False
        self._qwen_followup_parent: str | None = None
        self._followup_parent_turn_id: str | None = None
        self._closing: asyncio.Future | None = None
        self._event_turn: _Turn | None = None
        self._prompt_generation: str | None = None
        self._prompt_tasks: set[asyncio.Task] = set()

    def _receiver_duck_begin(self, turn: _Turn) -> None:
        """Acquire or transfer Duck ownership without blocking the voice lifecycle."""
        duck = self.receiver_volume_duck
        if duck is None or turn.receiver_duck_owned:
            return
        turn.receiver_duck_owned = True

        async def begin() -> None:
            try:
                await duck.async_begin(turn.context.id)
            except Exception:
                _LOGGER.exception("Tivoo receiver Duck begin failed")

        self.entity.hass.async_create_task(begin(), "Tivoo receiver Duck begin")

    def _receiver_duck_finish(self, turn: _Turn) -> None:
        """Release only this turn's Duck owner without blocking final cleanup."""
        duck = self.receiver_volume_duck
        if duck is None or not turn.receiver_duck_owned:
            return
        turn.receiver_duck_owned = False

        async def finish() -> None:
            try:
                await duck.async_finish(turn.context.id)
            except Exception:
                _LOGGER.exception("Tivoo receiver Duck finish failed")

        self.entity.hass.async_create_task(finish(), "Tivoo receiver Duck finish")

    def _observe(self, method: str, turn: _Turn, *args, **kwargs) -> None:
        """Keep optional observation failures outside the voice lifecycle."""
        observer = self.entity.control_center
        if observer is None or not turn.local_mode:
            return
        try:
            if method == "speech_started":
                kwargs["started_at"] = dt_util.utcnow()
            if "mono" not in kwargs:
                kwargs["mono"] = self.entity.hass.loop.time()
            getattr(observer, method)(turn.context.id, *args, **kwargs)
        except Exception:
            _LOGGER.exception("Tivoo Control Center observation failed: %s", method)

    def _technical(self, source: str, level: str, message: str, turn: _Turn) -> None:
        """Record fixed lifecycle summaries without raw text, URLs or exceptions."""
        try:
            buffer = getattr(self.entity.control_center, "technical_log", None)
            if buffer is not None:
                buffer.append(source, level, message, turn_id=turn.context.id)
        except Exception:  # noqa: BLE001, S110 — observation must not affect speech
            pass

    def _guard(self, method: str, *args, **kwargs) -> None:
        """Keep optional Guard failures outside the established voice lifecycle."""
        guard = self.entity.target_speaker_guard
        if guard is None:
            return
        try:
            getattr(guard, method)(*args, **kwargs)
        except Exception:
            _LOGGER.exception("Tivoo target speaker Guard callback failed: %s", method)

    def on_guard_event(
        self, session_id: str, event: str, summary: dict[str, object]
    ) -> None:
        """Correlate Guard observation only to the currently owning local turn."""
        turn = self._turn
        if (
            turn is None
            or not turn.local_mode
            or self._session_id != session_id
            or turn.session_id != session_id
        ):
            return
        self._observe("guard_event", turn, event, summary)

    async def async_no_target(self, session_id: str) -> bool:
        """Cancel only a current local turn proven to contain no target command."""

        turn = self._turn
        if (
            turn is None
            or not turn.local_mode
            or turn.session_id != session_id
            or self._session_id != session_id
        ):
            return False
        await self.ingress.async_stop_session(session_id, "no_target_speaker")
        return True

    async def async_server_target_endpoint(
        self, session_id: str, requested_end_offset: int
    ) -> bool:
        """Seal only the Guard result that still belongs to the current local turn."""
        turn = self._turn
        if (
            turn is None
            or not turn.local_mode
            or turn.session_id != session_id
            or self._session_id != session_id
        ):
            return False
        return await self.ingress.async_server_target_endpoint(
            session_id, requested_end_offset
        )

    def _show(self, coroutine, name: str) -> None:
        self.entity.hass.async_create_task(coroutine, f"Tivoo display {name}")

    def _spawn_prompt(self, coroutine, name: str) -> asyncio.Task:
        task = self.entity.hass.async_create_task(coroutine, f"Tivoo prompt {name}")
        self._prompt_tasks.add(task)
        task.add_done_callback(self._prompt_tasks.discard)
        return task

    def _request_prompt(
        self, turn: _Turn, phase: str, *, wait: bool = False
    ) -> asyncio.Task | None:
        player = self.entity.prompt_player
        if player is None:
            return
        generation = f"{turn.context.id}:{phase}"
        if generation == self._prompt_generation:
            return

        self._prompt_generation = generation

        async def request() -> None:
            await asyncio.sleep(0)
            if self._prompt_generation != generation or self._turn is not turn:
                return
            try:
                await player.async_request(generation, phase)
                if wait:
                    await player.async_wait_completed(generation)
            except Exception:
                _LOGGER.exception("Tivoo ready prompt request failed")

        return self._spawn_prompt(request(), phase)

    def _cancel_prompt(self) -> None:
        generation = self._prompt_generation
        if generation is None:
            return
        self._prompt_generation = None
        player = self.entity.prompt_player
        if player is None:
            return

        async def cancel() -> None:
            try:
                await player.async_cancel(generation)
            except Exception:
                _LOGGER.exception("Tivoo ready prompt cancellation failed")

        self._spawn_prompt(cancel(), "cancel")

    def _cancel_timer(self, reason: str) -> None:
        if cancel := self._timers.pop(reason, None):
            cancel()

    def _clear_timers(self) -> None:
        for reason in tuple(self._timers):
            self._cancel_timer(reason)

    def _arm(self, seconds: float, reason: str) -> None:
        self._cancel_timer(reason)
        turn = self._turn

        @callback
        def expired(_now) -> None:
            if turn is not None:
                self.entity.hass.async_create_task(
                    self._expire_timer(turn, reason, cancel), f"Tivoo {reason}"
                )

        cancel = async_call_later(self.entity.hass, seconds, expired)
        self._timers[reason] = cancel

    async def _expire_timer(
        self, turn: _Turn, reason: str, cancel: Callable[[], None]
    ) -> None:
        if self._turn is turn and self._timers.get(reason) is cancel:
            await self.ingress.async_stop_session(turn.session_id, reason)

    @callback
    def on_local_start(self, session_id: str, phrase: str | None) -> None:
        self.entity.interrupt_workflow_notice()
        self._session_id = session_id
        parent, self._qwen_followup_parent = self._qwen_followup_parent, None
        self._start_turn(
            PipelineStage.STT,
            start=0,
            confirmed=phrase is not None,
            local_phrase=phrase,
            local_mode=True,
            parent_session_id=parent,
        )
        self._guard(
            "on_local_start",
            session_id,
            parent_session_id=parent,
            is_followup=parent is not None,
        )

    @callback
    def on_gate(self, session_id: str) -> None:
        self._guard("on_gate", session_id)
        if session_id == self._session_id and self._turn and self._turn.local_mode:
            self._cancel_timer("local_gate_timeout")
            self._arm(6 if self._turn.local_phrase is None else 5, "command_timeout")
            if self._turn.local_phrase is None:
                self.display.update_voice(
                    self._turn.context.id, state=DisplayState.FOLLOWUP_WAIT, preset="standby"
                )

    @callback
    def on_activity(self, session_id: str, state: str) -> None:
        """Gate wake and follow-up on speech transitions."""
        self._guard("on_activity", session_id, state)
        if self._session_id is None:
            if state == "speech_start":
                self.entity.interrupt_workflow_notice()
                self._session_id = session_id
                self._start_turn(PipelineStage.WAKE_WORD)
                self.display.begin_candidate(self._turn.context.id)
            return

        turn = self._turn
        if session_id != self._session_id or turn is None:
            return
        if turn.local_mode:
            if state == "speech_start":
                self._observe("speech_started", turn)
                turn.command_started = True
                self._cancel_timer("command_timeout")
                self._arm(17, "local_speech_timeout")
                self.display.update_voice(
                    turn.context.id,
                    clear=(DisplayState.WAKE_CONFIRMED, DisplayState.FOLLOWUP_WAIT),
                    state=DisplayState.ACTIVE_LISTENING, preset="question_listening",
                )
            else:
                endpoint_source = self.ingress.local_endpoint_source(session_id)
                if endpoint_source in {"device", "server_target"}:
                    self._observe("endpoint_source", turn, endpoint_source)
                self._observe("speech_ended", turn)
                # Keep ACTIVE_LISTENING visible while Sherpa drains/finalizes.
                # STT_END atomically replaces it with THINKING or retires the turn.
            return
        if self._followup and state == "speech_start":
            self._cancel_prompt()
            self._start_turn(PipelineStage.STT)
        elif turn.waiting_for_wake:
            if state == "speech_start":
                self.display.begin_candidate(turn.context.id)
                self._cancel_timer("wake_miss")
            else:
                self.display.end_candidate(turn.context.id)
                if "wake_miss" not in self._timers:
                    self._arm(3, "wake_miss")

    def _start_turn(
        self,
        stage: PipelineStage,
        *,
        interrupted: _Turn | None = None,
        start: int | None = None,
        confirmed: bool = False,
        prompt_before_command: bool = False,
        local_phrase: str | None = None,
        local_mode: bool = False,
        parent_session_id: str | None = None,
    ) -> None:
        self._clear_timers()
        is_followup = self._followup or (local_mode and parent_session_id is not None)
        parent_turn_id = self._followup_parent_turn_id if is_followup else None
        self._followup_parent_turn_id = None
        self._followup = False
        session_id = self._session_id
        assert session_id is not None
        # Capture the boundary synchronously, before transport dispatches any
        # PCM following the speech-start frame in the same TCP read.
        if start is None:
            start = self.ingress.ingress_offset(session_id)
        player = self.entity.prompt_player
        context = Context()
        tts = PipelineTtsEvents(
            self.entity.hass,
            self.entity.adapter,
            player.async_yield_to_tts if player is not None and not local_mode else None,
            session_id=session_id if local_mode else None,
        )
        turn = _Turn(
            session_id,
            context,
            tts,
            waiting_for_wake=stage == PipelineStage.WAKE_WORD,
            confirmed=confirmed,
            prompt_before_command=prompt_before_command,
            local_phrase=local_phrase,
            local_mode=local_mode,
            qwen_parent_session_id=parent_session_id,
        )
        previous = self._turn
        if previous is not None:
            self._observe("terminate", previous, "interrupted")
        self._turn = turn
        self._observe(
            "begin_turn", turn, session_id,
            parent_turn_id=parent_turn_id, is_followup=is_followup,
        )
        if confirmed or is_followup:
            self._receiver_duck_begin(turn)
        self.display.begin_generation(
            turn.context.id, reply_active=not local_mode, wake=local_mode and confirmed,
            mood_during_speech=local_mode,
        )
        if confirmed and not local_mode:
            self._show(
                self.display.async_set_intent(
                    DisplayState.WAKE_CONFIRMED,
                    build_expression_command("question_listening"),
                    generation=turn.context.id,
                ),
                "wake confirmed",
            )
        elif stage is PipelineStage.STT and not local_mode:
            self._show(
                self.display.async_set_intent(
                    DisplayState.ACTIVE_LISTENING,
                    build_expression_command("question_listening"),
                    generation=turn.context.id,
                ),
                "followup listening",
            )
        if local_mode:
            self._arm(6, "local_gate_timeout")
        elif turn.waiting_for_wake:
            self._arm(15, "wake_candidate_timeout")
        if previous is not None and interrupted is None:
            prior_task = asyncio.gather(
                *(
                    task
                    for task in (previous.task, previous.watcher)
                    if task is not None
                ),
                return_exceptions=True,
            )
        else:
            prior_task = self._closing
        if self._closing is not None and self._closing.done():
            self._closing = None
        turn.task = self.entity.hass.async_create_background_task(
            self._run_turn(turn, stage, start, prior_task, interrupted),
            "Tivoo satellite Pipeline",
        )

    async def _async_route_local_transcript(
        self, turn: _Turn
    ) -> LocalRouteResult:
        """Run only HA sentence triggers and strict local intents."""
        text = turn.transcript
        if not isinstance(text, str) or not (text := text.strip()):
            return LocalRouteResult(False, "", False)

        music_result = await async_handle_music_quick_command(
            self.entity.hass, text, context=turn.context
        )
        if music_result.handled:
            return LocalRouteResult(
                True,
                music_result.user_message,
                False,
                "action_done" if music_result.success else "error",
            )

        try:
            volume_result = await async_handle_listening_volume_command(
                self.entity.hass,
                self.entity.runtime,
                text,
                context=turn.context,
            )
        except ListeningVolumeFailure as err:
            return LocalRouteResult(True, err.user_message, False, "error")
        except HomeAssistantError:
            return LocalRouteResult(True, "", False, "error")
        if volume_result is not None:
            return LocalRouteResult(True, "", False, "action_done")

        pipeline = async_get_pipeline(self.entity.hass, turn.local_pipeline_id)
        language = (
            pipeline.conversation_language
            or pipeline.language
            or self.entity.hass.config.language
        )
        await conversation.async_prepare_intents(self.entity.hass, language)

        registry_entry = self.entity.registry_entry
        user_input = conversation.ConversationInput(
            text=text,
            context=turn.context,
            conversation_id=None,
            device_id=registry_entry.device_id if registry_entry else None,
            satellite_id=self.entity.entity_id,
            language=language,
            agent_id=(
                pipeline.conversation_engine
                or conversation.HOME_ASSISTANT_AGENT
            ),
        )
        with (
            chat_session.async_get_chat_session(
                self.entity.hass, None, context=turn.context
            ) as session,
            conversation.async_get_chat_log(
                self.entity.hass, session, user_input
            ) as chat_log,
        ):
            trigger_response = (
                await conversation.async_handle_sentence_triggers(
                    self.entity.hass, user_input, chat_log
                )
            )
            if trigger_response:
                return LocalRouteResult(True, trigger_response, False)

            if pipeline.prefer_local_intents:
                intent_response = await conversation.async_handle_intents(
                    self.entity.hass, user_input, chat_log
                )
                if intent_response is not None:
                    self._observe("apply_local_intent_result", turn, intent_response)
                    speech = intent_response.speech.get("plain", {}).get(
                        "speech", ""
                    )
                    return LocalRouteResult(
                        True,
                        speech,
                        False,
                        intent_response.response_type.value,
                    )

        return LocalRouteResult(False, "", False)

    async def _async_route_transcript(self, turn: _Turn) -> LocalRouteResult:
        """Gate workflow/future intent before side-effecting local matching."""
        orchestrator = self.entity.workflow_orchestrator or WorkflowOrchestrator(
            self.entity.hass
        )
        state = await orchestrator.endpoint_state(self.entity.unique_id)
        if self._turn is not turn or turn.error:
            return LocalRouteResult(True, "", False)

        router = ConversationRouter()
        decision = router.route(turn.transcript or "", state)
        local = LocalRouteResult(False, "", False)
        # FAST means no workflow capability claimed the utterance. Only then may
        # the existing local matcher perform an immediate device action.
        if decision.route == "FAST":
            local = await self._async_route_local_transcript(turn)
            if self._turn is not turn or turn.error:
                return LocalRouteResult(True, "", False)
            state["local_intent_matched"] = local.handled
            decision = router.route(turn.transcript or "", state)

        turn.workflow_route = decision
        # Only bounded route/features/timing; no transcript or PCM in diagnostics.
        self._technical(
            "tivoo", "INFO", "Workflow route " + json.dumps(asdict(decision)), turn
        )
        if decision.route == "LOCAL":
            return local
        if decision.route == "FAST":
            return local
        if decision.route == "CLARIFY":
            speech = decision.clarification or "请说明你是想现在执行，还是创建自动任务。"
        elif decision.route == "WORKFLOW_READ":
            facts = await orchestrator.async_handle_native_read(
                turn.transcript,
                endpoint_id=self.entity.unique_id,
                request_id=str(uuid.uuid4()),
                source_turn_id=turn.context.id,
            )
            speech = facts.speech
        elif decision.route == "WORKFLOW_MANAGE":
            managed = await orchestrator.async_handle_native_manage(
                turn.transcript,
                endpoint_id=self.entity.unique_id,
                request_id=str(uuid.uuid4()),
                source_turn_id=turn.context.id,
            )
            if isinstance(managed, AuthoritativeSpeechFacts):
                speech = managed.speech
                commit_ms = managed.data.get("commit_ms")
                if isinstance(commit_ms, (int, float)):
                    self._technical(
                        "tivoo",
                        "INFO",
                        "Workflow commit "
                        + json.dumps(
                            {"commit_ms": round(commit_ms, 2)},
                            separators=(",", ":"),
                        ),
                        turn,
                    )
            else:
                turn.workflow_request = {
                    "request_id": managed.request_id,
                    "draft_id": managed.draft_id,
                    "task_session_id": managed.task_session_id,
                    "status": managed.status,
                    "route_ms": decision.route_ms,
                }
                self.entity.watch_workflow_plan(managed)
                speech = "已选择，正在继续整理。"
        else:
            request_id = str(uuid.uuid4())
            started = await orchestrator.async_start_voice_plan(
                turn.transcript,
                endpoint_id=self.entity.unique_id,
                request_id=request_id,
                source_turn_id=turn.context.id,
                reason=decision.reason,
            )
            if isinstance(started, AuthoritativeSpeechFacts):
                speech = started.speech
            else:
                turn.workflow_request = {
                    "request_id": started.request_id,
                    "draft_id": started.draft_id,
                    "task_session_id": started.task_session_id,
                    "status": started.status,
                    "route_ms": decision.route_ms,
                }
                self.entity.watch_workflow_plan(started)
                speech = "已接收，正在整理。"
        if self._turn is not turn or turn.error:
            return LocalRouteResult(True, "", False)
        return LocalRouteResult(True, speech, False)
    def _show_failure_display(self, turn: _Turn) -> None:
        """Show one bounded session failure without changing voice ownership."""
        self.display.update_voice(
            turn.context.id,
            clear=(DisplayState.TOOLUSE, DisplayState.THINKING),
            state=DisplayState.ERROR,
            preset="error",
            ttl=FAILURE_DISPLAY_TTL_SECONDS,
        )

    async def _async_respond_local_route(
        self, turn: _Turn, result: LocalRouteResult
    ) -> None:
        """Render a handled local route without leaking unsafe errors."""
        if result.response_type == "error":
            self._show_failure_display(turn)
            await self.display.async_force_recompute()
        if result.response_type == "action_done":
            await self._async_run_local_ack(turn, "success")
        elif result.response_type == "error" and result.speech:
            await self._async_run_local_tts(turn, result.speech)
        elif result.response_type in {"partial_action_done", "error"}:
            await self._async_run_local_ack(turn, "failure")
        elif result.speech:
            await self._async_run_local_tts(turn, result.speech)


    async def _async_run_local_ack(self, turn: _Turn, result: str) -> None:
        """Start one S3-resident local action acknowledgement."""
        playback_id = str(uuid.uuid4())
        turn.local_ack_playback_id = playback_id
        turn.tts_attempted = True
        await self.entity.adapter.async_send_local_ack(
            playback_id, turn.session_id, result
        )

    @staticmethod
    def _response_playback_id(turn: _Turn) -> str | None:
        return turn.local_ack_playback_id or turn.tts.playback_id

    async def _async_run_local_tts(self, turn: _Turn, speech: str) -> None:
        """Synthesize a local-hit response with the selected HA pipeline only."""
        pipeline = async_get_pipeline(self.entity.hass, turn.local_pipeline_id)
        registry_entry = self.entity.registry_entry
        run = PipelineRun(
            hass=self.entity.hass,
            context=turn.context,
            pipeline=pipeline,
            start_stage=PipelineStage.TTS,
            end_stage=PipelineStage.TTS,
            event_callback=self.entity._internal_on_pipeline_event,
            tts_audio_output=self.entity.tts_options,
        )
        with chat_session.async_get_chat_session(
            self.entity.hass, None, context=turn.context
        ) as session:
            pipeline_input = PipelineInput(
                run=run,
                session=session,
                tts_input=speech,
                device_id=registry_entry.device_id if registry_entry else None,
                satellite_id=self.entity.entity_id,
            )
            previous_event_turn = self._event_turn
            self._event_turn = turn
            try:
                # Direct TTS runs need HA validation to prepare the ResultStream.
                await turn.tts.async_run(pipeline_input.execute(validate=True))
            finally:
                self._event_turn = previous_event_turn

    async def _async_run_qwen_text(self, turn: _Turn) -> None:
        """Hand a Sherpa transcript to Qwen without replaying microphone PCM."""
        qwen = self.entity.qwen_bridge
        transcript = turn.transcript
        if qwen is None or not transcript or self._turn is not turn or turn.error:
            return

        await turn.tts.async_close()
        if self._turn is not turn or turn.error:
            return

        owner = qwen.create_turn(
            turn.session_id,
            turn.context.id,
            current=lambda: self._turn is turn and not turn.error,
            prompt_player=self.entity.prompt_player,
            parent_session_id=turn.qwen_parent_session_id,
        )
        turn.tts = owner

        def on_qwen_event(event: dict) -> None:
            if self._turn is not turn or turn.error:
                return
            if event.get("type") != "tool.call":
                return
            self._observe("qwen_tool_event", turn, event)
            if (
                event.get("status") == "failed"
                and _is_failure_display_tool(event.get("name"))
            ):
                self._show_failure_display(turn)
            if any(
                status in {"received", "running"} for _, status in owner.tools.values()
            ):
                self.display.update_voice(
                    turn.context.id,
                    state=DisplayState.TOOLUSE,
                    preset="tooluse",
                )
            else:
                self.display.update_voice(
                    turn.context.id,
                    clear=(DisplayState.TOOLUSE,),
                )

        def on_qwen_result(result: QwenResult) -> None:
            if self._turn is not turn or turn.error:
                return
            self._observe(
                "qwen_result", turn, result.transcript, getattr(owner, "timings", {})
            )
            self._technical("qwen", "INFO", "Qwen response completed", turn)
            turn.continue_conversation = bool(
                result.followup_eligible
                and turn.valid_stt
                and result.transcript.rstrip().endswith(("？", "?"))
            )
            owner.keep_socket = turn.continue_conversation

        def connection_lost() -> None:
            if self._turn is turn:
                self._technical("qwen", "WARNING", "Qwen connection lost", turn)
                turn.continue_conversation = False
                self.entity.hass.async_create_task(
                    self.ingress.async_stop_session(
                        turn.session_id, "qwen_connection_lost"
                    ),
                    "Tivoo retained Qwen connection ended",
                )

        owner.on_connection_lost = connection_lost
        try:
            await qwen.async_run_text(
                owner,
                transcript,
                on_qwen_event,
                on_result=on_qwen_result,
            )
        except Exception:
            self._technical("qwen", "ERROR", "Qwen response failed", turn)
            raise
        if self._turn is turn:
            turn.run_end = True
            turn.intent_finished = True

    async def _run_turn(
        self,
        turn: _Turn,
        stage: PipelineStage,
        start: int,
        prior: asyncio.Future | None,
        interrupted: _Turn | None,
    ) -> None:
        cleanup = (
            asyncio.create_task(self._interrupt_turn(interrupted))
            if interrupted
            else None
        )
        try:
            if turn.prompt_before_command:
                if cleanup is not None:
                    await asyncio.shield(cleanup)
                elif prior is not None:
                    await asyncio.shield(asyncio.gather(prior, return_exceptions=True))
                prompt = self._request_prompt(turn, "ready", wait=True)
                if prompt is not None:
                    await asyncio.shield(prompt)
                if self._turn is not turn:
                    return
                # Start at fresh PCM, never HA's buffered wake-word tail.
                start = self.ingress.ingress_offset(turn.session_id)
            async def ready() -> None:
                if self._turn is not turn:
                    raise RuntimeError("local turn was superseded")
                await self.entity.adapter.async_send_message(
                    TYPE_STT_READY, json.dumps({"session_id": turn.session_id}).encode()
                )

            def input_drained() -> None:
                if self._turn is turn:
                    self._cancel_timer("local_speech_timeout")
                    if self.entity.qwen_bridge is None or not turn.valid_stt:
                        self._arm(_LOCAL_STT_FINALIZE_SECONDS, "stt_finalize_timeout")

            async with self.ingress.audio_subscription(
                turn.session_id, start=start, consumer=turn,
                on_pull=ready if turn.local_mode else None,
                on_eof=input_drained if turn.local_mode else None,
            ) as audio:
                if cleanup is not None:
                    await asyncio.shield(cleanup)
                elif prior is not None:
                    # Reconnect/follow-up must not overtake the previous public
                    # caller, including its asynchronous cancellation cleanup.
                    if turn.local_mode:
                        clean = await asyncio.shield(prior)
                        if self._closing is prior:
                            self._closing = None
                        if clean is False:
                            raise RuntimeError("previous local owner cleanup unconfirmed")
                    else:
                        await asyncio.shield(asyncio.gather(prior, return_exceptions=True))
                if self._turn is not turn:
                    return
                if turn.local_mode:
                    _, turn.local_pipeline_id = self.entity.validate_local_pipeline()
                self._event_turn = turn
                try:
                    if turn.local_mode:
                        await turn.tts.async_run(
                            self.entity.async_accept_pipeline_from_satellite(
                                audio,
                                PipelineStage.STT,
                                end_stage=PipelineStage.STT,
                                context=turn.context,
                                wake_word_phrase=turn.local_phrase,
                            )
                        )
                        if (
                            self._turn is turn
                            and not turn.error
                            and turn.valid_stt
                            and turn.transcript
                        ):
                            local_route = await self._async_route_transcript(turn)
                            # The route may have awaited while its turn was retired.
                            if self._turn is turn and not turn.error:
                                self._observe(
                                    "local_route_finished", turn,
                                    handled=local_route.handled,
                                    response_kind=local_route.response_type or "sentence",
                                    speech=local_route.speech,
                                )
                            if self._turn is not turn or turn.error:
                                return
                            if local_route.handled:
                                if (
                                    turn.qwen_parent_session_id
                                    and self.entity.qwen_bridge is not None
                                ):
                                    await self.entity.qwen_bridge.async_release_parent(
                                        turn.qwen_parent_session_id
                                    )
                                    turn.qwen_parent_session_id = None
                                turn.intent_finished = True
                                turn.continue_conversation = (
                                    local_route.continue_conversation
                                )
                                await self._async_respond_local_route(
                                    turn, local_route
                                )
                            else:
                                await self._async_run_qwen_text(turn)
                    else:
                        await turn.tts.async_run(
                            self.entity.async_accept_pipeline_from_satellite(
                                audio, stage, context=turn.context
                            )
                        )
                finally:
                    self._event_turn = None
        except asyncio.CancelledError:
            raise
        except Exception:
            self._technical("tivoo", "ERROR", "Voice pipeline failed", turn)
            _LOGGER.exception("Tivoo satellite Pipeline or PCM handoff failed")
            turn.error = True
        finally:
            if cleanup is not None:
                await asyncio.gather(cleanup, return_exceptions=True)

        if self._turn is not turn:
            return
        turn.run_returned = True
        if turn.local_mode and not turn.stt_started and not turn.error:
            await self.ingress.async_stop_session(turn.session_id, "wake_intercepted")
        elif turn.error or not turn.command_started or turn.tts.send_failed:
            await self.ingress.async_stop_session(turn.session_id, "pipeline_failed")
        elif turn.local_mode:
            playback_id = self._response_playback_id(turn)
            if playback_id is None and turn.tts_attempted:
                await self.ingress.async_stop_session(turn.session_id, "tts_missing")
            elif playback_id is None or turn.playback_completed:
                await self._complete_response(turn)
        elif turn.tts.playback_id is None and not self._followup:
            await self._complete_response(turn)

    async def _complete_response(self, turn: _Turn) -> None:
        """Open follow-up only when HA explicitly requests another turn."""
        if self._turn is not turn:
            return
        if turn.local_mode:
            if not turn.run_returned or turn.response_finished:
                return
            if self._response_playback_id(turn) is not None and not turn.playback_completed:
                return
            if turn.error or turn.tts.send_failed:
                self._observe(
                    "terminate", turn, "failed",
                    failure={"category": "pipeline", "summary": "pipeline_failed"},
                )
            elif turn.playback_completed_mono is not None:
                # Qwen may finish its protocol checks after physical playback.
                # Use the real device completion boundary, not this later return.
                self._observe(
                    "playback_state", turn, "completed", mono=turn.playback_completed_mono
                )
            turn.response_finished = True
            self.display.end_generation(turn.context.id)
            self.entity.tts_response_finished()
            if (turn.continue_conversation and turn.valid_stt and turn.run_end and
                not turn.error and not turn.tts.send_failed and
                self.ingress.grant_followup(turn.session_id)):
                self._arm(5, "followup_handoff_timeout")
                try:
                    async with asyncio.timeout(5):
                        await self.entity.adapter.async_send_message(
                            TYPE_FOLLOWUP_OPEN, json.dumps({"session_id":turn.session_id}).encode()
                        )
                except (HomeAssistantError, OSError, RuntimeError):
                    await self.ingress.async_stop_session(turn.session_id,"followup_send_failed")
                return
        elif turn.continue_conversation:
            self._open_followup()
            return
        await self.ingress.async_stop_session(turn.session_id, "conversation_complete")

    async def _interrupt_turn(self, turn: _Turn) -> None:
        """Join the interrupted caller and its audio owner before reusing Assist."""
        try:
            async with asyncio.timeout(5):
                await turn.tts.async_stop_playback()
        finally:
            if turn.task is not None and not turn.task.done():
                if not turn.task.cancelling():
                    turn.task.cancel()
                await asyncio.gather(turn.task, return_exceptions=True)
            # Also covers an already-returned caller and propagates a failed
            # Wyoming cleanup so the replacement cannot overtake it.
            await turn.tts.async_close()

    async def _retire_local(
        self, turn: _Turn, prior: asyncio.Future | None, reason: str,
        cancel_task: bool, started_at: float,
    ) -> bool:
        clean = False
        completed = False
        try:
            clean = True
            if prior is not None:
                try:
                    clean = await asyncio.shield(prior) is not False
                except Exception:
                    _LOGGER.exception("Previous Tivoo owner cleanup failed")
                    clean = False
            if reason not in {"conversation_complete", "followup", "wake_intercepted"} and not turn.playback_completed:
                try:
                    async with asyncio.timeout(5):
                        await turn.tts.async_stop_playback()
                except (HomeAssistantError, OSError, RuntimeError):
                    _LOGGER.warning("Tivoo targeted old playback stop could not be sent")
            if turn.task is not None:
                if cancel_task and not turn.task.done() and not turn.task.cancelling():
                    turn.task.cancel()
                result, = await asyncio.gather(turn.task, return_exceptions=True)
                if isinstance(result, Exception):
                    clean = False
                    _LOGGER.error("Tivoo old Pipeline failed: %s", result)
            try:
                await turn.tts.async_close()
                if self.entity.qwen_bridge is not None and reason != "followup":
                    await self.entity.qwen_bridge.async_release_parent(
                        turn.qwen_parent_session_id or turn.session_id
                    )
                    turn.qwen_parent_session_id = None
            except Exception:
                _LOGGER.exception("Tivoo old TTS owner cleanup failed")
                clean = False
            if turn.stop_unconfirmed:
                _LOGGER.error("AstrBot remote session stop unconfirmed")
                clean = False
            if not turn.response_finished:
                self.entity.tts_response_finished()
            completed = True
            return clean
        finally:
            _LOGGER.info(
                "retire_metrics session=%s reason=%s duration_ms=%d clean=%s",
                turn.session_id, reason,
                round((self.entity.hass.loop.time() - started_at) * 1000),
                completed and clean,
            )

    def _start_watcher(self, turn: _Turn) -> None:
        if turn.watcher is not None or turn.waiting_for_wake or self._followup:
            return
        start = self.ingress.ingress_offset(turn.session_id)
        turn.watcher_consumer = object()
        turn.watcher = self.entity.hass.async_create_background_task(
            self._watch_wake_word(turn, start, turn.watcher_consumer),
            "Tivoo side wake word",
        )

    def _stop_watcher(self, turn: _Turn) -> asyncio.Task | None:
        if turn.watcher_consumer is not None:
            # Wyoming waits for its pending read on cancellation. Releasing
            # the cursor wakes that read even when no new MIC_PCM is arriving.
            self.ingress.release_subscription(turn.session_id, turn.watcher_consumer)
        task = turn.watcher
        if task is not None and not task.done():
            if not task.cancelling():
                task.cancel()
            return task
        return None

    async def _watch_wake_word(self, turn: _Turn, start: int, consumer: object) -> None:
        try:
            selection = self.entity.wake_word_provider(turn.pipeline_id)
        except Exception:
            _LOGGER.exception("Tivoo could not resolve the selected wake-word provider")
            return
        if selection is None:
            return
        provider, wake_word_id = selection

        while self._turn is turn and not self._followup and not turn.error:
            last_offset = start

            async def indexed_audio(
                audio: AsyncIterator[bytes],
                offset: int,
            ) -> AsyncIterator[tuple[bytes, int]]:
                nonlocal last_offset
                async for chunk in audio:
                    last_offset = offset
                    # Sherpa echoes this value as an opaque ingress position.
                    yield chunk, offset
                    offset += len(chunk)

            try:
                async with (
                    self.ingress.audio_subscription(
                        turn.session_id, start=start, consumer=consumer
                    ) as audio,
                    aclosing(indexed_audio(audio, start)) as chunks,
                ):
                    detection = await provider.async_process_audio_stream(
                        chunks, wake_word_id
                    )
            except Exception:
                _LOGGER.exception("Tivoo side wake-word detection failed")
                detection = None

            if self._turn is not turn or self._followup or turn.error:
                return
            if detection is not None and detection.wake_word_id == wake_word_id:
                # Provider queued chunks already exist in ingress. Replay
                # their union with pre-roll and later PCM as one subscription.
                detection_offset = (
                    last_offset if detection.timestamp is None else detection.timestamp
                )
                start_offset = self.ingress.handoff_start(detection_offset)
                for _, offset in detection.queued_audio or ():
                    start_offset = min(start_offset, offset)

                turn.interrupted = True
                turn.tts.stop_dispatch()
                self._start_turn(
                    PipelineStage.STT,
                    interrupted=turn,
                    start=start_offset,
                    confirmed=True,
                )
                return

            # HA Wyoming returns None when its connection ends. Reopen while
            # the turn is active, with backoff for a busy or offline provider.
            await asyncio.sleep(1)
            start = self.ingress.ingress_offset(turn.session_id)

    @callback
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Track command-start timers and route TTS through the run owner."""
        turn = self._event_turn
        if turn is None:
            return
        if turn is not self._turn:
            if turn.local_mode and event.type is PipelineEventType.STT_END:
                raise SpeechToTextError("stt-stream-failed", "Tivoo local turn superseded")
            return
        turn.tts(event)
        match event.type:
            case PipelineEventType.RUN_START:
                turn.pipeline_id = (event.data or {}).get("pipeline")
            case PipelineEventType.WAKE_WORD_END:
                if turn.waiting_for_wake and (event.data or {}).get("wake_word_output"):
                    turn.waiting_for_wake = False
                    self.display.end_candidate(turn.context.id)
                    player = self.entity.prompt_player
                    if player is not None and player.has_available_assets("ready"):
                        turn.interrupted = True
                        turn.tts.stop_dispatch()
                        self._start_turn(
                            PipelineStage.STT,
                            interrupted=turn,
                            confirmed=True,
                            prompt_before_command=True,
                        )
                        return
                    self._receiver_duck_begin(turn)
                    self._show(
                        self.display.async_set_intent(
                            DisplayState.WAKE_CONFIRMED,
                            build_expression_command("question_listening"),
                            generation=turn.context.id,
                        ),
                        "wake confirmed",
                    )
                    self._clear_timers()
                    self._arm(5, "command_timeout")
                    self._request_prompt(turn, "wake")
            case PipelineEventType.STT_START:
                turn.stt_started = True
                if turn.local_mode:
                    return
                if "command_timeout" not in self._timers:
                    self._arm(5, "command_timeout")
                if turn.confirmed and not turn.prompt_before_command:
                    self._request_prompt(turn, "confirmed")
                self._start_watcher(turn)
            case PipelineEventType.STT_VAD_START:
                if turn.local_mode:
                    turn.error = True
                    # HA invokes this public callback synchronously while
                    # consuming audio. Raising aborts STT before normal EOF.
                    raise SpeechToTextError("stt-stream-failed", "Unexpected HA VAD in Tivoo local STT")
                turn.command_started = True
                self._cancel_timer("command_timeout")
                self._cancel_prompt()
            case PipelineEventType.INTENT_END:
                intent_output = (event.data or {}).get("intent_output")
                turn.continue_conversation = (
                    isinstance(intent_output, dict)
                    and intent_output.get("continue_conversation") is True
                )
                if turn.local_mode:
                    turn.intent_finished = True
                    self.display.update_voice(
                        turn.context.id, clear=(DisplayState.TOOLUSE,)
                    )
                    response = intent_output.get("response") if isinstance(intent_output, dict) else None
                    turn.continue_conversation = bool(
                        turn.continue_conversation and turn.valid_stt and not turn.error
                        and isinstance(response, dict)
                        and response.get("response_type") in {"action_done", "query_answer"}
                    )
            case PipelineEventType.RUN_END:
                turn.run_end = True
            case PipelineEventType.TTS_START | PipelineEventType.TTS_END:
                turn.tts_attempted = True
            case PipelineEventType.INTENT_PROGRESS:
                if (event.data or {}).get("tts_start_streaming") is True:
                    turn.tts_attempted = True
            case PipelineEventType.STT_VAD_END | PipelineEventType.STT_END:
                if turn.local_mode:
                    if event.type is PipelineEventType.STT_VAD_END or not self.ingress.local_input_drained(turn.session_id):
                        turn.error = True
                        # Core calls STT_END synchronously before recognizing
                        # Intent. A PipelineError enters its existing error
                        # cleanup; scheduling a stop task here is too late.
                        raise SpeechToTextError("stt-stream-failed", "Tivoo STT ended before normal input EOF")
                    self._cancel_timer("stt_finalize_timeout")
                else:
                    self.ingress.release_subscription(turn.session_id, turn)
                if event.type is PipelineEventType.STT_END:
                    self._technical("sherpa", "INFO", "STT completed", turn)
                    text = ((event.data or {}).get("stt_output") or {}).get("text")
                    if (
                        turn.command_started
                        and not turn.error
                        and isinstance(text, str)
                        and text.strip()
                    ):
                        turn.valid_stt = True
                        turn.stt_final_mono = self.entity.hass.loop.time()
                        self._observe("stt_final", turn, text.strip())
                        if turn.local_mode:
                            turn.transcript = text.strip()
                        if turn.local_mode:
                            self.display.update_voice(
                                turn.context.id,
                                clear=(DisplayState.WAKE_CONFIRMED, DisplayState.ACTIVE_LISTENING,
                                       DisplayState.FOLLOWUP_WAIT),
                                state=DisplayState.THINKING, preset="thinking", reply_active=True,
                            )
                        else:
                            self._show(
                                self.display.async_enter_thinking(turn.context.id),
                                "thinking",
                            )
                    elif turn.local_mode:
                        self.display.end_generation(turn.context.id)
                    else:
                        self.display.end_candidate(turn.context.id)
                        self._show(
                            self.display.async_clear_intent(
                                DisplayState.WAKE_CONFIRMED, generation=turn.context.id
                            ),
                            "empty STT",
                        )
            case PipelineEventType.ERROR:
                data = event.data or {}
                is_stt = str(data.get("code", "")).startswith("stt-")
                self._technical(
                    "sherpa" if is_stt else "tivoo", "ERROR",
                    "STT pipeline error" if is_stt else "Voice pipeline error", turn,
                )
                turn.error = True
                self._cancel_timer("stt_finalize_timeout")
                _LOGGER.warning(
                    "Tivoo Assist Pipeline error code=%s message=%s",
                    data.get("code"),
                    data.get("message"),
                )
                if turn.local_mode:
                    self.display.end_generation(turn.context.id)
                else:
                    self._show(self.display.async_end_generation(turn.context.id), "error")

    @callback
    def on_playback(self, playback_id: str, state: str) -> None:
        """Use the matching physical playback terminal state."""
        if self.entity.on_workflow_playback(playback_id, state):
            return
        if self.entity.qwen_bridge is not None:
            self.entity.qwen_bridge.on_playback(playback_id, state)
        player = self.entity.prompt_player
        if player is not None and player.on_playback(playback_id, state):
            return
        turn = self._turn
        if (
            turn is None
            or self._response_playback_id(turn) != playback_id
            or self._followup
        ):
            return
        if turn.local_mode and turn.playback_terminal:
            return
        if state in {"completed", "stopped", "interrupted", "failed"}:
            self._technical(
                "audio", "ERROR" if state == "failed" else "INFO",
                f"Playback {state}", turn,
            )
        if state == "completed" and turn.error:
            self._observe(
                "terminate", turn, "failed",
                failure={"category": "pipeline", "summary": "pipeline_failed"},
            )
        elif state == "completed":
            if self.entity.control_center is not None and turn.local_mode:
                turn.playback_completed_mono = self.entity.hass.loop.time()
        elif state == "playing":
            self._observe("playback_state", turn, state)
            if (
                turn.workflow_request is not None
                and turn.stt_final_mono is not None
                and turn.workflow_route is not None
                and turn.workflow_route.route == "WORKFLOW_PLAN"
            ):
                ack_ms = max(
                    0.0,
                    (self.entity.hass.loop.time() - turn.stt_final_mono) * 1000,
                )
                self._technical(
                    "tivoo",
                    "WARNING" if ack_ms > 5000 else "INFO",
                    "Workflow ACK "
                    + json.dumps(
                        {
                            "ack_ms": round(ack_ms, 2),
                            "route_ms": round(
                                float(turn.workflow_request.get("route_ms") or 0), 2
                            ),
                            "budget_ms": 4500,
                            "hard_ceiling_ms": 5000,
                        },
                        separators=(",", ":"),
                    ),
                    turn,
                )
        elif state in {"stopped", "interrupted", "failed"}:
            self._observe(
                "terminate", turn,
                {"stopped": "cancelled", "interrupted": "interrupted", "failed": "failed"}[state],
                failure={"category": "playback", "summary": state},
            )
        if turn.local_mode and state in {"completed", "stopped", "interrupted", "failed"}:
            turn.playback_terminal = True
            if state == "completed":
                self.display.update_voice(
                    turn.context.id,
                    clear=(DisplayState.SPEAKING, DisplayState.TOOLUSE),
                    reply_active=False,
                )
            else:
                self.display.end_generation(turn.context.id)
        if state == "playing" and turn.local_mode:
            if turn.valid_stt and not turn.error and not turn.response_finished:
                self.display.update_voice(
                    turn.context.id, state=DisplayState.SPEAKING, preset="music"
                )
        elif state == "playing":
            self._show(
                self.display.async_set_intent(
                    DisplayState.SPEAKING,
                    build_expression_command("music"),
                    generation=turn.context.id,
                ),
                "speaking",
            )
        elif state == "completed":
            turn.playback_completed = True
            self.entity.hass.async_create_task(
                self._complete_response(turn), "Tivoo response complete"
            )
        elif state in ("stopped", "interrupted", "failed"):
            self._show(
                self.display.async_clear_intent(
                    DisplayState.SPEAKING, generation=turn.context.id
                ),
                "playback stopped",
            )
            self._arm(0, "playback_failed")

    def _open_followup(self) -> None:
        if self._turn is not None:
            self._stop_watcher(self._turn)
        self.entity.tts_response_finished()
        self._followup = True
        self._followup_parent_turn_id = (
            self._turn.context.id if self._turn is not None else None
        )
        if self._turn is not None:
            self._show(
                self.display.async_enter_followup(self._turn.context.id),
                "followup wait",
            )
        self._arm(8, "followup_timeout")
        if self._turn is not None:
            self._request_prompt(self._turn, "followup")

    @callback
    def on_end(self, session_id: str, reason: str) -> None:
        """Cancel the owning turn when its upload goes away."""
        self._guard("on_session_end", session_id, reason)
        if self._session_id != session_id:
            return
        self._session_id = None
        self._qwen_followup_parent = session_id if reason == "followup" else None
        self._followup = False
        self._cancel_prompt()
        self._clear_timers()
        turn, self._turn = self._turn, None
        self._followup_parent_turn_id = (
            turn.context.id if turn is not None and reason == "followup" else None
        )
        if turn is not None and reason not in {"followup", "superseded"}:
            self._receiver_duck_finish(turn)
        if turn is not None:
            if turn.local_mode:
                endpoint_source = self.ingress.local_endpoint_source(session_id)
                if endpoint_source in {"device", "server_target"}:
                    self._observe("endpoint_source", turn, endpoint_source)
                else:
                    self._observe(
                        "endpoint_source",
                        turn,
                        "timeout" if "timeout" in reason else "cancel",
                    )
            status = "failed"
            if reason in {"superseded", "interrupted", "barge_in"}:
                status = "interrupted"
            elif reason in {
                "ha_unload", "shutdown", "cancelled", "stopped",
                "conversation_complete", "followup", "followup_timeout", "wake_intercepted",
                "no_target_speaker",
            }:
                status = "cancelled"
            self._observe(
                "terminate", turn, status,
                failure={"category": "lifecycle", "summary": reason} if status == "failed" else None,
            )
        if (
            turn is not None
            and turn.tts.playback_id is not None
            and not turn.playback_completed
        ):
            _LOGGER.warning(
                "Tivoo microphone session ended during active TTS reason=%s "
                "playback_id=%s",
                reason,
                turn.tts.playback_id,
            )
        if turn is not None and turn.local_mode:
            turn.tts.stop_dispatch()
            self.display.end_generation(turn.context.id)
            task = turn.task
            cancel_task = task is not None and task is not asyncio.current_task()
            prior = self._closing
            self._closing = self.entity.hass.async_create_background_task(
                self._retire_local(turn, prior, reason, cancel_task, self.entity.hass.loop.time()),
                "Tivoo retire local owner"
            )
            self.entity.workflow_voice_idle()
            return
        if turn is not None:
            if self.entity.prompt_player is not None and (
                reason == "disconnected" or turn.tts.send_failed
            ):
                self.entity.prompt_player.release_tts(turn.tts.playback_id)
            self._show(
                self.display.async_end_generation(turn.context.id), "session end"
            )
            tasks = {turn.task, self._stop_watcher(turn)}
            event_turn = self._event_turn
            if event_turn is not None and not event_turn.interrupted:
                tasks.add(event_turn.task)
            pending: list[asyncio.Future] = []
            for task in tasks:
                if task is None or task.done():
                    continue
                pending.append(task)
                if task is not asyncio.current_task() and not task.cancelling():
                    task.cancel()
            if (
                not turn.playback_completed
                and turn.task is not None
                and (turn.task.done() or turn.task is asyncio.current_task())
            ):
                pending.append(
                    self.entity.hass.async_create_background_task(
                        self._close_tts(turn), "Tivoo close TTS"
                    )
                )
            if pending:
                if self._closing is not None and not self._closing.done():
                    pending.append(self._closing)
                self._closing = asyncio.gather(*pending, return_exceptions=True)
        self.entity.tts_response_finished()
        self.entity.workflow_voice_idle()

    async def _close_tts(self, turn: _Turn) -> None:
        try:
            await turn.tts.async_close()
        except Exception:
            _LOGGER.exception("Tivoo could not close the active TTS stream")

    async def async_shutdown(self) -> None:
        """Join the Pipeline and its owned TTS resources on unload."""
        self._cancel_prompt()
        await self.ingress.async_shutdown()
        if self._prompt_tasks:
            await asyncio.gather(*tuple(self._prompt_tasks), return_exceptions=True)
        if self._closing is not None:
            await asyncio.gather(self._closing, return_exceptions=True)


class TivooAssistSatellite(AssistSatelliteEntity):
    """Home Assistant Assist entrypoint for Tivoo speech sessions."""

    _attr_name = "Tivoo"

    def __init__(
        self,
        entry_id: str,
        ingress: AudioSessionManager,
        adapter: Esp32ConnectionAdapter,
        display: ExpressionCoordinator,
        *,
        qwen_bridge: QwenRealtimeBridge | None = None,
        control_center: ControlCenterObserver | None = None,
        target_speaker_guard: TargetSpeakerGuardRuntime | None = None,
        workflow_orchestrator: WorkflowOrchestrator | None = None,
        runtime: dict | None = None,
        receiver_volume_duck: ReceiverVolumeDuck | None = None,

    ) -> None:
        self._attr_unique_id = entry_id
        self._attr_tts_options = {
            "preferred_format": "mp3",
            "preferred_sample_rate": 32000,
            "preferred_sample_channels": 1,
        }
        self.adapter = adapter
        self.qwen_bridge = qwen_bridge
        self.control_center = control_center
        self.target_speaker_guard = target_speaker_guard
        self.workflow_orchestrator = workflow_orchestrator
        self._workflow_watchers: set[asyncio.Task] = set()
        self._workflow_closing = False
        self._pending_workflow_notice: _WorkflowNotice | None = None
        self._workflow_notice_owner: PipelineTtsEvents | None = None
        self.runtime = runtime if runtime is not None else {}

        self.display = display
        self.prompt_player: PromptSoundPlayer | None = None
        self.coordinator = AudioSessionCoordinator(
            self, ingress, display, receiver_volume_duck=receiver_volume_duck
        )
        self._unsubscribe_phase: Callable[[], None] | None = None
        self._unsubscribe_stop: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        """Bind transport callbacks after the entity is ready."""
        if self.workflow_orchestrator is None:
            self.workflow_orchestrator = await WorkflowOrchestrator.async_from_hass(
                self.hass
            )
        self.prompt_player = PromptSoundPlayer(self.hass, self.adapter)
        self.adapter.register_playback_handler(self.coordinator.on_playback)
        self.coordinator.ingress.on_activity = self.coordinator.on_activity
        self.coordinator.ingress.on_end = self.coordinator.on_end
        self.coordinator.ingress.on_local_start = self.coordinator.on_local_start
        self.coordinator.ingress.on_gate = self.coordinator.on_gate
        if self.target_speaker_guard is not None:
            self.target_speaker_guard.set_target_ended_callback(
                self.coordinator.async_server_target_endpoint
            )
            self.target_speaker_guard.set_no_target_callback(
                self.coordinator.async_no_target
            )
            self.target_speaker_guard.set_guard_event_callback(
                self.coordinator.on_guard_event
            )
        self._unsubscribe_phase = self.hass.bus.async_listen(
            _ASTRBOT_PHASE_EVENT, self._on_astrbot_phase
        )
        self._unsubscribe_stop = self.hass.bus.async_listen(
            "astrbot_stop_unconfirmed", self._on_astrbot_stop_unconfirmed
        )

    @callback
    def _on_astrbot_stop_unconfirmed(self, event: Event) -> None:
        turn = self.coordinator._event_turn
        if (turn is not None and turn.local_mode
            and event.data.get("satellite_id") == self.entity_id
            and event.data.get("context_id") == turn.context.id):
            turn.stop_unconfirmed = True

    @callback
    def _on_astrbot_phase(self, event: Event) -> None:
        """Accept only phases belonging to this satellite's active HA turn."""
        turn = self.coordinator._turn
        data = event.data
        if (
            turn is None
            or self.coordinator._session_id is None
            or self.coordinator._followup
            or turn.error
            or (
                turn.local_mode and (
                    not turn.valid_stt or turn.intent_finished
                    or turn.response_finished or turn.playback_terminal
                )
            )
            or data.get("satellite_id") != self.entity_id
            or data.get("context_id") != turn.context.id
            or self.display.active_generation != turn.context.id
        ):
            return
        if turn.local_mode:
            if data.get("phase") == "tool_call":
                self.display.update_voice(
                    turn.context.id, state=DisplayState.TOOLUSE, preset="tooluse"
                )
            elif data.get("phase") == "tool_call_result":
                self.display.update_voice(turn.context.id, clear=(DisplayState.TOOLUSE,))
            return
        if data.get("phase") == "tool_call":
            self.coordinator._show(
                self.display.async_set_intent(
                    DisplayState.TOOLUSE,
                    build_expression_command("tooluse"),
                    generation=turn.context.id,
                ),
                "tool phase",
            )
        elif data.get("phase") == "tool_call_result":
            self.coordinator._show(
                self.display.async_clear_intent(
                    DisplayState.TOOLUSE, generation=turn.context.id
                ),
                "tool result",
            )

    def watch_workflow_plan(self, started) -> None:
        """Observe one background planner request without owning the voice turn."""
        orchestrator = self.workflow_orchestrator
        if orchestrator is None or self._workflow_closing:
            return
        task = self.hass.async_create_background_task(
            self._async_watch_workflow_plan(orchestrator, started),
            f"Tivoo workflow voice {started.draft_id}",
        )
        self._workflow_watchers.add(task)
        task.add_done_callback(self._workflow_watchers.discard)

    async def _async_watch_workflow_plan(self, orchestrator, started) -> None:
        try:
            draft = await orchestrator.async_wait_for_plan(
                started.draft_id, started.request_id
            )
            if draft is None:
                return
            if draft.status != "failed":
                current = await orchestrator.async_notice_current(
                    started.draft_id, started.request_id
                )
                if current is None:
                    return
            speech = orchestrator.plan_result_speech(draft)
            if not speech:
                return
            self._pending_workflow_notice = _WorkflowNotice(
                started.draft_id,
                started.request_id,
                speech,
                getattr(draft, "planner_ms", None),
            )
            await self._async_maybe_start_workflow_notice()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Tivoo workflow planner watcher failed")

    def _spawn_workflow_task(self, coroutine, name: str) -> asyncio.Task | None:
        if self._workflow_closing:
            coroutine.close()
            return None
        task = self.hass.async_create_background_task(coroutine, name)
        self._workflow_watchers.add(task)
        task.add_done_callback(self._workflow_watchers.discard)
        return task

    def workflow_voice_idle(self) -> None:
        """Retry a still-current pending summary only after the voice owner is idle."""
        if self._workflow_closing:
            return

        async def after_close() -> None:
            closing = self.coordinator._closing
            if closing is not None and not closing.done():
                await asyncio.shield(closing)
            await self._async_maybe_start_workflow_notice()

        self._spawn_workflow_task(after_close(), "Tivoo workflow voice idle")

    async def _async_notice_is_current(self, notice: _WorkflowNotice) -> bool:
        orchestrator = self.workflow_orchestrator
        if orchestrator is None:
            return False
        current = await orchestrator.async_notice_current(
            notice.draft_id, notice.request_id
        )
        return current is not None

    async def _async_maybe_start_workflow_notice(self) -> None:
        notice = self._pending_workflow_notice
        if (
            notice is None
            or self._workflow_notice_owner is not None
            or self.coordinator._session_id is not None
            or self.coordinator._turn is not None
        ):
            return
        if not await self._async_notice_is_current(notice):
            if self._pending_workflow_notice is notice:
                self._pending_workflow_notice = None
            return
        await self._async_play_workflow_notice(notice)

    async def _async_play_workflow_notice(self, notice: _WorkflowNotice) -> None:
        """Speak one current Planner result through the existing Pipeline TTS owner."""
        if not await self._async_notice_is_current(notice):
            return
        _select_id, pipeline_id = self.validate_local_pipeline()
        pipeline = async_get_pipeline(self.hass, pipeline_id)
        context = Context()
        owner = PipelineTtsEvents(self.hass, self.adapter)
        self._workflow_notice_owner = owner
        run = PipelineRun(
            hass=self.hass,
            context=context,
            pipeline=pipeline,
            start_stage=PipelineStage.TTS,
            end_stage=PipelineStage.TTS,
            event_callback=owner,
            tts_audio_output=self.tts_options,
        )
        registry_entry = self.registry_entry
        try:
            with chat_session.async_get_chat_session(
                self.hass, None, context=context
            ) as session:
                pipeline_input = PipelineInput(
                    run=run,
                    session=session,
                    tts_input=notice.speech,
                    device_id=registry_entry.device_id if registry_entry else None,
                    satellite_id=self.entity_id,
                )
                await owner.async_run(pipeline_input.execute(validate=True))
            if owner.send_failed or owner.playback_id is None:
                if self._workflow_notice_owner is owner:
                    self._workflow_notice_owner = None
                if self._pending_workflow_notice is notice:
                    self._pending_workflow_notice = None
        except asyncio.CancelledError:
            raise
        except Exception:
            if self._workflow_notice_owner is owner:
                self._workflow_notice_owner = None
            if self._pending_workflow_notice is notice:
                self._pending_workflow_notice = None
            _LOGGER.exception("Tivoo workflow notice TTS failed")

    def on_workflow_playback(self, playback_id: str, state: str) -> bool:
        """Own physical playback for Planner notices without routing it to Qwen."""
        owner = self._workflow_notice_owner
        if owner is None or owner.playback_id != playback_id:
            return False
        notice = self._pending_workflow_notice
        if state == "playing":
            buffer = getattr(self.control_center, "technical_log", None)
            if buffer is not None:
                buffer.append(
                    "tivoo",
                    "INFO",
                    "Workflow planner notice "
                    + json.dumps(
                        {
                            "planner_ms": round(notice.planner_ms, 2)
                            if notice is not None
                            and isinstance(notice.planner_ms, (int, float))
                            else None,
                        },
                        separators=(",", ":"),
                    ),
                )
            return True
        if state not in {"completed", "stopped", "interrupted", "failed"}:
            return True

        if state in {"completed", "failed"} and self._pending_workflow_notice is notice:
            self._pending_workflow_notice = None
        self._workflow_notice_owner = None
        self._spawn_workflow_task(
            owner.async_close(), "Tivoo close workflow notice TTS"
        )
        return True

    def interrupt_workflow_notice(self) -> None:
        """Stop only the current notice audio; the authoritative Draft remains."""
        owner = self._workflow_notice_owner
        if owner is None:
            return

        async def stop_notice() -> None:
            try:
                await owner.async_stop_playback()
                await owner.async_close()
            finally:
                if self._workflow_notice_owner is owner:
                    self._workflow_notice_owner = None

        self._spawn_workflow_task(stop_notice(), "Tivoo interrupt workflow notice")

    def validate_local_pipeline(self) -> tuple[str, str]:
        """Resolve the same dedicated device pipeline used by health checks."""
        return validate_tivoo_local_pipeline(self.hass, self._attr_unique_id)

    @property
    def pipeline_entity_id(self) -> str | None:
        turn = self.coordinator._event_turn
        if turn and turn.local_mode:
            select_id, pipeline_id = self.validate_local_pipeline()
            if pipeline_id != turn.local_pipeline_id:
                raise ValueError("Tivoo local pipeline selection changed before start")
            return select_id
        return super().pipeline_entity_id

    @callback
    def wake_word_provider(
        self,
        pipeline_id: str | None,
    ) -> tuple[wake_word.WakeWordDetectionEntity, str] | None:
        """Use the same pipeline selection and wake engine as HA Assist."""
        pipeline = async_get_pipeline(self.hass, pipeline_id)
        entity_id = pipeline.wake_word_entity or wake_word.async_default_entity(
            self.hass
        )
        if (
            entity_id is not None
            and (
                provider := wake_word.async_get_wake_word_detection_entity(
                    self.hass, entity_id
                )
            )
            is not None
        ):
            return provider, pipeline.wake_word_id or _WAKE_WORD_ID
        _LOGGER.warning("No wake word entity for Tivoo side detection")
        return None

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        """Wake words are configured in the selected HA pipeline."""
        return AssistSatelliteConfiguration([], [], 0)

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        """There is no device-local wake word configuration."""

    @callback
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Forward HA Pipeline events to the owning turn."""
        self.coordinator.on_pipeline_event(event)

    async def async_will_remove_from_hass(self) -> None:
        """Close the upload and wait for its Pipeline before transport unload."""
        self._workflow_closing = True
        if self._unsubscribe_phase is not None:
            self._unsubscribe_phase()
            self._unsubscribe_phase = None
        if self.target_speaker_guard is not None:
            self.target_speaker_guard.set_target_ended_callback(None)
            self.target_speaker_guard.set_no_target_callback(None)
            self.target_speaker_guard.set_guard_event_callback(None)
        if self._workflow_watchers:
            for task in tuple(self._workflow_watchers):
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tuple(self._workflow_watchers), return_exceptions=True)
            self._workflow_watchers.clear()
        owner = self._workflow_notice_owner
        self._workflow_notice_owner = None
        if owner is not None:
            await owner.async_close()
        self._pending_workflow_notice = None
        close_orchestrator = getattr(self.workflow_orchestrator, "async_close", None)
        if close_orchestrator is not None:
            await close_orchestrator()
        await self.coordinator.async_shutdown()
        if self._unsubscribe_stop is not None:
            self._unsubscribe_stop()
            self._unsubscribe_stop = None
        self.coordinator.ingress.on_activity = None
        self.coordinator.ingress.on_end = None
        self.coordinator.ingress.on_local_start = None
        self.coordinator.ingress.on_gate = None
