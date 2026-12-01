"""B6: durable, bounded and redacted workflow running facts."""

import importlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from homeassistant.util import dt as dt_util

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
WORKFLOW = "11111111-1111-4111-8111-111111111111"


def module():
    return importlib.import_module("custom_components.tivoo.workflows.journal")


@pytest.fixture(autouse=True)
def config(hass, tmp_path, monkeypatch):
    hass.config.config_dir = str(tmp_path)
    hass.config.time_zone = "Asia/Shanghai"
    monkeypatch.setattr(dt_util, "utcnow", lambda: NOW)


def event(kind="run_started", run="run-1", at=NOW, **payload):
    defaults = {
        "run_started": {
            "workflow_name_snapshot": "original name",
            "trigger": {"type": "manual", "source": "control_center"},
            "definition_hash": "abc",
            "started_at": at.isoformat(),
            "request_id": "request-1",
            "operation": "run",
            "payload_hash": "hash",
        },
        "step_completed": {
            "step_type": "read_state",
            "started_at": NOW.isoformat(),
            "finished_at": at.isoformat(),
            "status": "verified_success",
            "result_summary": "read",
            "verification": {"matched": True},
        },
        "step_failed": {
            "step_type": "ha_service",
            "started_at": NOW.isoformat(),
            "finished_at": at.isoformat(),
            "error": {"category": "executor", "message": "failed"},
            "partial_output": {"done": True},
        },
        "run_terminal": {
            "status": "verified_success",
            "result_summary": "done",
            "output_values": {"value": 42},
            "finished_at": at.isoformat(),
        },
        "trigger_missed": {"scheduled_at": at.isoformat(), "reason": "busy"},
        "announcement_linked": {
            "voice_event_id": "voice-1",
            "requested_policy": "always",
        },
    }
    return module().RunJournalEventV1(
        event_id=str(uuid4()),
        event_type=kind,
        occurred_at=at.isoformat(),
        run_id=None if kind == "trigger_missed" else run,
        workflow_id=WORKFLOW,
        workflow_revision=3,
        step_id="step-1" if kind.startswith("step_") else None,
        payload=defaults[kind] | payload,
    )


async def started(hass, run="run-1", at=NOW):
    journal = module().RunJournal(hass)
    await journal.async_append(event(run=run, at=at))
    return journal


async def test_roundtrip_and_summary_keep_pinned_facts(hass):
    journal = await started(hass)
    for item in [
        event("step_completed"),
        replace(event("step_failed"), step_id="step-2"),
        event("run_terminal", at=NOW + timedelta(seconds=2)),
        event("announcement_linked"),
        event("trigger_missed"),
    ]:
        await journal.async_append(item)
    reopened = module().RunJournal(hass)
    await reopened.async_start()
    rows = await reopened.async_recent_runs()
    summary = next(row for row in rows if row.run_id == "run-1")
    assert (summary.workflow_revision, summary.workflow_name_snapshot) == (
        3,
        "original name",
    )
    assert (
        summary.status,
        summary.duration_ms,
        summary.step_count,
        summary.completed_count,
    ) == ("verified_success", 2000, 2, 1)
    assert summary.output_values == {"value": 42}
    assert summary.voice_event_id == "voice-1"
    assert summary.announcement_status == "requested"
    assert next(row for row in rows if row.status == "missed").started_at is None
    detail = await reopened.async_run_detail("run-1")
    assert [row.event_type for row in detail.events] == [
        "run_started",
        "step_completed",
        "step_failed",
        "run_terminal",
        "announcement_linked",
    ]
    assert detail.summary == summary
    assert await reopened.async_run_detail("absent") is None
    assert journal.audit_health == "healthy"


async def test_bad_utf8_truncated_and_invalid_rows_do_not_poison_history(hass, caplog):
    journal = await started(hass)
    path = journal.directory / "runs-2026-12-01.jsonl"
    with path.open("ab") as stream:
        stream.write(b'{bad}\n\xff\n{"schema_version":99}\n{"broken":')
    await journal.async_append(event("run_terminal"))
    reopened = module().RunJournal(hass)
    detail = await reopened.async_run_detail("run-1")
    assert detail.summary.status == "verified_success"
    assert len(detail.events) == 2
    assert "malformed" in caplog.text
    assert reopened.audit_health == "degraded"


