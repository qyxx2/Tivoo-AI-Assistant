"""B9 authoritative candidate sets, one-use confirmation and reference links."""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name

from dataclasses import replace

import pytest
from custom_components.tivoo.workflows.command import WorkflowCommandError
from custom_components.tivoo.workflows.interaction import (
    CandidateResolver,
    InteractionLinkIndex,
    PendingSelectionV1,
)
from custom_components.tivoo.workflows.read_service import WorkflowReadService
from test_workflow_command import create, rid
from test_workflow_command import system as workflow_system  # noqa: F401
from test_workflow_drafts import clock, make, store  # noqa: F401
from test_workflow_persistence import _workflow


@pytest.fixture
def resolver(workflow_system, clock):
    return CandidateResolver(WorkflowReadService(workflow_system[1]), clock=clock)


async def test_zero_one_many_and_delete_always_confirms(workflow_system, resolver):
    assert await resolver.resolve_workflow("absent") == "no_match"
    first = await create(workflow_system)
    one = await resolver.resolve_workflow("persisted")
    assert one.workflow_id == first.workflow_id
    confirm = await resolver.resolve_workflow("persisted", purpose="delete")
    assert confirm.expected_revision == 1
    assert confirm.operation == "delete"
    assert all(
        key in confirm.candidate_snapshot_summary
        for key in ("name", "trigger", "actions")
    )
    await workflow_system[0].async_create(
        replace(_workflow(), name="persisted two"), rid(), "voice"
    )
    many = await resolver.resolve_workflow("persisted")
    assert isinstance(many, PendingSelectionV1)
    assert [c.presentation_id for c in many.candidates] == ["1", "2"]
    assert all(
        set(row) == {"presentation_id", "display_summary"}
        for row in many.presentations()
    )


async def test_selection_uses_saved_set_and_checks_every_revision(
    workflow_system, resolver, store
):
    await create(workflow_system)
    second = await workflow_system[0].async_create(
        replace(_workflow(), name="persisted two"), rid(), "voice"
    )
    pending = await resolver.resolve_workflow("persisted")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_selection=pending
    )
    await workflow_system[0].async_update(
        second.workflow_id, 1, {"name": "renamed"}, rid(), "voice"
    )
    with pytest.raises(WorkflowCommandError) as err:
        await store.async_select(
            draft.draft_id,
            "1",
            endpoint_id="living",
            resolver=resolver,
            selection_id=pending.selection_id,
        )
    assert err.value.code == "stale_selection"
    assert (await store.async_get(draft.draft_id)).pending_selection is None


async def test_selection_origin_expiry_and_restart(
    workflow_system, resolver, store, clock, hass
):
    await create(workflow_system)
    await workflow_system[0].async_create(
        replace(_workflow(), name="persisted two"), rid(), "voice"
    )
    pending = await resolver.resolve_workflow("persisted")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_selection=pending
    )
    with pytest.raises(WorkflowCommandError) as err:
        await store.async_select(
            draft.draft_id,
            "2",
            endpoint_id="bedroom",
            resolver=resolver,
            selection_id=pending.selection_id,
        )
    assert err.value.code == "no_foreground"
    selected = await store.async_select(
        draft.draft_id,
        "2",
        endpoint_id="living",
        resolver=resolver,
        selection_id=pending.selection_id,
    )
    assert selected.workflow_id == pending.candidates[1].workflow_id
    pending = await resolver.resolve_workflow("persisted")
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_selection=pending
    )
    clock.advance(minutes=2)
    with pytest.raises(WorkflowCommandError) as err:
        await store.async_select(
            draft.draft_id,
            "2",
            endpoint_id="living",
            resolver=resolver,
            selection_id=pending.selection_id,
        )
    assert err.value.code == "interaction_expired"
    from custom_components.tivoo.workflows.drafts import DraftStore

    restored = DraftStore(hass, foreground=store.foreground, clock=clock)
    await restored.async_recover()
    assert (await restored.async_get(draft.draft_id)).pending_selection is None


