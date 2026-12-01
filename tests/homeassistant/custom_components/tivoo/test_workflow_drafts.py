"""B9 durable draft lifecycle and transport retry contracts."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from custom_components.tivoo.workflows.command import WorkflowCommandError
from custom_components.tivoo.workflows.drafts import DraftStore
from custom_components.tivoo.workflows.interaction import ForegroundTaskState


@pytest.fixture
def clock():
    class Clock:
        value = datetime(2026, 12, 1, tzinfo=UTC)

        def __call__(self):
            return self.value

        def advance(self, **kwargs):
            self.value += timedelta(**kwargs)

    return Clock()


@pytest.fixture
def store(hass, tmp_path, clock):
    hass.config.config_dir = str(tmp_path)
    return DraftStore(hass, foreground=ForegroundTaskState(), clock=clock)


async def make(store, request_id="request", **kwargs):
    return await store.async_create(
        request_id=request_id,
        operation="create",
        input_data={"text": "九点"},
        origin_endpoint_id="living",
        **kwargs,
    )


@pytest.mark.parametrize("status", ["editing", "awaiting_user"])
async def test_idle_pause_resume_and_retention(store, clock, status):
    draft = await make(store)
    UUID(draft.draft_id)
    UUID(draft.task_session_id)
    await store.async_update(
        draft.draft_id, status=status, current_candidate={"large": [1]}
    )
    assert store.foreground.get("living") == draft.task_session_id
    clock.advance(minutes=10)
    paused = await store.async_get(draft.draft_id)
    assert paused.status == "paused"
    assert store.foreground.get("living") is None
    clock.advance(hours=23)
    resumed = await store.async_resume(draft.draft_id, endpoint_id="living")
    assert resumed.status == "editing"
    await store.async_pause(draft.draft_id)
    clock.advance(hours=24)
    discarded = await store.async_get(draft.draft_id)
    assert discarded.status == "discarded"
    assert discarded.current_candidate is None
    clock.advance(days=7)
    assert await store.async_get(draft.draft_id) is None


async def test_restart_pauses_all_active_and_clears_ephemeral_state(store, hass, clock):
    ids = []
    for status in ("editing", "awaiting_user", "validating", "ready", "committed"):
        draft = await make(store, status)
        await store.async_update(
            draft.draft_id, status=status, current_candidate={"x": 1}
        )
        ids.append(draft.draft_id)
    restored = DraftStore(hass, foreground=store.foreground, clock=clock)
    await restored.async_recover()
    assert store.foreground.get("living") is None
    for draft_id in ids[:-1]:
        item = await restored.async_get(draft_id)
        assert item.status == "paused"
        assert item.pending_selection is item.pending_confirmation is None
    assert (await restored.async_get(ids[-1])).status == "committed"


async def test_receipt_replay_conflict_restart_and_expiry(store, hass, clock):
    draft = await make(store)
    await store.async_discard(draft.draft_id)
    restored = DraftStore(hass, clock=clock)
    await restored.async_recover()
    replay = await make(restored)
    assert (replay.draft_id, replay.task_session_id) == (
        draft.draft_id,
        draft.task_session_id,
    )
    for changes in (
        {"operation": "revise", "base_workflow_id": "id", "base_revision": 1},
        {"input_data": {"text": "十点"}},
        {"origin_endpoint_id": "bedroom"},
    ):
        args = {
            "request_id": "request",
            "operation": "create",
            "input_data": {"text": "九点"},
            "origin_endpoint_id": "living",
        }
        args.update(changes)
        with pytest.raises(WorkflowCommandError) as err:
            await restored.async_create(**args)
        assert err.value.code == "idempotency_conflict"
    clock.advance(hours=24)
    assert (await make(restored)).draft_id != draft.draft_id


async def test_receipts_bounded_to_512(store):
    # Real snapshot writes exercise the bound together with durable metadata.
    first = await make(store, "first")
    for index in range(512):
        await make(store, str(index))
    assert len(store.recent_draft_request_receipts) == 512
    assert (await make(store, "first")).draft_id != first.draft_id


async def test_write_failure_does_not_publish_and_objects_are_detached(
    store, monkeypatch
):
    draft = await make(store)
    candidate = {"steps": [{"value": "old"}]}
    await store.async_update(draft.draft_id, current_candidate=candidate)
    candidate["steps"][0]["value"] = "outside"
    item = await store.async_get(draft.draft_id)
    assert item.current_candidate["steps"][0]["value"] == "old"
    item.current_candidate["steps"][0]["value"] = "outside"

    def fail(*args):
        raise OSError("private failure")

    monkeypatch.setattr("custom_components.tivoo.workflows.drafts.os.replace", fail)
    with pytest.raises(OSError):
        await store.async_discard(draft.draft_id)
    assert (await store.async_get(draft.draft_id)).status == "editing"
    assert store.foreground.get("living") == draft.task_session_id


async def test_terminal_state_cannot_resume_or_change_candidate(store):
    draft = await make(store)
    await store.async_update(
        draft.draft_id, status="committed", current_candidate={"x": 1}
    )
    assert (await store.async_get(draft.draft_id)).current_candidate is None
    for method in (
        lambda: store.async_resume(draft.draft_id, endpoint_id="living"),
        lambda: store.async_update(draft.draft_id, current_candidate={"x": 2}),
    ):
        with pytest.raises(WorkflowCommandError) as err:
            await method()
        assert err.value.code == "invalid_state"


async def test_cancelled_create_finishes_commit_before_unlocking(store, monkeypatch):
    import asyncio
    import threading

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    original = store._file._commit

    def delayed(data):
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(5):
            raise TimeoutError("test did not release write")
        original(data)

    monkeypatch.setattr(store._file, "_commit", delayed)
    task = asyncio.create_task(make(store))
    await entered.wait()
    task.cancel()
    # A cancelled transport must retain the lock until disk and memory agree.
    for _ in range(5):
        await asyncio.sleep(0)
    try:
        assert not task.done()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    replay = await make(store)
    assert len(store.recent_draft_request_receipts) == 1
    assert replay.draft_id == store.recent_draft_request_receipts["request"]["draft_id"]


async def test_recovery_commit_failure_preserves_existing_foreground(
    store, monkeypatch
):
    draft = await make(store)

    def fail(*args):
        raise OSError("replace failure")

    monkeypatch.setattr("custom_components.tivoo.workflows.drafts.os.replace", fail)
    with pytest.raises(OSError):
        await store.async_recover()
    assert store.foreground.get("living") == draft.task_session_id
    assert (await store.async_get(draft.draft_id)).status == "editing"


async def test_resume_and_new_task_bind_in_serialized_order(store):
    import asyncio

    draft = await make(store)
    await store.async_pause(draft.draft_id)
    resumed, newer = await asyncio.gather(
        store.async_resume(draft.draft_id, endpoint_id="living"),
        make(store, "newer"),
    )
    assert resumed.status == "editing"
    assert store.foreground.get("living") == newer.task_session_id