async def test_first_legal_terminal_wins_even_after_reload(hass, caplog):
    journal = await started(hass)
    with pytest.raises(ValueError):
        await journal.async_append(event("run_terminal", status="invented"))
    await journal.async_append(event("run_terminal", status="accepted_unverified"))
    reopened = module().RunJournal(hass)
    await reopened.async_append(event("run_terminal", status="failed"))
    detail = await reopened.async_run_detail("run-1")
    assert detail.summary.status == "accepted_unverified"
    assert len([row for row in detail.events if row.event_type == "run_terminal"]) == 1
    assert "duplicate terminal" in caplog.text


async def test_concurrent_terminal_publication_is_serialized(hass):
    import asyncio

    journal = await started(hass)
    await asyncio.gather(
        *(
            journal.async_append(event("run_terminal", status=status))
            for status in ["failed", "cancelled", "verified_success"]
        )
    )
    detail = await journal.async_run_detail("run-1")
    assert detail.summary.status == "failed"
    assert len(detail.events) == 2


async def test_redaction_and_bounds_apply_before_disk_and_to_reads(hass, caplog):
    journal = await started(hass)
    secrets = {
        "Authorization": "secret-auth",
        "access_token": "secret-token",
        "headers": {"X-Secret": "secret-header"},
        "password": "secret-pass",
        "raw_body": "secret-body",
    }
    await journal.async_append(
        event(
            "run_terminal",
            output_values=secrets
            | {
                "credential_ref": "weather",
                "nested": {"apiKey": "secret-key", "ok": 4},
                "text": "Authorization: Bearer secret-bearer",
                "huge": "中" * 50000,
                "many": list(range(5000)),
            },
        )
    )
    raw = (journal.directory / "runs-2026-12-01.jsonl").read_text()
    assert all(
        value not in raw + caplog.text
        for value in [
            "secret-auth",
            "secret-token",
            "secret-header",
            "secret-pass",
            "secret-body",
            "secret-key",
            "secret-bearer",
        ]
    )
    assert max(len(line.encode()) for line in raw.splitlines()) <= 32768
    output = (await journal.async_run_detail("run-1")).summary.output_values
    assert output["credential_ref"] == "weather"
    assert output["nested"]["ok"] == 4
    assert len(json.dumps(output, ensure_ascii=False).encode()) <= 16384


async def test_restart_only_recovers_orphans_once_and_keeps_steps(hass):
    journal = await started(hass)
    await journal.async_append(event("step_completed"))
    await journal.async_append(event(run="done"))
    await journal.async_append(event("run_terminal", run="done", status="partial"))
    reopened = module().RunJournal(hass)
    assert await reopened.async_recover_interrupted(NOW + timedelta(minutes=1)) == [
        "run-1"
    ]
    detail = await reopened.async_run_detail("run-1")
    assert detail.summary.status == "interrupted"
    assert detail.summary.error["reason"] == "ha_restart"
    assert detail.summary.completed_count == 1
    assert await reopened.async_recover_interrupted(NOW + timedelta(minutes=2)) == []
    assert (await reopened.async_run_detail("done")).summary.status == "partial"


async def test_ephemeral_and_parent_links_survive_restart(hass):
    journal = module().RunJournal(hass)
    item = replace(
        event(run="child"),
        workflow_id=None,
        workflow_revision=None,
        ephemeral_definition_id="ephemeral-1",
        parent_run_id="parent",
    )
    await journal.async_append(item)
    detail = await module().RunJournal(hass).async_run_detail("child")
    assert detail.summary.workflow_id is None
    assert detail.summary.ephemeral_definition_id == "ephemeral-1"
    assert detail.summary.parent_run_id == "parent"
    with pytest.raises(ValueError):
        await journal.async_append(replace(item, ephemeral_definition_id=None))