@pytest.mark.parametrize("outcome", ["success", "revision", "delete", "expired"])
async def test_confirmation_single_use_even_when_validation_fails(
    workflow_system, resolver, store, clock, outcome
):
    first = await create(workflow_system)
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_confirmation=pending
    )
    if outcome == "revision":
        await workflow_system[0].async_update(
            first.workflow_id, 1, {"name": "changed"}, rid(), "voice"
        )
    elif outcome == "delete":
        await workflow_system[0].async_delete(first.workflow_id, 1, rid(), "voice")
    elif outcome == "expired":
        clock.advance(minutes=2)
    if outcome == "success":
        accepted = await store.async_confirm(
            draft.draft_id,
            pending.confirmation_id,
            endpoint_id="living",
            resolver=resolver,
        )
        assert accepted.expected_revision == 1
        # Confirmation yields authority for a later CommandService CAS; never mutates Registry.
        assert workflow_system[1].get(first.workflow_id) is not None
    else:
        with pytest.raises(WorkflowCommandError) as err:
            await store.async_confirm(
                draft.draft_id,
                pending.confirmation_id,
                endpoint_id="living",
                resolver=resolver,
            )
        assert err.value.code in {"stale_confirmation", "interaction_expired"}
    with pytest.raises(WorkflowCommandError) as err:
        await store.async_confirm(
            draft.draft_id,
            pending.confirmation_id,
            endpoint_id="living",
            resolver=resolver,
        )
    assert err.value.code == "no_pending_interaction"


async def test_foreground_isolated_no_guess_and_terminal_release(store):
    first = await make(store)
    second = await make(store, "second")
    third = await store.async_create(
        request_id="third",
        operation="create",
        input_data={},
        origin_endpoint_id="bedroom",
    )
    assert store.foreground.get("living") == second.task_session_id
    assert store.foreground.get("bedroom") == third.task_session_id
    await store.async_pause(first.draft_id)
    assert store.foreground.get("living") == second.task_session_id
    await store.async_discard(second.draft_id)
    assert store.foreground.get("living") is None
    assert await store.async_foreground("living") is None
    assert (await store.async_get(first.draft_id)).status == "paused"


async def test_links_read_current_authority_do_not_guess_and_survive_restart(
    workflow_system, hass, tmp_path, clock
):
    hass.config.config_dir = str(tmp_path)
    reads = WorkflowReadService(workflow_system[1])
    index = InteractionLinkIndex(hass, reads, clock=clock)
    first = await create(workflow_system)
    link = {
        "turn_id": "turn",
        "task_session_id": "task",
        "draft_id": None,
        "workflow_id": first.workflow_id,
        "revision": 1,
        "run_ids": [],
        "operation": "create",
        "endpoint_id": "living",
    }
    assert await index.record(**link)
    await workflow_system[0].async_update(
        first.workflow_id, 1, {"name": "current name"}, rid(), "voice"
    )
    restored = InteractionLinkIndex(hass, reads, clock=clock)
    await restored.async_recover()
    result = await restored.resolve_recent("living", "刚刚")
    assert result["definition"]["revision"] == 2
    assert await restored.resolve_recent("bedroom", "最近") == "no_match"
    second = await workflow_system[0].async_create(
        replace(_workflow(), name="other"), rid(), "voice"
    )
    assert await restored.record(**{**link, "workflow_id": second.workflow_id})
    assert isinstance(
        await restored.resolve_recent("living", "最近"), PendingSelectionV1
    )
    await workflow_system[0].async_delete(first.workflow_id, 2, rid(), "voice")
    assert (await restored.resolve_recent("living", "刚刚"))["definition"][
        "workflow_id"
    ] == second.workflow_id
    clock.advance(hours=24)
    assert await restored.resolve_recent("living", "最近") == "no_match"


async def test_link_io_failure_never_blocks_business_or_leaks_logs(
    workflow_system, hass, tmp_path, clock, monkeypatch, caplog
):
    hass.config.config_dir = str(tmp_path)
    first = await create(workflow_system)
    index = InteractionLinkIndex(
        hass, WorkflowReadService(workflow_system[1]), clock=clock
    )

    def fail(*args):
        raise OSError("secret-token-do-not-log")

    monkeypatch.setattr("custom_components.tivoo.workflows.drafts.os.replace", fail)
    assert not await index.record(
        turn_id="t",
        task_session_id="task",
        draft_id=None,
        workflow_id=first.workflow_id,
        revision=1,
        run_ids=[],
        operation="read",
        endpoint_id="living",
    )
    assert workflow_system[1].get(first.workflow_id).revision == 1
    assert "secret-token" not in caplog.text


