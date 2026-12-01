"""Deterministic transcript routing after STT, outside audio hot paths."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from time import perf_counter
from typing import Any


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


@dataclass(frozen=True, slots=True)
class ComplexityFeatureV1:
    persistent_intent: bool
    workflow_reference: bool
    action_count: int
    condition_count: int
    has_wait_or_timeout: bool
    capability_domain_count: int
    external_connector_needed: bool
    code_generation_needed: bool
    explicit_deep_reasoning: bool
    active_task_state: str | None


@dataclass(frozen=True, slots=True)
class RouteDecision:
    route: str
    features: ComplexityFeatureV1
    reason: str
    duration_ms: float


class ConversationRouter:
    """Explainable hard rules; never generate IR or invoke a provider."""

    def route(self, text: str, endpoint_state: Mapping[str, Any]) -> RouteDecision:
        started = perf_counter()
        workflow = _has(r"工作流|自动化|自动任务|定时任务|workflow", text)
        persistent = _has(
            r"每天|每晚|每早|每周|定时|当.+(?:时|就)|如果.+就|(?:明天|后天|今晚|\d+[点:]).{0,24}(?:提醒|打开|关闭|播放|发送)|every (day|week)|schedule|\bwhen\b.+\b(turn on|turn off|send|play)\b",
            text,
        )
        code = _has(
            r"(生成|编写|写|构建).{0,24}(代码|脚本|程序|工具)|\b(build|generate|write)\b.{0,24}\b(code|script|tool)\b",
            text,
        )
        deep = _has(
            r"深入分析|深度分析|架构.*(分析|取舍|设计)|分析.*架构|\b(deep analysis|analy[sz]e.*architecture)\b",
            text,
        )
        pending = endpoint_state.get("pending_interaction")
        features = ComplexityFeatureV1(
            persistent,
            workflow,
            len(
                re.findall(
                    r"打开|关闭|开灯|关灯|发送|调用|播放|提醒|\b(?:turn on|turn off|send|call|play)\b",
                    text,
                    re.IGNORECASE,
                )
            ),
            len(
                re.findall(
                    r"如果|当.+?时|除非|\b(?:if|unless|when)\b", text, re.IGNORECASE
                )
            ),
            _has(r"等.{0,8}(秒|分钟|小时)|等待|超时|\b(wait|timeout)\b", text),
            sum(
                _has(pattern, text)
                for pattern in (
                    r"灯|light",
                    r"音乐|播放|music",
                    r"天气|weather",
                    r"API|接口|connector",
                )
            ),
            _has(r"外部|API|接口|connector", text),
            code,
            deep,
            str(pending) if pending else endpoint_state.get("active_task_state"),
        )
        mutation = _has(
            r"创建|新建|建(?:一个|个)|做(?:一个|个)|添加|修改|改成|改为|调整|缩短|延长|增加|减少|移除|删除|启用|停用|禁用|\b(create|add|revise|change|update|delete|enable|disable)\b",
            text,
        )
        read = _has(
            r"有哪些|列出|查询|查看|状态|完成了|成功了|执行结果|运行记录|下次|最近|刚刚|\b(list|search|status|recent|completed|next run)\b",
            text,
        )
        execute_request = _has(
            r"^(请|帮我|立即|马上|手动|现在)*(?:运行|执行)|^(please )?run\b", text
        )
        if pending:
            route, reason = "WORKFLOW_REASONING", "pending_interaction"
        elif endpoint_state.get("local_intent_matched"):
            route, reason = "LOCAL", "local_intent"
        elif (workflow and read and not mutation and not execute_request) or _has(
            r"刚刚.*(完成|成功|失败)|最近完成|just.*(complete|finish)", text
        ):
            route, reason = "WORKFLOW_READ", "workflow_read"
        elif (
            (workflow and (mutation or execute_request))
            or (
                persistent
                and (features.action_count > 0 or _has(r"定时|schedule", text))
            )
            or code
        ):
            route = "WORKFLOW_REASONING"
            reason = "capability_build" if code else "workflow_request"
        elif deep:
            route, reason = "COMPLEX_REASONING", "complex_analysis"
        else:
            route, reason = "FAST", "ordinary_conversation"
        return RouteDecision(route, features, reason, (perf_counter() - started) * 1000)