async def test_pagination_filters_and_old_detail_outside_memory_index(hass):
    journal = module().RunJournal(hass)
    journal.directory.mkdir(parents=True)
    path = journal.directory / "runs-2026-12-01.jsonl"
    # Real persisted events, avoiding hundreds of unrelated append operations.
    with path.open("w") as stream:
        for index in range(510):
            item = event(run=f"run-{index:04}", at=NOW + timedelta(microseconds=index))
            stream.write(json.dumps(item.as_dict()) + "\n")
        stream.write(
            json.dumps(event("run_terminal", run="run-0000", status="failed").as_dict())
            + "\n"
        )
    await journal.async_start()
    assert len(journal.recent) == 500
    assert len(await journal.async_recent_runs()) == 50
    first = await journal.async_recent_runs(limit=1000)
    assert len(first) == 100
    second = await journal.async_recent_runs(limit=100, before=first[-1].run_id)
    assert len(second) == 100
    assert {row.run_id for row in first}.isdisjoint(row.run_id for row in second)
    assert first[0].run_id == "run-0509"
    assert (await journal.async_run_detail("run-0000")).summary.status == "failed"
    failed = await journal.async_recent_runs(
        filters={"status": "failed", "workflow_id": WORKFLOW}
    )
    assert [row.run_id for row in failed] == ["run-0000"]
    with pytest.raises(ValueError):
        await journal.async_recent_runs(before="unknown")


async def test_local_day_retention_total_soft_cap_and_daily_cleanup(hass, monkeypatch):
    journal = module().RunJournal(hass)
    journal.directory.mkdir(parents=True)
    old = journal.directory / "runs-2026-11-01.jsonl"
    edge = journal.directory / "runs-2026-11-02.jsonl"
    recent = journal.directory / "runs-2026-11-30.jsonl"
    today = journal.directory / "runs-2026-12-01.jsonl"
    registry = journal.directory / "registry.json"
    for path in (old, edge, recent, today, registry):
        path.write_text("{}\n")
    await journal.async_cleanup_if_due(NOW)
    assert not old.exists() and edge.exists() and registry.exists()
    # A new overage on the same day must not cause a second cleanup.
    with recent.open("wb") as stream:
        stream.truncate(65 * 1024 * 1024)
    await journal.async_cleanup_if_due(NOW + timedelta(hours=1))
    assert edge.exists() and recent.exists()
    await journal.async_cleanup_if_due(NOW + timedelta(days=1))
    assert not edge.exists() and not recent.exists() and registry.exists()
    assert today.exists()
    # UTC date is still Dec 1, but local day is Dec 2.
    monkeypatch.setattr(
        dt_util, "utcnow", lambda: datetime(2026, 12, 1, 17, tzinfo=UTC)
    )
    await journal.async_append(event(run="local-day"))
    assert (journal.directory / "runs-2026-12-02.jsonl").exists()


async def test_io_failure_is_fail_open_without_fabricated_durable_facts(
    hass, monkeypatch, caplog
):
    journal = await started(hass)

    def fail(*args):
        raise OSError("secret-in-exception")

    monkeypatch.setattr(journal, "_append", fail)
    await journal.async_append(event("run_terminal"))
    assert journal.audit_health == "degraded"
    assert (await journal.async_run_detail("run-1")).summary.status == "running"
    assert "secret-in-exception" not in caplog.text
    assert "audit_degraded" in caplog.text


async def test_failed_start_write_does_not_block_later_business_facts(
    hass, monkeypatch
):
    journal = module().RunJournal(hass)
    original = journal._append
    monkeypatch.setattr(journal, "_append", lambda *_: (_ for _ in ()).throw(OSError()))
    await journal.async_append(event())
    monkeypatch.setattr(journal, "_append", original)
    await journal.async_append(event("step_completed"))
    await journal.async_append(event("run_terminal"))
    assert journal.audit_health == "degraded"
    assert await journal.async_run_detail("run-1") is None


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: secret-plain",
        "api_key='secret-quoted'",
        'token="secret-double"',
        "https://user:secret-url@example.org/path",
    ],
)
async def test_free_text_credential_patterns_are_redacted(hass, text):
    journal = await started(hass)
    await journal.async_append(event("run_terminal", result_summary=text))
    assert "secret-" not in (journal.directory / "runs-2026-12-01.jsonl").read_text()