async def test_selected_delete_still_requires_confirmation(
    workflow_system, resolver, store
):
    await create(workflow_system)
    await workflow_system[0].async_create(
        replace(_workflow(), name="persisted two"), rid(), "voice"
    )
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_selection=pending
    )
    result = await store.async_select(
        draft.draft_id,
        "2",
        endpoint_id="living",
        resolver=resolver,
        selection_id=pending.selection_id,
    )
    assert result.operation == "delete"
    assert (await store.async_get(draft.draft_id)).pending_confirmation == result
    assert len(workflow_system[1].snapshot.workflows) == 2


async def test_concurrent_confirmation_only_one_consumer_and_restart(
    workflow_system, resolver, store, hass, clock
):
    import asyncio

    from custom_components.tivoo.workflows.drafts import DraftStore

    await create(workflow_system)
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_confirmation=pending
    )
    results = await asyncio.gather(
        *[
            store.async_confirm(
                draft.draft_id,
                pending.confirmation_id,
                endpoint_id="living",
                resolver=resolver,
            )
            for _ in range(2)
        ],
        return_exceptions=True,
    )
    assert sum(not isinstance(r, Exception) for r in results) == 1
    restored = DraftStore(hass, clock=clock)
    await restored.async_recover()
    assert (await restored.async_get(draft.draft_id)).pending_confirmation is None


async def test_confirmation_write_failure_grants_no_permission(
    workflow_system, resolver, store, monkeypatch
):
    await create(workflow_system)
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_confirmation=pending
    )

    def fail(*args):
        raise OSError("failed disk")

    monkeypatch.setattr("custom_components.tivoo.workflows.drafts.os.replace", fail)
    with pytest.raises(OSError):
        await store.async_confirm(
            draft.draft_id,
            pending.confirmation_id,
            endpoint_id="living",
            resolver=resolver,
        )
    assert (await store.async_get(draft.draft_id)).pending_confirmation == pending
    assert len(workflow_system[1].snapshot.workflows) == 1


async def test_run_links_reread_journal_and_remain_ambiguous(
    workflow_system, hass, tmp_path, clock
):
    hass.config.config_dir = str(tmp_path)
    runs = {"run1": {"status": "running"}, "run2": {"status": "failed"}}

    async def read_run(run_id):
        return runs.get(run_id)

    index = InteractionLinkIndex(
        hass, WorkflowReadService(workflow_system[1]), clock=clock, read_run=read_run
    )
    base = {
        "turn_id": "t",
        "task_session_id": "task",
        "draft_id": None,
        "workflow_id": None,
        "revision": None,
        "operation": "run",
        "endpoint_id": "living",
    }
    await index.record(**base, run_ids=["run1"])
    runs["run1"] = {"status": "accepted_unverified"}
    assert await index.resolve_recent("living", "最近") == {
        "status": "accepted_unverified"
    }
    await index.record(**base, run_ids=["run2"])
    result = await index.resolve_recent("living", "最近")
    assert isinstance(result, PendingSelectionV1)
    resolver = CandidateResolver(
        WorkflowReadService(workflow_system[1]), clock=clock, read_run=read_run
    )
    assert (await resolver.validate_selection(result, "2")).run_id == "run2"


@pytest.mark.parametrize("status", ["paused", "discarded"])
async def test_pause_or_cancel_pending_question_clears_it(
    workflow_system, resolver, store, status
):
    await create(workflow_system)
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_confirmation=pending
    )
    result = await store.async_update(draft.draft_id, status=status)
    assert result.status == status
    assert result.pending_confirmation is None
    assert store.foreground.get("living") is None


async def test_old_selection_token_cannot_choose_from_replacement_set(
    workflow_system, resolver, store
):
    await create(workflow_system)
    await workflow_system[0].async_create(
        replace(_workflow(), name="persisted two"), rid(), "voice"
    )
    old = await resolver.resolve_workflow("persisted")
    new = await resolver.resolve_workflow("persisted")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_selection=new
    )
    with pytest.raises(WorkflowCommandError) as err:
        await store.async_select(
            draft.draft_id,
            "1",
            selection_id=old.selection_id,
            endpoint_id="living",
            resolver=resolver,
        )
    assert err.value.code == "stale_selection"
    assert (await store.async_get(draft.draft_id)).pending_selection == new


