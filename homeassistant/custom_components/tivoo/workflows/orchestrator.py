"""B10 read/request boundary; no mutation, cloud execution or speech ownership."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any
from uuid import uuid4

from ..const import WORKFLOW_RUNTIME_DATA
from .command import WorkflowCommandError
from .interaction import PendingSelectionV1

MAX_RESULT_BYTES = 32 * 1024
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


@dataclass(frozen=True)
class AuthoritativeSpeechFacts:
    data: dict[str, Any]
    speech: str


class WorkflowOrchestrator:
    """Resolve the current global authority for every call, including unload."""

    def __init__(self, hass) -> None:
        self._hass = hass

    @property
    def runtime(self):
        runtime = self._hass.data.get(WORKFLOW_RUNTIME_DATA)
        return runtime if runtime and runtime.status == "loaded" else None

    async def endpoint_state(self, endpoint_id: str) -> dict[str, Any]:
        runtime = self.runtime
        drafts = getattr(runtime, "drafts", None)
        if drafts is None:
            return {}
        try:
            draft = await drafts.async_foreground(endpoint_id)
        except Exception:  # noqa: BLE001 - fail closed before local side effects
            return {"pending_interaction": "unavailable"}
        if self.runtime is not runtime:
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