async def test_mismatched_revision_terminal_is_not_a_legal_terminal(hass):
    journal = await started(hass)
    with pytest.raises(ValueError):
        await journal.async_append(
            replace(event("run_terminal", status="failed"), workflow_revision=4)
        )
    await journal.async_append(event("run_terminal"))
    assert (
        await journal.async_run_detail("run-1")
    ).summary.status == "verified_success"


async def test_alias_graph_output_is_cropped_without_unbounded_traversal(hass):
    calls = 0

    class GuardedList(list):
        def __getitem__(self, key):
            nonlocal calls
            calls += 1
            if calls > 1000:
                raise RuntimeError("unbounded traversal")
            return super().__getitem__(key)

    value = "ok"
    for _ in range(5):
        value = GuardedList([value] * 64)
    journal = await started(hass)
    await journal.async_append(event("run_terminal", output_values={"nested": value}))
    assert calls < 1000
    assert (
        await journal.async_run_detail("run-1")
    ).summary.status == "verified_success"


async def test_malformed_nested_trigger_is_skipped_instead_of_poisoning_query(hass):
    journal = await started(hass)
    bad = event("trigger_missed").as_dict()
    bad["payload"]["trigger"] = []
    with (journal.directory / "runs-2026-12-01.jsonl").open("a") as stream:
        stream.write(json.dumps(bad) + "\n")
    assert [row.run_id for row in await journal.async_recent_runs()] == ["run-1"]
    assert journal.audit_health == "degraded"


async def test_facts_before_first_start_do_not_become_a_terminal(hass):
    journal = module().RunJournal(hass)
    journal.directory.mkdir(parents=True)
    with (journal.directory / "runs-2026-12-01.jsonl").open("w") as stream:
        stream.write(
            json.dumps(event("run_terminal", status="failed").as_dict()) + "\n"
        )
        stream.write(json.dumps(event().as_dict()) + "\n")
    assert (await journal.async_recent_runs())[0].status == "running"
    assert (await journal.async_run_detail("run-1")).summary.status == "running"


async def test_caller_cancellation_drains_inflight_write_before_releasing_lock(
    hass, monkeypatch
):
    import asyncio
    import threading

    journal = await started(hass)
    entered = threading.Event()
    release = threading.Event()
    original = journal._append

    def slow(item):
        entered.set()
        assert release.wait(5)
        return original(item)

    monkeypatch.setattr(journal, "_append", slow)
    task = asyncio.create_task(
        journal.async_append(event("run_terminal", status="failed"))
    )
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    try:
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (await journal.async_run_detail("run-1")).summary.status == "failed"


async def test_size_cleanup_removes_evicted_summaries_from_recent(hass, monkeypatch):
    yesterday = NOW - timedelta(days=1)
    monkeypatch.setattr(dt_util, "utcnow", lambda: yesterday)
    journal = await started(hass, at=yesterday)
    path = journal.directory / "runs-2026-11-30.jsonl"
    with path.open("ab") as stream:
        stream.truncate(65 * 1024 * 1024)
    monkeypatch.setattr(dt_util, "utcnow", lambda: NOW)
    await journal.async_cleanup_if_due(NOW)
    assert not path.exists()
    assert journal.recent == ()


@pytest.mark.parametrize(
    "text",
    [
        '{"Authorization": "secret-json"}',
        '{"headers": {"X-Private": "secret-header-text"}}',
    ],
)
async def test_embedded_raw_credential_json_is_not_persisted(hass, text):
    journal = await started(hass)
    await journal.async_append(event("run_terminal", result_summary=text))
    assert "secret-" not in (journal.directory / "runs-2026-12-01.jsonl").read_text()
