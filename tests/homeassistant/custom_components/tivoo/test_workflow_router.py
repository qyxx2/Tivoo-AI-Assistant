"""B10 local routing never asks a model to plan workflow mutations."""

import pytest


@pytest.mark.parametrize(
    ("text", "state", "expected", "reason"),
    [
        (
            "打开客厅灯",
            {"pending_interaction": "confirmation", "local_intent_matched": True},
            "WORKFLOW_REASONING",
            "pending_interaction",
        ),
        ("有哪些工作流", {"local_intent_matched": True}, "LOCAL", "local_intent"),
        ("有哪些工作流", {}, "WORKFLOW_READ", "workflow_read"),
        ("刚刚那个完成了吗", {}, "WORKFLOW_READ", "workflow_read"),
        ("创建每天七点开灯的工作流", {}, "WORKFLOW_REASONING", "workflow_request"),
        ("每天早上七点打开客厅灯", {}, "WORKFLOW_REASONING", "workflow_request"),
        (
            "把早安工作流改成等十分钟再开灯",
            {},
            "WORKFLOW_REASONING",
            "workflow_request",
        ),
        ("帮我生成一个 Python 脚本", {}, "WORKFLOW_REASONING", "capability_build"),
        ("深入分析这个系统的架构取舍", {}, "COMPLEX_REASONING", "complex_analysis"),
        ("你好", {}, "FAST", "ordinary_conversation"),
        ("什么是工作流", {}, "FAST", "ordinary_conversation"),
        ("今天的天气怎么样", {}, "FAST", "ordinary_conversation"),
    ],
)
def test_precedence(text, state, expected, reason):
    from custom_components.tivoo.workflows.router import ConversationRouter

    decision = ConversationRouter().route(text, state)
    assert decision.route == expected
    assert decision.reason == reason
    assert decision.duration_ms >= 0
    assert isinstance(decision.features.action_count, int)


def test_features_are_explainable_and_not_text_length():
    from custom_components.tivoo.workflows.router import ConversationRouter

    router = ConversationRouter()
    result = router.route("每天如果下雨就等十分钟再调用外部 API 并生成代码", {})
    assert result.route == "WORKFLOW_REASONING"
    assert result.features.persistent_intent
    assert result.features.condition_count >= 1
    assert result.features.has_wait_or_timeout
    assert result.features.external_connector_needed
    assert result.features.code_generation_needed
    assert router.route("你好" * 500, {}).route == "FAST"


@pytest.mark.parametrize(
    "text",
    [
        "查询早安工作流的运行状态",
        "查看工作流的执行结果",
        "工作流运行成功了吗",
        "list workflows and recent runs",
    ],
)
def test_execution_words_in_a_question_are_reads(text):
    from custom_components.tivoo.workflows.router import ConversationRouter

    assert ConversationRouter().route(text, {}).route == "WORKFLOW_READ"


@pytest.mark.parametrize(
    "text",
    [
        "帮我建一个工作流",
        "帮我做个自动任务",
        "明天早上七点提醒我开会",
        "当温度超过30度就打开空调",
        "每天早上七点开灯",
        "schedule a task for tomorrow",
        "when the door opens, turn on the light",
    ],
)
def test_persistent_create_variants_bypass_qwen(text):
    from custom_components.tivoo.workflows.router import ConversationRouter

    assert ConversationRouter().route(text, {}).route == "WORKFLOW_REASONING"


def test_existing_scheduled_task_query_is_a_read():
    from custom_components.tivoo.workflows.router import ConversationRouter

    assert ConversationRouter().route("有哪些定时任务", {}).route == "WORKFLOW_READ"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("把早安工作流的等待时间缩短到五分钟", "WORKFLOW_REASONING"),
        ("When will my workflow next run?", "WORKFLOW_READ"),
        ("每天要喝多少水？", "FAST"),
    ],
)
def test_review_routing_boundaries(text, expected):
    from custom_components.tivoo.workflows.router import ConversationRouter

    assert ConversationRouter().route(text, {}).route == expected
