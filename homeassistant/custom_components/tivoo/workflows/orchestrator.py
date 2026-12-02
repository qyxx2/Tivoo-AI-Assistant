"""B10 read/request boundary; no mutation, cloud execution or speech ownership."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from ..const import WORKFLOW_RUNTIME_DATA
from .command import WorkflowCommandError
from .interaction import PendingSelectionV1

MAX_RESULT_BYTES = 32 * 1024
_NATIVE_ORCHESTRATOR_DATA = "tivoo_ha_native_workflow_orchestrator"
_SUMMARY_FIELDS = (
    "workflow_id",
    "revision",
    "name",
    "enabled",
    "lifecycle",
    "runtime_status",
    "registration_status",
    "next_run_at",
    "next_run_reason",
    "active_run_count",
    "recent_run_summary",
    "audit_health",
)
_RUN_FIELDS = (
    "run_id",
    "event_id",
    "workflow_id",
    "workflow_revision",
    "workflow_name_snapshot",
    "started_at",
    "finished_at",
    "status",
    "duration_ms",
    "step_count",
    "completed_count",
    "result_summary",
    "error",
    "announcement_status",
)


def bounded_result(data: dict[str, Any]) -> dict[str, Any]:
    """Crop values and rows, preserving a truthful, machine-readable envelope."""
    truncated = False

    def crop(value, depth=0):
        nonlocal truncated
        if depth > 8:
            truncated = True
            return "unknown"
        if isinstance(value, str) and len(value.encode("utf-8")) > 2048:
            truncated = True
            return value.encode("utf-8")[:2048].decode("utf-8", errors="ignore")
        if isinstance(value, dict):
            return {key: crop(item, depth + 1) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            if len(value) > 50:
                truncated = True
            return [crop(item, depth + 1) for item in value[:50]]
        return value

    result = crop(data)
    result["truncated"] = bool(result.get("truncated") or truncated)
    while len(json.dumps(result, ensure_ascii=False).encode()) > MAX_RESULT_BYTES:
        if result.get("items"):
            result["items"].pop()
            result["truncated"] = True
            if "next_before" in result:
                last = result["items"][-1] if result["items"] else {}
                result["next_before"] = last.get("run_id") or last.get("event_id")
        else:
            return {
                "status": "unknown",
                "reason": "result_too_large",
                "truncated": True,
            }
    return result


def _read_native_agent_config(path: Path) -> tuple[str, str]:
    """Read the small HA-local sidecar control config without logging secrets."""
    try:
        info = path.stat()
        if stat.S_IMODE(info.st_mode) & 0o077:
            return "", ""
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    url = payload.get("url")
    token = payload.get("token")
    if not isinstance(url, str) or not isinstance(token, str):
        return "", ""
    return url.strip(), token.strip()


async def _async_native_agent_settings(hass) -> tuple[str, str]:
    """Resolve private workflow sidecar settings; environment remains authoritative."""
    url = os.environ.get("TIVOO_WORKFLOW_AGENT_URL", "").strip()
    token = os.environ.get("TIVOO_WORKFLOW_AGENT_TOKEN", "").strip()
    if url and token:
        return url, token
    path = Path(hass.config.path("tivoo_workflow_agent.json"))
    return await hass.async_add_executor_job(_read_native_agent_config, path)


@dataclass(frozen=True)
class AuthoritativeSpeechFacts:
    data: dict[str, Any]
    speech: str


@dataclass(frozen=True)
class PlanningStartResult:
    status: str
    draft_id: str
    task_session_id: str
    request_id: str


class WorkflowOrchestrator:
    """Resolve the current global authority for every call, including unload."""

    def __init__(self, hass, *, native_client=None, drafts=None) -> None:
        self._hass = hass
        self._native_client = native_client
        self._native_drafts = drafts
        self._planner_tasks: set[asyncio.Task] = set()
        self._planner_requests: dict[tuple[str, str], asyncio.Task] = {}

    @classmethod
    async def async_from_hass(cls, hass):
        """Build the HA-native boundary only when the internal sidecar is configured."""
        existing = hass.data.get(_NATIVE_ORCHESTRATOR_DATA)
        if isinstance(existing, cls):
            return existing
        base_url, token = await _async_native_agent_settings(hass)
        if not base_url or not token:
            return cls(hass)

        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        from .drafts import DraftStore
        from .native_client import WorkflowAgentClient

        drafts = DraftStore(hass)
        await drafts.async_recover()
        orchestrator = cls(
            hass,
            native_client=WorkflowAgentClient(
                async_get_clientsession(hass), base_url, token
            ),
            drafts=drafts,
        )
        hass.data[_NATIVE_ORCHESTRATOR_DATA] = orchestrator
        return orchestrator

    async def async_close(self) -> None:
        """Cancel non-critical planner tasks owned by this orchestrator instance."""
        tasks = tuple(self._planner_tasks)
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._planner_tasks.clear()
        self._planner_requests.clear()
        if self._hass.data.get(_NATIVE_ORCHESTRATOR_DATA) is self:
            self._hass.data.pop(_NATIVE_ORCHESTRATOR_DATA, None)

    def _require_native(self) -> None:
        from .native_client import NativeWorkflowError

        if self._native_client is None or self._native_drafts is None:
            raise NativeWorkflowError("unavailable")

    @staticmethod
    def _unavailable_speech() -> AuthoritativeSpeechFacts:
        return AuthoritativeSpeechFacts(
            {"status": "unavailable", "reason": "workflow_agent_unavailable"},
            "工作流管理暂不可用。",
        )

    @staticmethod
    def _native_query(text: str) -> str | None:
        quoted = re.search(r'[“「"]([^”」"]{1,300})[”」"]', text)
        if quoted:
            return quoted.group(1).strip()
        named = re.search(
            r"(?:把|将)?\s*([^，。？！]{1,200}?)\s*(?:工作流|自动化|自动任务)",
            text.strip(),
        )
        if named:
            value = named.group(1).strip()
            value = re.sub(
                r"^(?:请|帮我|现在|立即|马上|手动)?\s*"
                r"(?:启用|开启|停用|禁用|运行|执行|删除|查询|查看|修改|调整)?\s*",
                "",
                value,
            ).strip()
            return value or None
        value = re.sub(
            r"^(?:请|帮我|现在|立即|马上|手动|把|将)*\s*"
            r"(?:启用|开启|停用|禁用|运行|执行|删除|查询|查看|修改|调整)?\s*",
            "",
            text.strip(),
        )
        return value or None

    async def _resolve_native_target(
        self, text: str
    ) -> tuple[dict[str, Any] | None, AuthoritativeSpeechFacts | None]:
        self._require_native()
        rows = await self._native_client.async_list()
        query = self._native_query(text)
        if query is None:
            matches = rows if len(rows) == 1 else []
        else:
            folded = query.casefold()
            exact = [
                row
                for row in rows
                if str(row.get("alias", "")).casefold() == folded
                or str(row.get("entity_id", "")).casefold() == folded
            ]
            matches = exact or [
                row
                for row in rows
                if folded in str(row.get("alias", "")).casefold()
                or folded in str(row.get("entity_id", "")).casefold()
            ]
        if len(matches) == 1:
            return matches[0], None
        if not matches:
            return None, AuthoritativeSpeechFacts(
                {"status": "not_found"}, "没有找到对应的 Tivoo 自动化。"
            )
        names = [str(row.get("alias") or row.get("entity_id")) for row in matches[:5]]
        return None, AuthoritativeSpeechFacts(
            {"status": "selection_required", "items": matches[:5]},
            "找到多个候选，请明确名称：" + "；".join(names) + "。",
        )

    async def _stage_native_target_selection(
        self,
        matches: list[dict[str, Any]],
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str | None,
        action: str,
        text: str,
        reason: str | None = None,
    ) -> AuthoritativeSpeechFacts:
        """Persist one bounded deterministic target choice in the existing DraftStore."""
        from .interaction import NativeProposalResolver

        aliases = {
            str(row["entity_id"]): str(row.get("alias") or row["entity_id"])
            for row in matches[:5]
            if isinstance(row.get("entity_id"), str)
        }
        candidate = {
            "ambiguities": [
                f"{aliases[str(row['entity_id'])]}: {row['entity_id']}"
                for row in matches[:5]
                if str(row.get("entity_id") or "") in aliases
            ],
            "_target_selection": {
                "action": action,
                "text": text,
                "reason": reason,
                "aliases": aliases,
            },
        }
        pending = NativeProposalResolver(
            self._native_client, candidate, clock=self._native_drafts._clock
        ).selection()
        if pending is None:
            return AuthoritativeSpeechFacts(
                {"status": "not_found"}, "没有找到可选择的 Tivoo 自动化。"
            )
        draft = await self._native_drafts.async_create(
            request_id=request_id,
            operation="read",
            input_data={
                "kind": "native_target_selection",
                "action": action,
                "text": text,
                "reason": reason,
            },
            origin_endpoint_id=endpoint_id,
            source_turn_id=source_turn_id,
        )
        draft = await self._native_drafts.async_update(
            draft.draft_id,
            expected_revision=draft.interaction_revision,
            status="awaiting_user",
            current_candidate=candidate,
            pending_selection=pending,
        )
        names = [
            aliases.get(str(row.get("entity_id")), str(row.get("entity_id")))
            for row in matches[:5]
        ]
        return AuthoritativeSpeechFacts(
            {
                "status": "selection_required",
                "draft_id": draft.draft_id,
                "items": matches[:5],
            },
            "找到多个候选，请选择：" + "；".join(
                f"第{i}个 {name}" for i, name in enumerate(names, 1)
            ) + "。",
        )

    async def _consume_native_target_selection(
        self,
        draft,
        presentation_id: str,
        *,
        endpoint_id: str,
    ) -> tuple[str, str, dict[str, Any]]:
        """Consume one direct-target choice and immediately retire its selection Draft."""
        from .interaction import NativeProposalResolver, _error

        candidate = draft.current_candidate
        if not isinstance(candidate, dict):
            raise _error("no_pending_interaction")
        meta = candidate.get("_target_selection")
        if not isinstance(meta, dict) or draft.pending_selection is None:
            raise _error("no_pending_interaction")
        selected = await self._native_drafts.async_select(
            draft.draft_id,
            presentation_id,
            selection_id=draft.pending_selection.selection_id,
            endpoint_id=endpoint_id,
            resolver=NativeProposalResolver(
                self._native_client,
                candidate,
                clock=self._native_drafts._clock,
            ),
        )
        await self._native_drafts.async_discard(draft.draft_id)
        aliases = meta.get("aliases")
        alias = (
            aliases.get(selected.stable_ref, selected.stable_ref)
            if isinstance(aliases, dict)
            else selected.stable_ref
        )
        return selected.stable_ref, str(alias), meta

    async def _async_read_native_target(
        self, text: str, target: dict[str, Any]
    ) -> AuthoritativeSpeechFacts:
        entity_id = str(target["entity_id"])
        alias = str(target.get("alias") or entity_id)
        if re.search(r"运行记录|最近.*(?:完成|运行)|trace|recent", text, re.IGNORECASE):
            rows = await self._native_client.async_traces(entity_id, limit=10)
            if not rows:
                return AuthoritativeSpeechFacts(
                    {"status": "ok", "items": [], "entity_id": entity_id},
                    "这个自动化还没有可用的运行记录。",
                )
            latest = rows[0]
            state = latest.get("state") or "unknown"
            return AuthoritativeSpeechFacts(
                {"status": "ok", "items": rows, "entity_id": entity_id},
                f"{alias}最近一次运行状态是{state}。",
            )
        detail = await self._native_client.async_get(entity_id)
        enabled = detail.get("enabled")
        state = "已启用" if enabled is True else "已停用" if enabled is False else "状态未知"
        return AuthoritativeSpeechFacts(
            {"status": "ok", "item": detail},
            f"{alias}：{state}。",
        )

    async def _async_manage_native_target(
        self,
        text: str,
        target: dict[str, Any],
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
    ) -> AuthoritativeSpeechFacts:
        entity_id = str(target["entity_id"])
        alias = str(target.get("alias") or entity_id)
        if re.search(r"删除|delete", text, re.IGNORECASE):
            detail = await self._native_client.async_get(entity_id)
            config_hash = detail.get("config_hash")
            if not isinstance(config_hash, str) or not config_hash:
                return AuthoritativeSpeechFacts(
                    {"status": "unknown", "reason": "missing_config_hash"},
                    "当前无法确认这个自动化的版本，未执行删除。",
                )
            proposal = {
                "proposal_id": str(uuid4()),
                "request_id": request_id,
                "operation": "delete",
                "target_entity_id": entity_id,
                "source_config_hash": config_hash,
                "automation_config": None,
                "summary": f"删除自动化“{alias}”",
                "ambiguities": [],
                "warnings": [],
                "requires_confirmation": True,
            }
            staged = await self._native_drafts.async_create(
                request_id=request_id,
                operation="delete",
                input_data={"text": text, "context": {"request_id": request_id}},
                base_workflow_id=entity_id,
                origin_endpoint_id=endpoint_id,
                source_turn_id=source_turn_id,
            )
            staged = await self._native_drafts.async_stage_proposal(
                staged.draft_id,
                proposal,
                expected_revision=staged.interaction_revision,
            )
            return AuthoritativeSpeechFacts(
                {
                    "status": "confirmation_required",
                    "draft_id": staged.draft_id,
                    "entity_id": entity_id,
                },
                f"准备删除“{alias}”。请确认。",
            )
        if re.search(r"停用|禁用|disable", text, re.IGNORECASE):
            detail = await self._native_client.async_set_enabled(entity_id, False)
            return AuthoritativeSpeechFacts(
                {"status": "ok", "operation": "disable", "item": detail},
                f"已停用“{alias}”。",
            )
        if re.search(r"启用|开启|enable", text, re.IGNORECASE):
            detail = await self._native_client.async_set_enabled(entity_id, True)
            return AuthoritativeSpeechFacts(
                {"status": "ok", "operation": "enable", "item": detail},
                f"已启用“{alias}”。",
            )
        if re.search(r"运行|执行|run", text, re.IGNORECASE):
            result = await self._native_client.async_run(entity_id)
            return AuthoritativeSpeechFacts(
                {"status": "ok", "operation": "run", "result": result},
                f"已请求运行“{alias}”。",
            )
        return AuthoritativeSpeechFacts(
            {"status": "unknown", "reason": "unsupported_manage_operation"},
            "请明确要启用、停用、运行或删除哪个工作流。",
        )

    async def async_start_voice_plan(
        self,
        text: str,
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
        reason: str,
    ) -> PlanningStartResult | AuthoritativeSpeechFacts:
        """Start one create/revise planner request without awaiting the provider."""
        try:
            self._require_native()
            if reason == "draft_revise":
                draft = await self._native_drafts.async_foreground(endpoint_id)
                if draft is None:
                    return AuthoritativeSpeechFacts(
                        {"status": "not_found"}, "没有可修改的当前工作流草稿。"
                    )
                return await self.revise_workflow_plan(
                    draft.draft_id,
                    text,
                    endpoint_id=endpoint_id,
                    request_id=request_id,
                    source_turn_id=source_turn_id,
                )
            target_entity_id = None
            entity_query = None
            if reason == "workflow_revise":
                target, facts = await self._resolve_native_target(text)
                if facts is not None:
                    if facts.data.get("status") == "selection_required":
                        return await self._stage_native_target_selection(
                            list(facts.data.get("items") or []),
                            endpoint_id=endpoint_id,
                            request_id=request_id,
                            source_turn_id=source_turn_id,
                            action="workflow_revise",
                            text=text,
                            reason=reason,
                        )
                    return facts
                target_entity_id = target["entity_id"]
                entity_query = str(target.get("alias") or target_entity_id)
            return await self.start_workflow_plan(
                text,
                endpoint_id=endpoint_id,
                request_id=request_id,
                source_turn_id=source_turn_id,
                target_entity_id=target_entity_id,
                entity_query=entity_query,
            )
        except Exception as exc:
            from .native_client import NativeWorkflowError

            if isinstance(exc, NativeWorkflowError):
                return self._unavailable_speech()
            raise

    async def async_wait_for_plan(self, draft_id: str, request_id: str):
        """Join only the matching background request, then re-read current Draft."""
        key = (draft_id, request_id)
        task = self._planner_requests.get(key)
        outcome = None
        try:
            if task is not None:
                outcome = await asyncio.shield(task)
            if self._native_drafts is None:
                return None
            draft = await self._native_drafts.async_get(draft_id)
            if draft is None or draft.status in {"discarded", "committed"}:
                return None
            if outcome == "failed":
                return draft if draft.status == "failed" else None
            if draft.planning_request_id != request_id:
                return None
            return draft
        finally:
            if self._planner_requests.get(key) is task:
                self._planner_requests.pop(key, None)

    @staticmethod
    def _plan_context(
        request_id: str,
        *,
        target_entity_id: str | None = None,
        entity_query: str | None = None,
    ) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "operation": "update" if target_entity_id else "create",
            "target_entity_id": target_entity_id,
            "entity_query": entity_query,
        }

    async def _prepare_new_native_plan(
        self,
        text: str,
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
        target_entity_id: str | None = None,
        entity_query: str | None = None,
    ):
        self._require_native()
        context = self._plan_context(
            request_id,
            target_entity_id=target_entity_id,
            entity_query=entity_query,
        )
        draft = await self._native_drafts.async_create(
            request_id=request_id,
            operation=context["operation"],
            input_data={"text": text, "context": context},
            base_workflow_id=target_entity_id,
            origin_endpoint_id=endpoint_id,
            source_turn_id=source_turn_id,
        )
        # A retried transport must not call the model again or revive a terminal Draft.
        if draft.current_candidate is not None or draft.status != "editing":
            return draft, context, False
        draft = await self._native_drafts.async_update(
            draft.draft_id,
            status="validating",
            current_candidate=None,
            pending_selection=None,
            pending_confirmation=None,
            native_plan_input={"text": text, "context": context},
            planning_request_id=request_id,
            planner_ms=None,
            expected_revision=draft.interaction_revision,
        )
        return draft, context, True

    async def async_plan_native(
        self,
        text: str,
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
        target_entity_id: str | None = None,
        entity_query: str | None = None,
    ):
        """Compatibility seam for direct callers that intentionally await planning."""
        draft, context, should_plan = await self._prepare_new_native_plan(
            text,
            endpoint_id=endpoint_id,
            request_id=request_id,
            source_turn_id=source_turn_id,
            target_entity_id=target_entity_id,
            entity_query=entity_query,
        )
        if not should_plan:
            return draft
        result = await self._async_plan_into_native_draft(draft, context)
        return result if result is not None else await self._native_drafts.async_get(draft.draft_id)

    async def start_workflow_plan(
        self,
        text: str,
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
        target_entity_id: str | None = None,
        entity_query: str | None = None,
    ) -> PlanningStartResult:
        """Persist the in-flight Draft and return before the planner finishes."""
        draft, context, should_plan = await self._prepare_new_native_plan(
            text,
            endpoint_id=endpoint_id,
            request_id=request_id,
            source_turn_id=source_turn_id,
            target_entity_id=target_entity_id,
            entity_query=entity_query,
        )
        if should_plan:
            self._schedule_planner(draft, context)
        return PlanningStartResult(
            status="planning_started" if draft.status == "validating" else draft.status,
            draft_id=draft.draft_id,
            task_session_id=draft.task_session_id,
            request_id=request_id,
        )

    async def revise_workflow_plan(
        self,
        draft_id: str,
        text: str,
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
    ) -> PlanningStartResult:
        """Supersede one active Draft planning request without creating a second job."""
        from .interaction import _error

        self._require_native()
        draft = await self._native_drafts.async_get(draft_id)
        if draft is None:
            raise _error("not_found")
        if draft.status not in {"editing", "validating", "awaiting_user", "ready"}:
            raise _error("invalid_state")
        if (
            draft.origin_endpoint_id != endpoint_id
            or self._native_drafts.foreground.get(endpoint_id) != draft.task_session_id
        ):
            raise _error("no_foreground")
        if draft.planning_request_id == request_id and draft.status == "validating":
            return PlanningStartResult(
                "planning_started",
                draft.draft_id,
                draft.task_session_id,
                request_id,
            )
        saved = draft.native_plan_input
        if not isinstance(saved, dict) or not isinstance(saved.get("context"), dict):
            raise _error("invalid_state")
        context = {**saved["context"], "request_id": request_id}
        draft = await self._native_drafts.async_update(
            draft.draft_id,
            expected_revision=draft.interaction_revision,
            status="validating",
            current_candidate=None,
            pending_selection=None,
            pending_confirmation=None,
            native_plan_input={"text": text, "context": context},
            planning_request_id=request_id,
            planner_ms=None,
        )
        self._schedule_planner(draft, context)
        return PlanningStartResult(
            "planning_started",
            draft.draft_id,
            draft.task_session_id,
            request_id,
        )

    def _schedule_planner(self, draft, context: dict[str, Any]) -> None:
        task = self._hass.async_create_task(
            self._async_background_plan(draft, context),
            f"Tivoo workflow planner {draft.draft_id}",
        )
        self._planner_tasks.add(task)
        self._planner_requests[(draft.draft_id, context["request_id"])] = task
        task.add_done_callback(self._planner_tasks.discard)

    async def _async_background_plan(self, draft, context: dict[str, Any]) -> str:
        try:
            result = await self._async_plan_into_native_draft(draft, context)
            return "completed" if result is not None else "stale"
        except Exception:  # noqa: BLE001 - persisted failure must not leak to voice
            # Current-request failures are persisted on the Draft. Background
            # planner exceptions must not escape into the voice/conversation task.
            return "failed"

    async def _async_plan_into_native_draft(self, draft, context):
        from .native_client import NativeWorkflowError

        started = perf_counter()
        try:
            proposal = await self._native_client.async_plan(
                draft.native_plan_input["text"], context
            )
            if (
                proposal["request_id"] != context["request_id"]
                or proposal["operation"] != context["operation"]
                or proposal.get("target_entity_id") != context["target_entity_id"]
            ):
                raise NativeWorkflowError("invalid_proposal")
            planner_ms = (perf_counter() - started) * 1000
            try:
                return await self._native_drafts.async_stage_proposal(
                    draft.draft_id,
                    proposal,
                    expected_revision=draft.interaction_revision,
                    expected_request_id=context["request_id"],
                    planner_ms=planner_ms,
                )
            except WorkflowCommandError as exc:
                if exc.code in {"stale_interaction", "invalid_state", "not_found"}:
                    return None
                raise
        except WorkflowCommandError:
            raise
        except Exception:
            try:
                await self._native_drafts.async_update(
                    draft.draft_id,
                    status="failed",
                    planner_ms=(perf_counter() - started) * 1000,
                    expected_revision=draft.interaction_revision,
                    expected_planning_request_id=context["request_id"],
                )
            except WorkflowCommandError as exc:
                if exc.code in {"stale_interaction", "invalid_state", "not_found"}:
                    return None
                raise
            raise

    async def async_notice_current(self, draft_id: str, request_id: str):
        """Return the still-current result eligible for one deferred voice notice."""
        if self._native_drafts is None:
            return None
        draft = await self._native_drafts.async_get(draft_id)
        if (
            draft is None
            or draft.planning_request_id != request_id
            or draft.status in {"discarded", "committed"}
        ):
            return None
        return draft

    @staticmethod
    def plan_result_speech(draft) -> str | None:
        """Render only bounded factual Planner output; never hidden tool/reasoning text."""
        if draft is None:
            return None
        if draft.status == "failed":
            return "工作流规划失败，请稍后再试。"
        proposal = draft.current_candidate
        if not isinstance(proposal, dict):
            return None
        ambiguities = proposal.get("ambiguities")
        if draft.pending_selection is not None and isinstance(ambiguities, list):
            choices = [str(value) for value in ambiguities[:5] if str(value).strip()]
            if choices:
                return "需要你选择：" + "；".join(choices) + "。"
        if isinstance(ambiguities, list) and ambiguities and draft.pending_confirmation is None:
            return "还需要确认：" + str(ambiguities[0]) + "。"
        summary = proposal.get("summary")
        if isinstance(summary, str) and summary.strip() and draft.pending_confirmation is not None:
            return f"规划好了：{summary.strip()}。请确认。"
        return None

    @staticmethod
    def _native_list_speech(rows: list[dict[str, Any]]) -> str:
        if not rows:
            return "没有找到 Tivoo 自动化。"
        summaries = [
            f"{row.get('alias') or row.get('entity_id')}："
            f"{'已启用' if row.get('enabled') is True else '已停用' if row.get('enabled') is False else '状态未知'}"
            for row in rows[:10]
        ]
        prefix = f"你有{len(rows)}个 Tivoo 自动化：" if len(rows) > 1 else "你有一个 Tivoo 自动化："
        suffix = "；仅展示部分结果" if len(rows) > 10 else ""
        return prefix + "；".join(summaries) + suffix + "。"

    async def async_handle_native_read(
        self,
        text: str,
        *,
        endpoint_id: str,
        request_id: str | None = None,
        source_turn_id: str | None = None,
    ) -> AuthoritativeSpeechFacts:
        """Read authoritative HA-native workflow facts without invoking Planner."""
        try:
            self._require_native()
            if re.search(r"有哪些|列出|所有|\blist\b", text, re.IGNORECASE):
                rows = await self._native_client.async_list()
                return AuthoritativeSpeechFacts(
                    {"status": "ok", "items": rows}, self._native_list_speech(rows)
                )
            target, facts = await self._resolve_native_target(text)
            if facts is not None:
                if facts.data.get("status") == "selection_required":
                    return await self._stage_native_target_selection(
                        list(facts.data.get("items") or []),
                        endpoint_id=endpoint_id,
                        request_id=request_id or str(uuid4()),
                        source_turn_id=source_turn_id,
                        action="read",
                        text=text,
                    )
                return facts
            return await self._async_read_native_target(text, target)
        except Exception as exc:
            from .native_client import NativeWorkflowError

            if isinstance(exc, NativeWorkflowError):
                return self._unavailable_speech()
            raise

    @staticmethod
    def _selection_index(text: str) -> str | None:
        match = re.search(r"第\s*(\d+)\s*个", text)
        if match:
            return match.group(1)
        values = {
            "第一个": "1",
            "第二个": "2",
            "第三个": "3",
            "第四个": "4",
            "第五个": "5",
        }
        return next((value for key, value in values.items() if key in text), None)

    async def _prepare_native_selection(
        self,
        draft_id: str,
        presentation_id: str,
        *,
        selection_id: str,
        endpoint_id: str,
        request_id: str,
    ):
        from .interaction import NativeProposalResolver, _error

        self._require_native()
        draft = await self._native_drafts.async_get(draft_id)
        if (
            draft is None
            or draft.current_candidate is None
            or draft.native_plan_input is None
        ):
            raise _error("no_pending_interaction")
        selected = await self._native_drafts.async_select(
            draft_id,
            presentation_id,
            selection_id=selection_id,
            endpoint_id=endpoint_id,
            resolver=NativeProposalResolver(
                self._native_client,
                draft.current_candidate,
                clock=self._native_drafts._clock,
            ),
        )
        context = {
            **draft.native_plan_input["context"],
            "request_id": request_id,
            "selected_entity_id": selected.stable_ref,
        }
        context["entity_query"] = context.get("entity_query") or selected.stable_ref
        updated = await self._native_drafts.async_update(
            draft_id,
            expected_revision=draft.interaction_revision + 1,
            status="validating",
            native_plan_input={
                "text": draft.native_plan_input["text"],
                "context": context,
            },
            planning_request_id=request_id,
            planner_ms=None,
        )
        return updated, context

    async def start_native_selection(
        self,
        draft_id: str,
        presentation_id: str,
        *,
        selection_id: str,
        endpoint_id: str,
        request_id: str,
    ) -> PlanningStartResult:
        draft, context = await self._prepare_native_selection(
            draft_id,
            presentation_id,
            selection_id=selection_id,
            endpoint_id=endpoint_id,
            request_id=request_id,
        )
        self._schedule_planner(draft, context)
        return PlanningStartResult(
            "planning_started",
            draft.draft_id,
            draft.task_session_id,
            request_id,
        )

    async def async_handle_native_manage(
        self,
        text: str,
        *,
        endpoint_id: str,
        request_id: str,
        source_turn_id: str,
    ) -> AuthoritativeSpeechFacts | PlanningStartResult:
        """Perform deterministic HA-native management or consume Draft interaction."""
        try:
            self._require_native()
            draft = await self._native_drafts.async_foreground(endpoint_id)
            stripped = text.strip()
            if draft is not None:
                cancel_draft = re.fullmatch(
                    r"(?:取消|不要了|算了)(?:(?:刚才|刚刚)?(?:那个|这个)?"
                    r"(?:任务|工作流|自动化))?(?:吧)?",
                    stripped,
                )
                if cancel_draft:
                    await self._native_drafts.async_discard(draft.draft_id)
                    return AuthoritativeSpeechFacts(
                        {"status": "discarded", "draft_id": draft.draft_id},
                        "已取消这个工作流草稿。",
                    )
                if re.search(
                    r"(?:刚才|刚刚|这个|那个).*(?:怎么样|状态|完成|好了|结果)",
                    stripped,
                ):
                    proposal = draft.current_candidate or {}
                    summary = proposal.get("summary") if isinstance(proposal, dict) else None
                    status = draft.status
                    if isinstance(summary, str) and summary.strip():
                        speech = f"当前工作流草稿状态是{status}：{summary.strip()}。"
                    else:
                        speech = f"当前工作流草稿状态是{status}。"
                    return AuthoritativeSpeechFacts(
                        {
                            "status": status,
                            "draft_id": draft.draft_id,
                            "planner_ms": draft.planner_ms,
                        },
                        speech,
                    )
            if draft is not None and re.fullmatch(
                r"(?:确认|确定|是的|对|就这样)(?:吧)?", stripped
            ):
                if draft.pending_confirmation is None:
                    return AuthoritativeSpeechFacts(
                        {"status": "selection_required", "draft_id": draft.draft_id},
                        "当前还需要先完成选择，暂时不能确认。",
                    )
                result = await self.async_confirm_native(
                    draft.draft_id,
                    draft.pending_confirmation.confirmation_id,
                    endpoint_id=endpoint_id,
                )
                status = result.get("status")
                return AuthoritativeSpeechFacts(
                    {
                        "status": status or "unknown",
                        "operation": "confirm",
                        "commit_ms": result.get("commit_ms"),
                    },
                    "工作流已保存。" if status == "succeeded" else "工作流保存失败。",
                )
            if draft is not None and draft.pending_selection is not None:
                presentation_id = self._selection_index(stripped)
                if presentation_id is not None:
                    candidate = draft.current_candidate
                    target_meta = (
                        candidate.get("_target_selection")
                        if isinstance(candidate, dict)
                        else None
                    )
                    if isinstance(target_meta, dict):
                        entity_id, alias, meta = await self._consume_native_target_selection(
                            draft,
                            presentation_id,
                            endpoint_id=endpoint_id,
                        )
                        target = {"entity_id": entity_id, "alias": alias}
                        action = meta.get("action")
                        original_text = str(meta.get("text") or text)
                        if action == "read":
                            return await self._async_read_native_target(
                                original_text, target
                            )
                        if action == "workflow_revise":
                            return await self.start_workflow_plan(
                                original_text,
                                endpoint_id=endpoint_id,
                                request_id=request_id,
                                source_turn_id=source_turn_id,
                                target_entity_id=entity_id,
                                entity_query=alias,
                            )
                        return await self._async_manage_native_target(
                            original_text,
                            target,
                            endpoint_id=endpoint_id,
                            request_id=request_id,
                            source_turn_id=source_turn_id,
                        )
                    return await self.start_native_selection(
                        draft.draft_id,
                        presentation_id,
                        selection_id=draft.pending_selection.selection_id,
                        endpoint_id=endpoint_id,
                        request_id=request_id,
                    )

            target, facts = await self._resolve_native_target(text)
            if facts is not None:
                if facts.data.get("status") == "selection_required":
                    return await self._stage_native_target_selection(
                        list(facts.data.get("items") or []),
                        endpoint_id=endpoint_id,
                        request_id=request_id,
                        source_turn_id=source_turn_id,
                        action="manage",
                        text=text,
                    )
                return facts
            return await self._async_manage_native_target(
                text,
                target,
                endpoint_id=endpoint_id,
                request_id=request_id,
                source_turn_id=source_turn_id,
            )
        except Exception as exc:
            from .native_client import NativeWorkflowError

            if isinstance(exc, NativeWorkflowError):
                return self._unavailable_speech()
            raise

    async def async_select_native(
        self,
        draft_id: str,
        presentation_id: str,
        *,
        selection_id: str,
        endpoint_id: str,
    ):
        draft = await self._native_drafts.async_get(draft_id)
        request_id = (
            draft.native_plan_input["context"]["request_id"]
            if draft is not None and draft.native_plan_input is not None
            else str(uuid4())
        )
        updated, context = await self._prepare_native_selection(
            draft_id,
            presentation_id,
            selection_id=selection_id,
            endpoint_id=endpoint_id,
            request_id=request_id,
        )
        return await self._async_plan_into_native_draft(updated, context)

    async def async_confirm_native(
        self, draft_id: str, confirmation_id: str, *, endpoint_id: str
    ):
        from .interaction import NativeProposalResolver, _error

        if self._native_client is None or self._native_drafts is None:
            raise _error("unavailable")
        draft = await self._native_drafts.async_get(draft_id)
        if draft is None or draft.current_candidate is None:
            raise _error("no_pending_interaction")
        # Detached snapshot is exactly what the token digest covers. No model call.
        proposal = draft.current_candidate
        await self._native_drafts.async_confirm(
            draft_id,
            confirmation_id,
            endpoint_id=endpoint_id,
            resolver=NativeProposalResolver(
                self._native_client, proposal, clock=self._native_drafts._clock
            ),
        )
        commit_started = perf_counter()
        result = await self._native_client.async_commit(proposal)
        result = {**result, "commit_ms": (perf_counter() - commit_started) * 1000}
        if result.get("status") == "succeeded":
            await self._native_drafts.async_update(draft_id, status="committed")
        return result

    @property
    def runtime(self):
        runtime = self._hass.data.get(WORKFLOW_RUNTIME_DATA)
        return runtime if runtime and runtime.status == "loaded" else None

    async def endpoint_state(self, endpoint_id: str) -> dict[str, Any]:
        runtime = None
        drafts = self._native_drafts
        if drafts is None:
            runtime = self.runtime
            drafts = getattr(runtime, "drafts", None)
        if drafts is None:
            return {}
        try:
            draft = await drafts.async_foreground(endpoint_id)
        except Exception:  # noqa: BLE001 - fail closed before local side effects
            return {"pending_interaction": "unavailable"}
        if runtime is not None and self.runtime is not runtime:
            return {"pending_interaction": "unavailable"}
        if draft is None:
            return {}
        pending = (
            "selection"
            if draft.pending_selection
            else "confirmation"
            if draft.pending_confirmation
            else "awaiting_user"
            if draft.status == "awaiting_user"
            else None
        )
        return {"pending_interaction": pending, "active_task_state": draft.status}

    def create_request(
        self,
        text: str,
        *,
        endpoint_id: str | None,
        source_turn_id: str,
        route: str,
        reason: str = "",
    ) -> dict[str, Any]:
        # A request placeholder is not a persisted Draft or accepted cloud job.
        return {
            "request_id": str(uuid4()),
            "route": route,
            "origin_endpoint_id": endpoint_id,
            "source_turn_id": source_turn_id,
            "original_user_text": text,
            "request_reason": reason,
            "status": "unavailable",
            "reason": "reasoner_not_connected",
        }

    async def async_read(
        self, operation: str, args: dict[str, Any], *, endpoint_id: str | None = None
    ) -> dict[str, Any]:
        runtime = self.runtime
        reads = getattr(runtime, "read_service", None)
        if reads is None:
            return {"status": "unavailable", "reason": "read_service_unavailable"}
        try:
            if operation == "workflow_list":
                rows = await reads.async_list(**args)
                data = {"status": "ok", "items": [self._summary(row) for row in rows]}
            elif operation == "workflow_search":
                rows = await reads.async_search(args["query"], limit=10)
                multiple = len(rows) > 1
                limit = args.get("limit", 10)
                data = {
                    "status": "ok",
                    "selection_required": multiple,
                    "truncated": len(rows) >= 10 or len(rows) > limit,
                    "items": [
                        {
                            "presentation_id": str(index + 1),
                            "display_summary": {
                                "name": row["name"],
                                "runtime_status": row["runtime_status"],
                            },
                        }
                        for index, row in enumerate(rows[:limit])
                    ]
                    if multiple
                    else [self._summary(row) for row in rows],
                }
            elif operation == "workflow_get":
                row = await reads.async_get(**args)
                definition = row["definition"]
                data = {
                    "status": "ok",
                    "item": self._summary(
                        {
                            **definition,
                            **{
                                key: value
                                for key, value in row.items()
                                if key != "definition"
                            },
                        }
                    ),
                }
            elif operation in {"workflow_recent_runs", "workflow_run_get"}:
                journal = getattr(runtime, "run_journal", None)
                if journal is None:
                    return {
                        "status": "unavailable",
                        "reason": "run_journal_unavailable",
                    }
                if operation == "workflow_recent_runs":
                    filters = {
                        key: args[key]
                        for key in ("workflow_id", "status")
                        if key in args
                    }
                    rows = await journal.async_recent_runs(
                        filters, limit=args.get("limit", 20), before=args.get("before")
                    )
                    data = {
                        "status": "ok",
                        "items": [self._run(row) for row in rows],
                        "next_before": (rows[-1].run_id or rows[-1].event_id)
                        if rows
                        else None,
                    }
                else:
                    detail = await journal.async_run_detail(args["run_id"])
                    data = (
                        {
                            "status": "ok",
                            "item": self._run(detail.summary),
                            "items": [
                                {
                                    "step_id": event.step_id,
                                    "event_type": event.event_type,
                                    **{
                                        key: event.payload[key]
                                        for key in ("status", "result_summary", "error")
                                        if key in event.payload
                                    },
                                }
                                for event in detail.events
                                if event.step_id is not None
                            ],
                            "truncated": detail.truncated,
                        }
                        if detail
                        else {"status": "not_found"}
                    )
                if getattr(journal, "audit_health", "unknown") != "healthy":
                    return {"status": "unavailable", "reason": "journal_audit_degraded"}
            elif operation == "workflow_recent_voice_links":
                data = await self._recent_reference(endpoint_id)
                if "items" in data:
                    data["truncated"] = len(data["items"]) > args.get("limit", 10)
                    data["items"] = data["items"][: args.get("limit", 10)]
            else:
                return {"status": "invalid_request"}
        except WorkflowCommandError as err:
            return {"status": err.code}
        except (ValueError, TypeError):
            return {"status": "invalid_request"}
        except Exception:  # noqa: BLE001 - preserve read failure as unavailable
            return {"status": "unavailable", "reason": "authority_read_failed"}
        if self.runtime is not runtime:
            return {"status": "unavailable", "reason": "runtime_changed"}
        return bounded_result(data)

    async def _recent_reference(self, endpoint_id):
        runtime = self.runtime
        links = getattr(runtime, "interaction_links", None)
        if links is None or endpoint_id is None:
            return {"status": "unavailable", "reason": "interaction_links_unavailable"}
        resolved = await links.resolve_recent(endpoint_id, "最近")
        if self.runtime is not runtime:
            return {"status": "unavailable", "reason": "runtime_changed"}
        if links.degraded:
            return {"status": "unavailable", "reason": "interaction_links_degraded"}
        if isinstance(resolved, str) and resolved == "no_match":
            return {"status": "not_found"}
        if isinstance(resolved, PendingSelectionV1):
            return {
                "status": "ok",
                "selection_required": True,
                "items": resolved.presentations(),
            }
        if isinstance(resolved, dict) and "definition" in resolved:
            return {
                "status": "ok",
                "item": self._summary(
                    {
                        **resolved["definition"],
                        **{
                            key: value
                            for key, value in resolved.items()
                            if key != "definition"
                        },
                    }
                ),
            }
        if hasattr(resolved, "summary"):
            return {"status": "ok", "item": self._run(resolved.summary)}
        return {"status": "unknown"}

    @staticmethod
    def _summary(row):
        result = {key: row.get(key) for key in _SUMMARY_FIELDS}
        recent = result["recent_run_summary"]
        result["recent_run_summary"] = (
            WorkflowOrchestrator._run(recent) if isinstance(recent, dict) else None
        )
        return result

    @staticmethod
    def _run(row):
        data = row if isinstance(row, dict) else asdict(row)
        return {key: data[key] for key in _RUN_FIELDS if key in data}

    async def async_handle_read(
        self, text: str, *, endpoint_id: str
    ) -> AuthoritativeSpeechFacts:
        if re.search(r"刚刚|刚才|just now", text, re.IGNORECASE):
            try:
                data = bounded_result(await self._recent_reference(endpoint_id))
            except Exception:  # noqa: BLE001 - never infer facts after IO failure
                data = {"status": "unavailable", "reason": "authority_read_failed"}
        elif re.search(r"运行记录|最近.*(完成|运行)|recent.*run", text, re.IGNORECASE):
            args = {}
            query = self._name_query(text)
            if query:
                candidates = await self.async_read(
                    "workflow_search", {"query": query}, endpoint_id=endpoint_id
                )
                if candidates.get("status") != "ok" or candidates.get(
                    "selection_required"
                ):
                    return AuthoritativeSpeechFacts(
                        candidates, self._speech(candidates)
                    )
                if not candidates.get("items"):
                    data = {"status": "not_found"}
                    return AuthoritativeSpeechFacts(data, self._speech(data))
                args["workflow_id"] = candidates["items"][0]["workflow_id"]
            data = await self.async_read(
                "workflow_recent_runs", args, endpoint_id=endpoint_id
            )
            if data.get("status") == "ok" and re.search(
                r"完成|completed|finished", text, re.IGNORECASE
            ):
                rows = data["items"]
                data["items"] = [row for row in rows if row["status"] != "running"]
                # A bounded page is positive evidence only, never proof that no
                # completed run exists earlier in the Journal.
                if not data["items"]:
                    data = {
                        "status": "unknown",
                        "reason": "no_completed_run_in_bounded_page",
                    }
                elif len(data["items"]) != len(rows):
                    data["truncated"] = True
        elif re.search(r"有哪些|列出|所有|\blist\b", text, re.IGNORECASE):
            data = await self.async_read("workflow_list", {}, endpoint_id=endpoint_id)
        else:
            query = self._name_query(text)
            data = (
                await self.async_read(
                    "workflow_search", {"query": query}, endpoint_id=endpoint_id
                )
                if query
                else {"status": "unknown", "reason": "explicit_workflow_name_required"}
            )
        # Qualification: Qwen tool-disable/verbatim unavailable. Use deterministic
        # local TTS through the existing satellite owner; never invoke Qwen here.
        return AuthoritativeSpeechFacts(data, self._speech(data))

    @staticmethod
    def _name_query(text):
        match = re.search(r'[“「"]([^”」"]{1,300})[”」"]', text)
        if match is None:
            match = re.search(
                r"(?:查询|查看|告诉我|请问|请)?\s*([^，。？！]{1,300}?)\s*工作流(?:的|运行|状态|下次|$)",
                text,
            )
        if match is None:
            return None
        query = match[1].strip()
        # Generic list/history subjects are not workflow names. Explicit quotes
        # above still let a user name a workflow containing these words.
        if text[match.start()] not in '“「"' and re.search(
            r"哪些|所有|有哪些|最近完成|列出", query
        ):
            return None
        return query

    @staticmethod
    def _speech(data):
        if data["status"] == "unavailable":
            return "当前无法读取这项工作流信息。"
        if data["status"] == "unknown":
            return "目前无法确定，请提供明确的工作流名称。"
        if data["status"] == "not_found":
            return "没有找到对应的工作流或运行记录。"
        rows = [data["item"]] if "item" in data else data.get("items", [])
        if not rows:
            return "没有找到对应的工作流或运行记录。"
        if data.get("selection_required"):
            return "找到多个候选，请明确名称：" + "；".join(
                row["display_summary"].get("name", "运行记录") for row in rows
            )
        labels = {
            "running": "运行中",
            "verified_success": "已验证成功",
            "accepted_unverified": "已受理但结果未验证",
            "partial": "部分完成",
            "failed": "失败",
            "cancelled": "已取消",
            "interrupted": "已中断",
            "missed": "已错过",
        }
        summaries = []
        for row in rows[:10]:
            name = row.get("name") or row.get("workflow_name_snapshot") or "运行记录"
            if "status" in row:
                summary = f"{name}：{labels.get(row['status'], '状态未知')}"
            else:
                summary = f"{name}：{'已启用' if row.get('enabled') else '已停用'}"
                recent = row.get("recent_run_summary")
                status = recent.get("status") if isinstance(recent, dict) else None
                summary += f"，最近运行{labels.get(status, '结果未知')}"
                summary += (
                    f"，下次运行时间{row['next_run_at']}"
                    if row.get("next_run_at")
                    else "，下次运行时间未知"
                )
            summaries.append(summary)
        if len(rows) > 10 or data.get("truncated"):
            summaries.append("仅展示部分结果")
        return "；".join(summaries) + "。"