@pytest.mark.parametrize("change", ["discard", "foreground", "expiry", "replacement"])
async def test_confirmation_revalidates_interaction_after_authority_yield(
    workflow_system, resolver, store, clock, change
):
    import asyncio

    await create(workflow_system)
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_confirmation=pending
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = resolver._reads.async_get

    async def gated(workflow_id):
        entered.set()
        await release.wait()
        return await original(workflow_id)

    resolver._reads.async_get = gated
    task = asyncio.create_task(
        store.async_confirm(
            draft.draft_id,
            pending.confirmation_id,
            endpoint_id="living",
            resolver=resolver,
        )
    )
    await entered.wait()
    if change == "discard":
        await store.async_discard(draft.draft_id)
    elif change == "foreground":
        await make(store, "new-task")
    elif change == "expiry":
        clock.advance(minutes=3)
    else:
        replacement = replace(pending, confirmation_id="new-token")
        await store.async_update(
            draft.draft_id, status="awaiting_user", pending_confirmation=replacement
        )
    release.set()
    with pytest.raises(WorkflowCommandError) as err:
        await task
    assert err.value.code in {
        "stale_interaction",
        "interaction_expired",
        "no_foreground",
    }


async def test_clarification_without_candidates_becomes_foreground(store):
    first = await make(store)
    await make(store, "second")
    await store.async_update(first.draft_id, status="awaiting_user")
    assert store.foreground.get("living") == first.task_session_id


async def test_consumed_token_cannot_be_reinstalled(workflow_system, resolver, store):
    await create(workflow_system)
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="awaiting_user", pending_confirmation=pending
    )
    await store.async_confirm(
        draft.draft_id, pending.confirmation_id, endpoint_id="living", resolver=resolver
    )
    with pytest.raises(WorkflowCommandError) as err:
        await store.async_update(
            draft.draft_id, status="awaiting_user", pending_confirmation=pending
        )
    assert err.value.code == "interaction_consumed"


async def test_invalid_links_degrade_and_can_be_rebuilt_from_durable_refs(
    workflow_system, hass, tmp_path, clock
):
    import json

    hass.config.config_dir = str(tmp_path)
    first = await create(workflow_system)
    index = InteractionLinkIndex(
        hass, WorkflowReadService(workflow_system[1]), clock=clock
    )
    path = index._file.path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"links": [{"created_at": clock().isoformat()}]}))
    await index.async_recover()
    assert index.degraded
    assert await index.resolve_recent("living", "最近") == "no_match"
    row = {
        "turn_id": "t",
        "task_session_id": "task",
        "draft_id": None,
        "workflow_id": first.workflow_id,
        "revision": 1,
        "run_ids": [],
        "operation": "create",
        "endpoint_id": "living",
        "created_at": clock().isoformat(),
    }
    assert await index.async_rebuild([row])
    assert not index.degraded
    assert (await index.resolve_recent("living", "最近"))["definition"]["revision"] == 1


@pytest.mark.parametrize("nested", [False, True])
async def test_confirmation_key_action_summary_includes_stable_target(
    workflow_system, resolver, nested
):
    from custom_components.tivoo.workflows.models import StepSpecV1

    step = StepSpecV1(
        "turn_light_on",
        "ha_service",
        data={
            "service_binding_id": "light_on",
            "target_binding_ids": ["bedroom_light"],
            "data": {},
        },
    )
    child = step
    if nested:
        step = StepSpecV1(
            "choice",
            "choose",
            data={
                "choices": [{"condition": "{{ true }}", "steps": [child.as_dict()]}],
                "default_steps": [],
            },
        )
    await workflow_system[0].async_create(
        replace(_workflow(), steps=(step,)), rid(), "voice"
    )
    pending = await resolver.resolve_workflow("persisted", purpose="delete")
    action = pending.candidate_snapshot_summary["actions"][1 if nested else 0]
    assert action["service_binding_id"] == "light_on"
    assert action["target_binding_ids"] == ["bedroom_light"]
    assert "data" not in action


async def test_rebuilt_links_detach_from_callers_mutable_rows(
    workflow_system, hass, tmp_path, clock
):
    hass.config.config_dir = str(tmp_path)
    first = await create(workflow_system)
    index = InteractionLinkIndex(
        hass, WorkflowReadService(workflow_system[1]), clock=clock
    )
    row = {
        "turn_id": "t",
        "task_session_id": "task",
        "draft_id": None,
        "workflow_id": first.workflow_id,
        "revision": 1,
        "run_ids": [],
        "operation": "create",
        "endpoint_id": "living",
        "created_at": clock().isoformat(),
    }
    assert await index.async_rebuild([row])
    row["endpoint_id"] = "bedroom"
    row["run_ids"].append("outside")
    result = await index.resolve_recent("living", "最近")
    assert result["definition"]["workflow_id"] == first.workflow_id
    assert await index.resolve_recent("bedroom", "最近") == "no_match"
