"""B3 deterministic capability routing keeps workflow planning out of Qwen."""

import pytest


@pytest.mark.parametrize(
    ("text", "state", "expected", "reason"),
    [
        ("打开客厅灯", {"local_intent_matched": True}, "LOCAL", "local_intent"),
        ("有哪些工作流", {"local_intent_matched": True}, "WORKFLOW_READ", "workflow_read"),
        ("刚刚那个工作流完成了吗", {}, "WORKFLOW_READ", "workflow_read"),
        ("创建每天七点开灯的工作流", {}, "WORKFLOW_PLAN", "workflow_plan"),
        ("每天早上七点打开客厅灯", {}, "WORKFLOW_PLAN", "workflow_plan"),
        ("当温度超过30度就打开空调", {}, "WORKFLOW_PLAN", "workflow_plan"),
        ("今晚八点关灯", {}, "WORKFLOW_PLAN", "workflow_plan"),
        ("把早安工作流改成等十分钟再开灯", {}, "WORKFLOW_PLAN", "workflow_revise"),
        ("运行早安工作流", {}, "WORKFLOW_MANAGE", "workflow_manage"),
        ("停用早安自动化", {}, "WORKFLOW_MANAGE", "workflow_manage"),
        ("删除早安工作流", {}, "WORKFLOW_MANAGE", "workflow_manage"),
        ("晚上把灯关了", {}, "CLARIFY", "ambiguous_future_action"),
        ("帮我生成一个 Python 脚本", {}, "FAST", "ordinary_conversation"),
        ("深入分析这个系统的架构取舍", {}, "FAST", "ordinary_conversation"),
        ("你好", {}, "FAST", "ordinary_conversation"),
        ("什么是工作流", {}, "FAST", "ordinary_conversation"),
        ("今天的天气怎么样", {}, "FAST", "ordinary_conversation"),
        ("每天要喝多少水？", {}, "FAST", "ordinary_conversation"),
    ],
)
def test_b3_capability_route_matrix(text, state, expected, reason):
    from custom_components.tivoo.workflows.router import ConversationRouter

    decision = ConversationRouter().route(text, state)
    assert decision.route == expected
    assert decision.reason == reason
    assert decision.route_ms >= 0
    assert decision.duration_ms == decision.route_ms


@pytest.mark.parametrize(
    ("text", "expected", "reason"),
    [
        ("确认", "WORKFLOW_MANAGE", "draft_interaction"),
        ("第二个", "WORKFLOW_MANAGE", "draft_interaction"),
        ("取消刚才那个任务", "WORKFLOW_MANAGE", "draft_interaction"),
        ("刚才那个任务怎么样了", "WORKFLOW_MANAGE", "draft_interaction"),
        ("改成25度", "WORKFLOW_PLAN", "draft_revise"),
        ("今天天气怎么样", "FAST", "ordinary_conversation"),
    ],
)
def test_existing_draft_only_intercepts_explicit_draft_interactions(text, expected, reason):
    from custom_components.tivoo.workflows.router import ConversationRouter

    state = {"pending_interaction": "confirmation", "active_task_state": "awaiting_user"}
    decision = ConversationRouter().route(text, state)
    assert (decision.route, decision.reason) == (expected, reason)


def test_existing_draft_does_not_steal_immediate_local_command():
    from custom_components.tivoo.workflows.router import ConversationRouter

    state = {
        "pending_interaction": "confirmation",
        "active_task_state": "awaiting_user",
        "local_intent_matched": True,
    }
    assert ConversationRouter().route("现在打开饮水机", state).route == "LOCAL"


@pytest.mark.parametrize(
    "text",
    [
        "查询早安工作流的运行状态",
        "查看工作流的执行结果",
        "工作流运行成功了吗",
        "list workflows and recent runs",
        "有哪些定时任务",
    ],
)
def test_workflow_reads_are_deterministic(text):
    from custom_components.tivoo.workflows.router import ConversationRouter

    assert ConversationRouter().route(text, {}).route == "WORKFLOW_READ"


def test_router_features_are_capability_features_not_complexity_score():
    from custom_components.tivoo.workflows.router import ConversationRouter

    router = ConversationRouter()
    workflow = router.route("每天如果下雨就等十分钟再打开客厅灯", {})
    assert workflow.route == "WORKFLOW_PLAN"
    assert workflow.features.persistent_or_future
    assert workflow.features.has_condition
    assert workflow.features.has_wait_or_multistep
    assert workflow.features.workflow_mutation
    assert router.route("你好" * 500, {}).route == "FAST"


def test_pre_local_gate_blocks_future_action_but_allows_immediate_match():
    from custom_components.tivoo.workflows.router import ConversationRouter

    router = ConversationRouter()
    actions = 0

    def production_entry(text):
        nonlocal actions
        pre = router.route(text, {})
        if pre.route != "FAST":
            return pre
        matched = text in {"打开饮水机", "现在打开饮水机"}
        if matched:
            actions += 1
        return router.route(text, {"local_intent_matched": matched})

    assert production_entry("打开饮水机").route == "LOCAL"
    assert actions == 1
    assert production_entry("每天七点打开饮水机").route == "WORKFLOW_PLAN"
    assert actions == 1


def test_route_evaluation_has_no_provider_or_mcp_dependency():
    from custom_components.tivoo.workflows.router import ConversationRouter

    router = ConversationRouter()
    decision = router.route("每天七点打开饮水机", {"provider": object(), "mcp": object()})
    assert decision.route == "WORKFLOW_PLAN"
