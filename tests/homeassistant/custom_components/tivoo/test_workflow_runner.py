"""B7 real Script execution: gates, pinned facts and cancellation boundaries."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from custom_components.tivoo.workflows.catalog import CapabilityCatalog
from custom_components.tivoo.workflows.journal import RunJournal
from custom_components.tivoo.workflows.models import (
    RegistrySnapshotV1,
    WorkflowDefinitionV1,
)
from custom_components.tivoo.workflows.registry import WorkflowRegistry
from test_workflow_catalog import make_catalogs
from test_workflow_compiler import manifest
from test_workflow_persistence import _workflow
from test_workflow_validation import candidate


async def setup_runner(hass, tmp_path, *, steps=None, service=False, **kwargs):
    from custom_components.tivoo.workflows.runner import WorkflowRunner

    hass.config.config_dir = str(tmp_path)
    bindings, _, _ = make_catalogs(hass)
    import voluptuous as vol
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest
    from homeassistant.helpers import config_validation as cv

    qualified = manifest()
    qualified = RuntimeExecutorManifest(
        [
            *qualified._records.values(),
            replace(qualified.get("HA-SCRIPT-01"), capability_id="HA-SCRIPT-10"),
        ],
        policies=qualified._policies,
    )
    hass.services.async_register(
        "light",
        "turn_off",
        lambda call: None,
        schema=vol.Schema(
            {vol.Optional("entity_id"): cv.entity_ids, vol.Optional("level"): int}
        ),
    )
    catalog = CapabilityCatalog(qualified, bindings)
    data = await candidate(catalog) if service else _workflow().as_dict()
    if steps is not None:
        data["steps"] = steps
    definition = WorkflowDefinitionV1.from_dict(data)
    registry = WorkflowRegistry(
        RegistrySnapshotV1(
            1, 1, {definition.workflow_id: definition}, {}, {}, definition.updated_at
        )
    )
    journal = RunJournal(hass)
    await journal.async_start()
    runner = WorkflowRunner(hass, registry, catalog, journal, **kwargs)
    await runner.async_start()
    return runner, registry, journal, bindings


async def finish(runner, journal, result):
    await runner.async_wait(result.run_id)
    detail = await journal.async_run_detail(result.run_id)
    assert len([e for e in detail.events if e.event_type == "run_terminal"]) == 1
    return detail


async def test_return_and_idempotency_restart(hass, tmp_path):
    runner, registry, journal, bindings = await setup_runner(hass, tmp_path)
    try:
        request = str(uuid4())
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=request,
            trigger_snapshot={"type": "manual"},
        )
        detail = await finish(runner, journal, result)
        assert detail.summary.status == "verified_success"
        assert detail.summary.output_values == {"ok": True}
        retry = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=request,
            trigger_snapshot={"type": "manual"},
        )
        assert retry.run_id == result.run_id
        await runner.async_close()
        from custom_components.tivoo.workflows.runner import WorkflowRunner

        runner = WorkflowRunner(hass, registry, runner.catalog, journal)
        await runner.async_start()
        retry = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=request,
            trigger_snapshot={"type": "manual"},
        )
        assert retry.run_id == result.run_id
        with pytest.raises(Exception, match="idempotency_conflict"):
            await runner.async_run_workflow(
                _workflow().workflow_id,
                request_id=request,
                trigger_snapshot={"type": "manual", "source": "other"},
            )
    finally:
        await runner.async_close()
        bindings.async_close()


@pytest.mark.parametrize(
    "gate,code",
    [
        ("missing", "not_found"),
        ("disabled", "workflow_disabled"),
        ("stale", "revision_conflict"),
        ("binding", "binding_missing"),
    ],
)
async def test_admission_rejects_without_run(hass, tmp_path, gate, code):
    runner, registry, journal, bindings = await setup_runner(
        hass, tmp_path, service=True
    )
    workflow = _workflow()
    if gate == "disabled":
        registry._snapshot = replace(
            registry.snapshot,
            workflows={
                workflow.workflow_id: replace(
                    registry.get(workflow.workflow_id), enabled=False
                )
            },
        )
    if gate == "binding":
        hass.states.async_remove("light.study")
    try:
        with pytest.raises(Exception, match=code):
            await runner.async_run_workflow(
                "absent" if gate == "missing" else workflow.workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={
                    "type": "manual",
                    **({"revision": 9} if gate == "stale" else {}),
                },
            )
        assert await journal.async_recent_runs() == []
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_active_pins_revision_and_busy_cancel_delay(hass, tmp_path):
    runner, registry, journal, bindings = await setup_runner(
        hass,
        tmp_path,
        steps=[
            {"step_id": "pause", "type": "delay", "seconds": 3600},
            {"step_id": "done", "type": "return", "values": {}},
        ],
    )
    try:
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await asyncio.sleep(0.02)
        old = runner.active_runs[result.run_id]
        from custom_components.tivoo.workflows.command import WorkflowCommandService
        from custom_components.tivoo.workflows.persistence import (
            RegistryPersistenceAdapter,
        )

        persistence = RegistryPersistenceAdapter(hass)
        await persistence.async_commit(registry.snapshot)

        async def validate(definition):
            await runner.async_validate_definition(definition)
            return definition

        commands = WorkflowCommandService(registry, persistence, validator=validate)
        changed = await commands.async_update(
            old.workflow_id, 1, {"name": "new"}, str(uuid4()), "control_center"
        )
        assert changed.committed_revision == 2
        assert (await persistence.async_load()).workflows[old.workflow_id].name == "new"
        assert old.definition.name == "persisted"
        assert (
            old.definition_hash
            == (await journal.async_run_detail(result.run_id))
            .events[0]
            .payload["definition_hash"]
        )
        with pytest.raises(Exception, match="workflow_busy"):
            await runner.async_run_workflow(
                old.workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
        assert old.definition.revision == 1
        await runner.async_cancel(result.run_id, str(uuid4()))
        detail = await finish(runner, journal, result)
        assert detail.summary.status == "cancelled"
        assert detail.summary.workflow_revision == 1
        assert not any(e.step_id == "done" for e in detail.events)
    finally:
        await runner.async_close()
        bindings.async_close()


@pytest.mark.parametrize(
    "failure,status", [(False, "accepted_unverified"), (True, "partial")]
)
async def test_service_acceptance_and_partial(hass, tmp_path, failure, status):
    steps = [
        {
            "step_id": "off",
            "type": "ha_service",
            "service_binding_id": "svc",
            "target_binding_ids": ["target"],
            "data": {"level": 1},
        }
    ]
    if failure:
        steps.append({"step_id": "bad", "type": "delay", "seconds": "{{ 90000 }}"})
    runner, _, journal, bindings = await setup_runner(
        hass, tmp_path, steps=steps, service=True
    )
    try:
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        detail = await finish(runner, journal, result)
        assert detail.summary.status == status
        assert any(
            e.step_id == "off" and e.event_type == "step_completed"
            for e in detail.events
        )
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_timeout_and_condition_abort_not_success(hass, tmp_path):
    for steps, kwargs, category in [
        (
            [{"step_id": "pause", "type": "delay", "seconds": 3600}],
            {"lifecycle_seconds": 0.02},
            "timeout",
        ),
        (
            [{"step_id": "guard", "type": "condition", "template": "{{ false }}"}],
            {},
            "execution",
        ),
    ]:
        runner, _, journal, bindings = await setup_runner(
            hass, tmp_path, steps=steps, **kwargs
        )
        try:
            result = await runner.async_run_workflow(
                _workflow().workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
            detail = await finish(runner, journal, result)
            assert detail.summary.status == "failed"
            assert detail.summary.error["category"] == category
        finally:
            await runner.async_close()
            bindings.async_close()


async def test_ephemeral_and_ancestry(hass, tmp_path):
    runner, _, journal, bindings = await setup_runner(hass, tmp_path)
    try:
        result = await runner.async_run_ephemeral(
            _workflow(), task_session_id=str(uuid4()), request_id=str(uuid4())
        )
        detail = await finish(runner, journal, result)
        assert detail.summary.workflow_id is None
        assert detail.summary.ephemeral_definition_id
        for ancestry in [
            (_workflow().workflow_id,),
            tuple(str(uuid4()) for _ in range(8)),
        ]:
            with pytest.raises(Exception, match="subworkflow_ancestry"):
                await runner.async_run_workflow(
                    _workflow().workflow_id,
                    request_id=str(uuid4()),
                    trigger_snapshot={"type": "manual"},
                    ancestry=ancestry,
                )
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_runtime_qualified_runner_readback_and_close(hass, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from custom_components.tivoo.workflows import runtime as module
    from custom_components.tivoo.workflows.persistence import RegistryPersistenceAdapter

    qualified = manifest()
    records = [
        *qualified._records.values(),
        replace(qualified.get("HA-SCRIPT-01"), capability_id="HA-SCRIPT-10"),
    ]

    async def load(hass):
        return SimpleNamespace(runtime=SimpleNamespace(values=lambda: records))

    monkeypatch.setattr(module, "async_load_qualification", load)
    hass.config.config_dir = str(tmp_path)
    workflow = _workflow()
    await RegistryPersistenceAdapter(hass).async_commit(
        RegistrySnapshotV1(
            1, 1, {workflow.workflow_id: workflow}, {}, {}, workflow.updated_at
        )
    )
    runtime = module.WorkflowRuntime(hass)
    await runtime.async_start()
    try:
        assert runtime.component_status["runner"] == "available"
        result = await runtime.runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await runtime.runner.async_wait(result.run_id)
        view = await runtime.read_service.async_get(workflow.workflow_id)
        assert view["recent_run_summary"]["status"] == "verified_success"
        assert view["active_run_count"] == 0
        assert view["next_run_at"] is None
        assert runtime.component_status["scheduler"] == "unavailable"
    finally:
        await runtime.async_close()
    assert not hass.services.has_service("tivoo", "workflow_leaf")


@pytest.mark.parametrize("operation", ["cancel", "delete"])
async def test_cancel_issued_service_settles_before_next_step(
    hass, tmp_path, operation
):
    runner, _, journal, bindings = await setup_runner(hass, tmp_path, service=True)
    import voluptuous as vol
    from homeassistant.helpers import config_validation as cv

    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(call):
        entered.set()
        await release.wait()
        hass.states.async_set("light.study", "off")

    hass.services.async_register(
        "light",
        "turn_off",
        handler,
        schema=vol.Schema(
            {vol.Optional("entity_id"): cv.entity_ids, vol.Optional("level"): int}
        ),
    )
    # Service schemas include handler closure identity: rebind from current facts.
    data = await candidate(runner.catalog)
    data["steps"].append({"step_id": "must_not_run", "type": "return", "values": {}})
    workflow = WorkflowDefinitionV1.from_dict(data)
    runner.registry._snapshot = replace(
        runner.registry.snapshot, workflows={workflow.workflow_id: workflow}
    )
    try:
        result = await runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await asyncio.wait_for(entered.wait(), 2)
        if operation == "delete":
            from custom_components.tivoo.workflows.command import WorkflowCommandService
            from custom_components.tivoo.workflows.persistence import (
                RegistryPersistenceAdapter,
            )

            persistence = RegistryPersistenceAdapter(hass)
            await persistence.async_commit(runner.registry.snapshot)
            commands = WorkflowCommandService(
                runner.registry, persistence, cancel_active=runner.async_cancel_workflow
            )
            await commands.async_delete(
                workflow.workflow_id, 1, str(uuid4()), "control_center"
            )
            assert (
                workflow.workflow_id not in (await persistence.async_load()).workflows
            )
            with pytest.raises(Exception, match="not_found"):
                await runner.async_run_workflow(
                    workflow.workflow_id,
                    request_id=str(uuid4()),
                    trigger_snapshot={"type": "manual"},
                )
        else:
            await runner.async_cancel(result.run_id, str(uuid4()))
        assert result.run_id in runner.active_runs
        release.set()
        detail = await finish(runner, journal, result)
        assert detail.summary.status == "partial"
        assert hass.states.get("light.study").state == "off"
        assert any(
            e.step_id == "off" and e.event_type == "step_completed"
            for e in detail.events
        )
        assert not any(e.step_id == "must_not_run" for e in detail.events)
    finally:
        release.set()
        await runner.async_close()
        bindings.async_close()


async def test_admission_race_delete_while_validation_yields(hass, tmp_path):
    runner, registry, journal, bindings = await setup_runner(hass, tmp_path)
    original = runner.compiler.async_validate

    async def deleting(compiled):
        registry._snapshot = replace(registry.snapshot, workflows={})
        return await original(compiled)

    runner.compiler.async_validate = deleting
    try:
        with pytest.raises(Exception, match="revision_conflict"):
            await runner.async_run_workflow(
                _workflow().workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
        assert await journal.async_recent_runs() == []
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_hard_timeout_is_not_extended_by_parallel_delay(hass, tmp_path):
    runner, _, journal, bindings = await setup_runner(
        hass,
        tmp_path,
        lifecycle_seconds=0.03,
        steps=[
            {
                "step_id": "parallel",
                "type": "parallel",
                "branches": [
                    [{"step_id": "one", "type": "delay", "seconds": 100}],
                    [{"step_id": "two", "type": "delay", "seconds": 100}],
                ],
            }
        ],
    )
    try:
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await asyncio.wait_for(runner.async_wait(result.run_id), 2)
        detail = await journal.async_run_detail(result.run_id)
        assert detail.summary.status == "failed"
        assert detail.summary.error == {"category": "timeout"}
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_audit_failure_does_not_prevent_execution(hass, tmp_path, monkeypatch):
    runner, _, journal, bindings = await setup_runner(hass, tmp_path)

    def failing(event):
        raise OSError("private filesystem error")

    monkeypatch.setattr(journal, "_append", failing)
    try:
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await runner.async_wait(result.run_id)
        assert not runner.active_runs
        assert journal.audit_health == "degraded"
    finally:
        await runner.async_close()
        bindings.async_close()


@pytest.mark.parametrize(
    "observed,status", [("off", "verified_success"), ("on", "partial")]
)
async def test_postcondition_uses_real_pinned_state(hass, tmp_path, observed, status):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest

    runner, registry, journal, bindings = await setup_runner(
        hass, tmp_path, service=True
    )
    qualified = runner.catalog.manifest
    policies = dict(qualified._policies)
    policies["HA-SCRIPT-07"] = replace(
        policies["HA-SCRIPT-07"], postcondition_modes=("state_equals",)
    )
    runner.catalog.manifest = RuntimeExecutorManifest(
        qualified._records.values(), policies=policies
    )
    workflow = registry.get(_workflow().workflow_id)
    svc, target = workflow.capability_bindings
    svc = replace(
        svc,
        verification={
            "mode": "state_equals",
            "entity_binding_id": "target",
            "expected": "off",
        },
    )
    workflow = replace(workflow, capability_bindings=(svc, target))
    registry._snapshot = replace(
        registry.snapshot, workflows={workflow.workflow_id: workflow}
    )
    hass.states.async_set("light.study", observed)
    try:
        result = await runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        detail = await finish(runner, journal, result)
        assert detail.summary.status == status
        step = next(e for e in detail.events if e.step_id == "off")
        assert step.payload["verification"]["observed"] == observed
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_voice_failure_cannot_rewrite_business_terminal(hass, tmp_path):
    from homeassistant.util import dt as dt_util

    runner, _, journal, bindings = await setup_runner(hass, tmp_path)
    try:
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        detail = await finish(runner, journal, result)
        start = detail.events[0]
        await journal.async_append(
            replace(
                start,
                event_id=uuid4().hex,
                event_type="announcement_linked",
                occurred_at=dt_util.utcnow().isoformat(),
                payload={
                    "voice_event_id": str(uuid4()),
                    "requested_policy": {"status": "failed"},
                },
            )
        )
        assert (
            await journal.async_run_detail(result.run_id)
        ).summary.status == "verified_success"
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_runtime_shutdown_during_wait_is_interrupted(hass, tmp_path):
    runner, _, journal, bindings = await setup_runner(
        hass,
        tmp_path,
        steps=[
            {
                "step_id": "waiting",
                "type": "wait_template",
                "template": "{{ false }}",
                "timeout_seconds": 3600,
                "continue_on_timeout": False,
            }
        ],
    )
    result = await runner.async_run_workflow(
        _workflow().workflow_id,
        request_id=str(uuid4()),
        trigger_snapshot={"type": "manual"},
    )
    await asyncio.sleep(0.02)
    await runner.async_close()
    assert (
        await journal.async_run_detail(result.run_id)
    ).summary.status == "interrupted"
    bindings.async_close()


async def test_wait_timeout_is_failed_not_verified(hass, tmp_path):
    runner, _, journal, bindings = await setup_runner(
        hass,
        tmp_path,
        steps=[
            {
                "step_id": "waiting",
                "type": "wait_template",
                "template": "{{ false }}",
                "timeout_seconds": 1,
                "continue_on_timeout": False,
            }
        ],
    )
    try:
        result = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        detail = await finish(runner, journal, result)
        assert detail.summary.status == "failed"
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_request_index_24h_and_2048_restart_bound(hass, tmp_path):
    import json
    from datetime import timedelta

    from custom_components.tivoo.workflows.catalog import schema_hash
    from custom_components.tivoo.workflows.journal import RunJournalEventV1
    from custom_components.tivoo.workflows.runner import WorkflowRunner
    from homeassistant.util import dt as dt_util

    runner, registry, journal, bindings = await setup_runner(hass, tmp_path)
    await runner.async_close()
    workflow = _workflow()
    trigger = {"type": "manual"}
    digest = schema_hash(
        {
            "operation": "run",
            "target": workflow.workflow_id,
            "trigger": trigger,
            "task_session_id": None,
            "ancestry": [],
            "parent_run_id": None,
        }
    )
    now = dt_util.utcnow()
    events = []
    for i in range(2050):
        stamp = (now - timedelta(seconds=3000 - i)).isoformat()
        start = RunJournalEventV1(
            event_id=str(uuid4()),
            event_type="run_started",
            occurred_at=stamp,
            run_id=f"run-{i}",
            workflow_id=workflow.workflow_id,
            workflow_revision=1,
            payload={
                "workflow_name_snapshot": "test",
                "trigger": trigger,
                "request_id": f"req-{i}",
                "operation": "run",
                "payload_hash": digest,
                "definition_hash": "hash",
                "started_at": stamp,
            },
        )
        events.extend(
            [
                start.as_dict(),
                replace(
                    start,
                    event_id=str(uuid4()),
                    event_type="run_terminal",
                    payload={"status": "verified_success", "finished_at": stamp},
                ).as_dict(),
            ]
        )
    old = replace(
        start,
        event_id=str(uuid4()),
        run_id="expired",
        occurred_at=(now - timedelta(hours=25)).isoformat(),
        payload={
            **start.payload,
            "request_id": "expired",
            "started_at": (now - timedelta(hours=25)).isoformat(),
        },
    )
    events.extend(
        [
            old.as_dict(),
            replace(
                old,
                event_id=str(uuid4()),
                event_type="run_terminal",
                payload={"status": "verified_success", "finished_at": old.occurred_at},
            ).as_dict(),
        ]
    )
    path = (
        journal.directory
        / f"runs-{now.astimezone(journal._timezone).date().isoformat()}.jsonl"
    )

    def seed():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    await hass.async_add_executor_job(seed)
    runner = WorkflowRunner(hass, registry, runner.catalog, journal)
    await runner.async_start()
    try:
        retry = await runner.async_run_workflow(
            workflow.workflow_id, request_id="req-2049", trigger_snapshot=trigger
        )
        assert retry.run_id == "run-2049"
        first = await runner.async_run_workflow(
            workflow.workflow_id, request_id="req-0", trigger_snapshot=trigger
        )
        assert first.run_id != "run-0"
        await runner.async_wait(first.run_id)
        expired = await runner.async_run_workflow(
            workflow.workflow_id, request_id="expired", trigger_snapshot=trigger
        )
        assert expired.run_id != "expired"
        await runner.async_wait(expired.run_id)
        assert len(runner._requests) == 2048
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_owner_terminal_qualification_required(hass, tmp_path):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest

    runner, _, journal, bindings = await setup_runner(hass, tmp_path)
    old = runner.catalog.manifest
    runner.catalog.manifest = RuntimeExecutorManifest(
        [r for key, r in old._records.items() if key != "HA-SCRIPT-10"],
        policies=old._policies,
    )
    try:
        with pytest.raises(Exception, match="qualification_unavailable"):
            await runner.async_run_workflow(
                _workflow().workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
        assert await journal.async_recent_runs() == []
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_static_subworkflow_self_cycle_rejected(hass, tmp_path):
    from custom_components.tivoo.workflows.models import CapabilityBindingV1

    runner, registry, journal, bindings = await setup_runner(hass, tmp_path)
    workflow = _workflow()
    binding = CapabilityBindingV1(
        "self",
        f"subworkflow:{workflow.workflow_id}@1",
        "1",
        "subworkflow",
        "HA-SCRIPT-08",
        f"{workflow.workflow_id}@1",
        "schema",
        None,
        (),
        "read_only",
        None,
        workflow.updated_at,
    )
    data = workflow.as_dict()
    data["capability_bindings"] = [binding.as_dict()]
    data["steps"] = [
        {
            "step_id": "child",
            "type": "subworkflow",
            "capability_binding_id": "self",
            "args": {},
        }
    ]
    workflow = WorkflowDefinitionV1.from_dict(data)
    registry._snapshot = replace(
        registry.snapshot, workflows={workflow.workflow_id: workflow}
    )
    try:
        with pytest.raises(Exception, match="subworkflow_ancestry"):
            await runner.async_run_workflow(
                workflow.workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
        assert await journal.async_recent_runs() == []
    finally:
        await runner.async_close()
        bindings.async_close()


@pytest.mark.parametrize("cancel_first", [False, True])
async def test_hard_deadline_releases_owner_with_issued_outcome_unknown(
    hass, tmp_path, cancel_first
):
    import voluptuous as vol
    from homeassistant.helpers import config_validation as cv

    runner, registry, journal, bindings = await setup_runner(
        hass, tmp_path, service=True, lifecycle_seconds=0.03
    )
    release = asyncio.Event()

    async def blocked(call):
        await release.wait()

    hass.services.async_register(
        "light",
        "turn_off",
        blocked,
        schema=vol.Schema(
            {vol.Optional("entity_id"): cv.entity_ids, vol.Optional("level"): int}
        ),
    )
    workflow = WorkflowDefinitionV1.from_dict(await candidate(runner.catalog))
    registry._snapshot = replace(
        registry.snapshot, workflows={workflow.workflow_id: workflow}
    )
    try:
        result = await runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        if cancel_first:
            await asyncio.sleep(0.01)
            await runner.async_cancel(result.run_id, str(uuid4()))
        task = runner.active_runs[result.run_id].task
        await asyncio.wait({task}, timeout=0.3)
        assert task.done(), "hard deadline must release an issued native service owner"
        detail = await journal.async_run_detail(result.run_id)
        assert detail.summary.status == "failed"
        assert detail.summary.error["category"] == "timeout"
        step = next(e for e in detail.events if e.step_id == "off")
        assert step.payload["partial_output"] == {"issued": True, "outcome": "unknown"}
    finally:
        release.set()
        await runner.async_close()
        bindings.async_close()


async def install_service(runner, verification=None, parallel=False):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest

    data = await candidate(runner.catalog)
    if parallel:
        data["steps"] = [
            {
                "step_id": "parallel",
                "type": "parallel",
                "branches": [
                    data["steps"],
                    [{"step_id": "delay", "type": "delay", "seconds": 3600}],
                ],
            }
        ]
    if verification:
        manifest = runner.catalog.manifest
        policies = dict(manifest._policies)
        policies["HA-SCRIPT-07"] = replace(
            policies["HA-SCRIPT-07"], postcondition_modes=(verification["mode"],)
        )
        runner.catalog.manifest = RuntimeExecutorManifest(
            manifest._records.values(), policies=policies
        )
        data["capability_bindings"][0]["verification"] = verification
    workflow = WorkflowDefinitionV1.from_dict(data)
    runner.registry._snapshot = replace(
        runner.registry.snapshot, workflows={workflow.workflow_id: workflow}
    )
    return workflow


async def test_cancel_parallel_stops_wait_after_issued_service_settles(hass, tmp_path):
    import voluptuous as vol
    from homeassistant.helpers import config_validation as cv

    runner, _, journal, bindings = await setup_runner(hass, tmp_path, service=True)
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(call):
        entered.set()
        await release.wait()

    hass.services.async_register(
        "light",
        "turn_off",
        handler,
        schema=vol.Schema(
            {vol.Optional("entity_id"): cv.entity_ids, vol.Optional("level"): int}
        ),
    )
    workflow = await install_service(runner, parallel=True)
    try:
        result = await runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await entered.wait()
        await runner.async_cancel(result.run_id, str(uuid4()))
        release.set()
        task = runner.active_runs[result.run_id].task
        await asyncio.wait({task}, timeout=0.3)
        assert task.done(), "settled service must release cancellable sibling wait"
        detail = await journal.async_run_detail(result.run_id)
        assert detail.summary.status == "partial"
        assert any(
            e.event_type == "step_completed" and e.step_id == "off"
            for e in detail.events
        )
    finally:
        release.set()
        await runner.async_close()
        bindings.async_close()


async def test_result_postcondition_cannot_verify_missing_evidence(hass, tmp_path):
    runner, _, journal, bindings = await setup_runner(hass, tmp_path, service=True)
    workflow = await install_service(runner, verification={"mode": "result_equals"})
    try:
        with pytest.raises(Exception, match="postcondition_invalid"):
            await runner.async_run_workflow(
                workflow.workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
        assert await journal.async_recent_runs() == []
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_unavailable_postcondition_preserves_accepted_step_fact(hass, tmp_path):
    import voluptuous as vol
    from homeassistant.helpers import config_validation as cv

    runner, _, journal, bindings = await setup_runner(hass, tmp_path, service=True)

    async def handler(call):
        hass.states.async_remove("light.study")

    hass.services.async_register(
        "light",
        "turn_off",
        handler,
        schema=vol.Schema(
            {vol.Optional("entity_id"): cv.entity_ids, vol.Optional("level"): int}
        ),
    )
    workflow = await install_service(
        runner,
        verification={
            "mode": "state_equals",
            "entity_binding_id": "target",
            "expected": "off",
        },
    )
    try:
        result = await runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        detail = await finish(runner, journal, result)
        assert detail.summary.status == "partial"
        step = next(e for e in detail.events if e.step_id == "off")
        assert step.event_type == "step_completed"
        assert step.payload["verification"]["status"] == "unverified"
        assert step.payload["status"] == "accepted_unverified"
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_restart_recovery_without_qualification(hass, tmp_path, monkeypatch):
    from custom_components.tivoo.workflows import runtime as module
    from custom_components.tivoo.workflows.journal import RunJournalEventV1
    from custom_components.tivoo.workflows.persistence import RegistryPersistenceAdapter
    from homeassistant.util import dt as dt_util

    runner, registry, journal, bindings = await setup_runner(hass, tmp_path)
    await runner.async_close()
    bindings.async_close()
    await RegistryPersistenceAdapter(hass).async_commit(registry.snapshot)
    stamp = dt_util.utcnow().isoformat()
    await journal.async_append(
        RunJournalEventV1(
            event_id=str(uuid4()),
            event_type="run_started",
            occurred_at=stamp,
            run_id="crashed",
            workflow_id=_workflow().workflow_id,
            workflow_revision=1,
            payload={
                "workflow_name_snapshot": "test",
                "trigger": {"type": "manual"},
                "definition_hash": "hash",
                "started_at": stamp,
            },
        )
    )

    async def missing(hass):
        raise OSError("missing qualification")

    monkeypatch.setattr(module, "async_load_qualification", missing)
    runtime = module.WorkflowRuntime(hass)
    try:
        await runtime.async_start()
        assert runtime.runner is None
        assert (
            await runtime.run_journal.async_run_detail("crashed")
        ).summary.status == "interrupted"
    finally:
        await runtime.async_close()


async def test_committed_action_edit_does_not_change_active_script(hass, tmp_path):
    from custom_components.tivoo.workflows.command import WorkflowCommandService
    from custom_components.tivoo.workflows.persistence import RegistryPersistenceAdapter

    runner, registry, journal, bindings = await setup_runner(
        hass,
        tmp_path,
        steps=[
            {
                "step_id": "gate",
                "type": "wait_template",
                "template": "{{ is_state('sensor.gate', 'open') }}",
                "timeout_seconds": 60,
                "continue_on_timeout": False,
            },
            {"step_id": "value", "type": "return", "values": {"version": "old"}},
        ],
    )

    async def validate(definition):
        await runner.async_validate_definition(definition)
        return definition

    persistence = RegistryPersistenceAdapter(hass)
    await persistence.async_commit(registry.snapshot)
    commands = WorkflowCommandService(registry, persistence, validator=validate)
    try:
        first = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        await asyncio.sleep(0.02)
        record = runner.active_runs[first.run_id]
        pinned_hash = record.definition_hash
        data = record.definition.as_dict()
        data["steps"] = [
            {"step_id": "value", "type": "return", "values": {"version": "new"}}
        ]
        committed = await commands.async_update(
            record.workflow_id,
            1,
            WorkflowDefinitionV1.from_dict(data),
            str(uuid4()),
            "control_center",
        )
        assert committed.committed_revision == 2
        assert (await persistence.async_load()).workflows[
            record.workflow_id
        ].revision == 2
        hass.states.async_set("sensor.gate", "open")
        old = await finish(runner, journal, first)
        assert old.summary.output_values == {"version": "old"}
        assert old.summary.workflow_revision == 1
        assert old.events[0].payload["definition_hash"] == pinned_hash
        second = await runner.async_run_workflow(
            record.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        new = await finish(runner, journal, second)
        assert new.summary.output_values == {"version": "new"}
        assert new.summary.workflow_revision == 2
        assert new.events[0].payload["definition_hash"] != pinned_hash
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_active_request_retry_survives_recent_index_eviction(hass, tmp_path):
    runner, _, _journal, bindings = await setup_runner(
        hass, tmp_path, steps=[{"step_id": "delay", "type": "delay", "seconds": 3600}]
    )
    request = str(uuid4())
    try:
        first = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=request,
            trigger_snapshot={"type": "manual"},
        )
        runner._requests.clear()  # model the recent bounded index evicting this active ID
        retry = await runner.async_run_workflow(
            _workflow().workflow_id,
            request_id=request,
            trigger_snapshot={"type": "manual"},
        )
        assert retry.run_id == first.run_id
        with pytest.raises(Exception, match="idempotency_conflict"):
            await runner.async_run_workflow(
                _workflow().workflow_id,
                request_id=request,
                trigger_snapshot={"type": "manual", "source": "other"},
            )
    finally:
        await runner.async_close()
        bindings.async_close()


async def test_automatic_busy_records_missed_without_start(hass, tmp_path):
    """Automatic busy admission must emit a nullable-run missed fact."""
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    runner, registry, journal, bindings = await setup_runner(
        hass, tmp_path, steps=[{"step_id": "wait", "type": "delay", "seconds": 60}]
    )
    workflow = next(iter(registry.snapshot.workflows.values()))
    try:
        active = await runner.async_run_workflow(
            workflow.workflow_id,
            request_id=str(uuid4()),
            trigger_snapshot={"type": "manual"},
        )
        with pytest.raises(WorkflowCommandError, match="workflow_busy"):
            await runner.async_run_workflow(
                workflow.workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={
                    "type": "once_at",
                    "revision": workflow.revision,
                    "scheduled_at": "2026-12-01T12:00:00+00:00",
                },
            )
        rows = await journal.async_recent_runs()
        assert len(rows) == 2
        assert sum(row.status == "missed" for row in rows) == 1
        async with journal._lock:
            events = await hass.async_add_executor_job(lambda: list(journal._events()))
        missed = [e for e in events if e.event_type == "trigger_missed"]
        assert len(missed) == 1
        assert missed[0].run_id is None
        assert missed[0].payload["reason"] == "busy"
        assert sum(e.event_type == "run_started" for e in events) == 1
        await runner.async_cancel(active.run_id, str(uuid4()))
    finally:
        await runner.async_close()
        bindings.async_close()
