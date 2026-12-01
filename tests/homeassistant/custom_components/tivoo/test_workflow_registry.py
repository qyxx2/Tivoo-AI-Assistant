"""Registry authority and stale start guards."""

from dataclasses import replace

import pytest
from test_workflow_persistence import _snapshot


def test_snapshot_is_immutable_and_stale_revision_is_not_runnable():
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    snapshot = _snapshot(1)
    registry = WorkflowRegistry(snapshot)
    wid = next(iter(snapshot.workflows))
    assert registry.is_runnable(wid, 1)
    assert not registry.is_runnable(wid, 2)
    assert not registry.is_runnable("missing", 1)
    with pytest.raises(TypeError):
        registry.snapshot.workflows[wid] = replace(registry.get(wid), enabled=False)
    disabled = replace(
        snapshot, workflows={wid: replace(registry.get(wid), enabled=False)}
    )
    assert not WorkflowRegistry(disabled).is_runnable(wid, 1)
    completed = replace(
        snapshot, workflows={wid: replace(registry.get(wid), lifecycle="completed")}
    )
    assert not WorkflowRegistry(completed).is_runnable(wid, 1)
    assert WorkflowRegistry(completed).is_runnable(wid, 1, manual=True)
