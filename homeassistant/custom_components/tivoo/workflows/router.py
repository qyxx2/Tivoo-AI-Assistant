"""Deterministic capability routing after STT, outside audio hot paths."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from time import perf_counter
from typing import Any


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


_ACTION = (
    r"打开|关闭|开灯|关灯|开启|关掉|关了|调到|设置|发送|调用|播放|暂停|"
    r"提醒|通知|turn on|turn off|send|call|play|set"
)
_EXACT_TIME = r"(?:\d{1,2}(?::\d{2}|点(?:半|\d{1,2}分)?|时)|[零一二两三四五六七八九十]{1,3}点(?:半)?)"


@dataclass(frozen=True, slots=True)
class RoutingFeaturesV1:
    """Small explainable capability facts; never a generic complexity score."""

    persistent_or_future: bool
    workflow_reference: bool
    workflow_mutation: bool
    workflow_read: bool
    workflow_manage: bool
    has_condition: bool
    has_wait_or_multistep: bool
    draft_reference: bool
    draft_interaction: str | None
    ambiguous_future_action: bool
    active_task_state: str | None


@dataclass(frozen=True, slots=True)
class RouteDecision:
    route: str
    features: RoutingFeaturesV1
    reason: str
    route_ms: float
    clarification: str | None = None

    @property
    def duration_ms(self) -> float:
        """Compatibility alias for older diagnostics/tests."""
        return self.route_ms


class ConversationRouter:
    """Pure local capability router; never invokes providers, MCP or HA writes."""

    def route(self, text: str, endpoint_state: Mapping[str, Any]) -> RouteDecision:
        started = perf_counter()
        text = text.strip()

        workflow_reference = _has(r"工作流|自动化|自动任务|定时任务|workflow|automation", text)
        read = _has(
            r"有哪些|列出|查询|查看|状态|是否启用|完成了|成功了|失败了|"
            r"执行结果|运行记录|下次|最近|刚刚.*(?:完成|成功|失败)|"
            r"list|search|status|recent|completed|next run|trace",
            text,
        )
        create_or_revise = _has(
            r"创建|新建|添加|建(?:一个|个)|做(?:一个|个)|修改|改成|改为|"
            r"调整|缩短|延长|增加|减少|移除|create|add|revise|change|update",
            text,
        )
        manage = _has(
            r"删除|启用|开启这个|停用|禁用|手动运行|立即运行|马上运行|"
            r"^(?:请|帮我|现在|立即|马上|手动)*\s*(?:运行|执行)|"
            r"delete|enable|disable|^\s*(?:please\s+)?run\b",
            text,
        )
        condition = _has(
            r"如果|当.+?(?:时|就)|除非|\bif\b|\bunless\b|\bwhen\b", text
        )
        wait_or_multistep = _has(
            r"等待|等.{0,8}(?:秒|分钟|小时)|超时|然后|接着|之后|"
            r"\bwait\b|\btimeout\b|\bthen\b",
            text,
        )
        action = _has(_ACTION, text)
        recurring = _has(
            r"每天|每晚|每早|每周|每月|每隔|定时|周期|重复|"
            r"every\s+(?:day|week|month)|on\s+weekdays",
            text,
        )
        exact_future = (
            action
            and (
                _has(
                    rf"(?:明天|后天|今晚|明早|今天晚上|明天早上).{{0,16}}{_EXACT_TIME}",
                    text,
                )
                or _has(rf"{_EXACT_TIME}.{{0,24}}(?:{_ACTION})", text)
            )
        )
        condition_future = condition and action and _has(r"就|则|then|when|if", text)
        persistent_or_future = recurring or exact_future or condition_future

        vague_period = _has(r"今晚|晚上|明早|明天早上|早上|下午|夜里", text)
        ambiguous_future_action = (
            action
            and vague_period
            and not recurring
            and not exact_future
            and not condition_future
            and not workflow_reference
        )

        active_state = endpoint_state.get("active_task_state")
        pending = endpoint_state.get("pending_interaction")
        has_active_draft = bool(active_state or pending)
        draft_revise = has_active_draft and _has(
            r"^(?:把)?(?:它|那个|这个|刚才那个)?\s*(?:改成|改为|调整|换成|"
            r"增加|减少|去掉)|^改成|^改为",
            text,
        )
        draft_interaction = has_active_draft and _has(
            r"^(?:确认|确定|是的|对|就这样|取消|不要了|算了)$|"
            r"第[一二三四五六七八九十\d]+个|"
            r"刚才那个(?:任务|工作流|自动化)|这个(?:任务|工作流)|那个(?:任务|工作流)",
            text,
        )

        features = RoutingFeaturesV1(
            persistent_or_future=persistent_or_future,
            workflow_reference=workflow_reference,
            workflow_mutation=create_or_revise or (persistent_or_future and action),
            workflow_read=read,
            workflow_manage=manage,
            has_condition=condition,
            has_wait_or_multistep=wait_or_multistep,
            draft_reference=draft_interaction or draft_revise,
            draft_interaction="revise"
            if draft_revise
            else "interaction"
            if draft_interaction
            else None,
            ambiguous_future_action=ambiguous_future_action,
            active_task_state=str(active_state or pending) if (active_state or pending) else None,
        )

        clarification = None
        if draft_revise:
            route, reason = "WORKFLOW_PLAN", "draft_revise"
        elif draft_interaction:
            route, reason = "WORKFLOW_MANAGE", "draft_interaction"
        elif workflow_reference and read and not create_or_revise and not manage:
            route, reason = "WORKFLOW_READ", "workflow_read"
        elif workflow_reference and manage:
            route, reason = "WORKFLOW_MANAGE", "workflow_manage"
        elif workflow_reference and create_or_revise:
            route = "WORKFLOW_PLAN"
            reason = "workflow_revise" if _has(
                r"修改|改成|改为|调整|缩短|延长|增加|减少|移除|revise|change|update",
                text,
            ) else "workflow_plan"
        elif persistent_or_future and action:
            route, reason = "WORKFLOW_PLAN", "workflow_plan"
        elif ambiguous_future_action:
            route, reason = "CLARIFY", "ambiguous_future_action"
            clarification = "你是想现在执行，还是创建一个稍后自动执行的任务？"
        elif endpoint_state.get("local_intent_matched"):
            route, reason = "LOCAL", "local_intent"
        else:
            route, reason = "FAST", "ordinary_conversation"

        return RouteDecision(
            route=route,
            features=features,
            reason=reason,
            route_ms=(perf_counter() - started) * 1000,
            clarification=clarification,
        )
