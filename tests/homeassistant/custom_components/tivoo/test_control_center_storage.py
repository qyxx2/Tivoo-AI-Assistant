"""B5 JSONL history contracts, including runtime failure isolation."""

import asyncio
import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from custom_components.tivoo.control_center import ControlCenterRuntime
from custom_components.tivoo.control_center.models import ConversationEvent, ToolRecord
from custom_components.tivoo.control_center.observer import ControlCenterObserver
from custom_components.tivoo.control_center.storage import TurnHistoryStore
from homeassistant.util import dt as dt_util

NOW = datetime(2026, 11, 26, 18, tzinfo=UTC)


def summary(index=0, **changes):
    observer = ControlCenterObserver()
    turn_id = f"turn-{index:04}"
    observer.begin_turn(turn_id, "session", parent_turn_id=None, is_followup=False)
    observer.speech_started(turn_id, mono=1, started_at=NOW - timedelta(seconds=index))
    return replace(observer.terminate(turn_id, "cancelled", mono=2), **changes)


@pytest.fixture
async def store(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    await hass.config.async_set_time_zone("Asia/Shanghai")
    with patch.object(dt_util, "utcnow", return_value=NOW):
        yield TurnHistoryStore(hass)


def path_for(hass, day="2026-11-27"):
    from pathlib import Path

    return Path(hass.config.path("tivoo", "control-center", f"turns-{day}.jsonl"))


async def test_append_round_trip_utc_local_day_and_executor(store, hass):
    await store.async_start()
    record = summary(
        events=(
            ConversationEvent(offset_ms=1, kind="tool", source="qwen", text="打开灯"),
        ),
        tools=(
            ToolRecord(
                tool_call_id="q1",
                source="qwen",
                internal_name="HassTurnOn",
                display_text="打开灯",
                result="success",
                targets=("light.room",),
            ),
        ),
    )
    main_thread = threading.get_ident()
    original = type(record).to_dict
    threads = []

    def encode(self):
        threads.append(threading.get_ident())
        return original(self)

    with patch.object(type(record), "to_dict", encode):
        await store.async_append(record)
    assert threads and all(t != main_thread for t in threads)
    lines = await hass.async_add_executor_job(path_for(hass).read_text)
    assert len(lines.splitlines()) == 1
    assert json.loads(lines)["started_at"] == record.started_at.isoformat()
    reloaded = TurnHistoryStore(hass)
    await reloaded.async_start()
    assert reloaded.recent() == (record,)
    assert await reloaded.async_query() == [record]


async def test_recent_200_and_disk_pagination(store, hass):
    await store.async_start()
    await asyncio.gather(*(store.async_append(summary(i)) for i in range(230)))
    assert [r.turn_id for r in store.recent()] == [
        summary(i).turn_id for i in range(200)
    ]
    assert len(store.recent(999)) == 200
    assert store.recent(0) == ()
    assert len(await store.async_query()) == 50
    assert len(await store.async_query(limit=999)) == 100
    assert await store.async_query(limit=0) == []
    page = await store.async_query(before="turn-0199", limit=100)
    assert [r.turn_id for r in page] == [summary(i).turn_id for i in range(200, 230)]
    reloaded = TurnHistoryStore(hass)
    await reloaded.async_start()
    assert reloaded.recent() == store.recent()
    assert await reloaded.async_query(before="turn-0199", limit=100) == page
    assert await store.async_query(before="missing") == []


async def test_filters_use_structured_facts_and_search_only_display_fields(store):
    await store.async_start()
    local = summary(
        0,
        route="local",
        status="success",
        user_text="关闭 LAMP",
        assistant_text="完成",
        events=(
            ConversationEvent(
                offset_ms=1, kind="user", source="sherpa", text="关闭 LAMP"
            ),
        ),
    )
    qwen = summary(
        1,
        route="qwen",
        status="failed",
        user_text="local success",
        assistant_text="Sunny",
        tools=(
            ToolRecord(
                tool_call_id="secret-id",
                source="qwen",
                internal_name="hidden-name",
                display_text="查看 Weather",
                result="failed",
            ),
        ),
    )
    interrupted = summary(2, route="local", status="interrupted")
    for record in (local, qwen, interrupted):
        await store.async_append(record)
    assert await store.async_query(route="local", result="success") == [local]
    assert await store.async_query(result="failed") == [qwen, interrupted]
    assert await store.async_query(result="interrupted") == [interrupted]
    assert await store.async_query(source="qwen") == [qwen]
    assert await store.async_query(source="sherpa") == [local]
    assert await store.async_query(source="local") == [local, interrupted]
    assert await store.async_query(since=NOW - timedelta(seconds=1)) == [local, qwen]
    for text, expected in (
        ("lamp", [local]),
        ("SUNNY", [qwen]),
        ("weather", [qwen]),
        ("hidden-name", []),
        ("secret-id", []),
    ):
        assert await store.async_query(search=text) == expected


async def test_tied_timestamps_page_deterministically_and_missing_start_is_retained(
    store,
):
    await store.async_start()
    records = [summary(i, started_at=NOW) for i in range(3)]
    for record in reversed(records):
        await store.async_append(record)
    page = await store.async_query(limit=1)
    rest = await store.async_query(before=page[0].turn_id)
    assert len({r.turn_id for r in page + rest}) == 3
    missing = summary(9, started_at=None)
    await store.async_append(missing)
    assert (await store.async_query())[-1] == missing
    assert missing not in await store.async_query(since=NOW)


async def test_retention_local_calendar_and_cleanup_at_most_daily(store, hass):
    directory = path_for(hass).parent
    await hass.async_add_executor_job(directory.mkdir, 511, True, True)
    old = path_for(hass, "2026-11-20")  # local today is Nov 27, keep Nov 21..27
    edge = path_for(hass, "2026-11-21")
    unrelated = directory / "notes.txt"
    for path in (old, edge, unrelated):
        await hass.async_add_executor_job(path.write_text, "")
    await store.async_start()
    assert not await hass.async_add_executor_job(old.exists)
    assert await hass.async_add_executor_job(edge.exists)
    assert await hass.async_add_executor_job(unrelated.exists)
    await hass.async_add_executor_job(old.write_text, "")
    await store.async_cleanup_if_due(NOW + timedelta(hours=1))
    assert await hass.async_add_executor_job(old.exists)
    await store.async_cleanup_if_due(NOW + timedelta(days=1))
    assert not await hass.async_add_executor_job(old.exists)


async def test_expired_recent_and_old_files_excluded_even_when_cleanup_fails(
    store, hass
):
    await store.async_start()
    await store.async_append(summary(0))
    with patch.object(dt_util, "utcnow", return_value=NOW + timedelta(days=7)):
        with patch("pathlib.Path.unlink", side_effect=OSError("read only")):
            await store.async_cleanup_if_due(dt_util.utcnow())
        assert store.recent() == ()
        assert await store.async_query() == []


@pytest.mark.parametrize(
    "bad", ['{"broken":', '{"schema_version":999}\n', "null\n", b"\xe4\xb8"]
)
async def test_corrupt_tail_skipped_and_later_append_survives(store, hass, caplog, bad):
    await store.async_start()
    first, second = summary(0), summary(1)
    await store.async_append(first)

    def corrupt():
        with path_for(hass).open("ab") as stream:
            stream.write(bad if isinstance(bad, bytes) else bad.encode("utf-8"))

    await hass.async_add_executor_job(corrupt)
    await store.async_append(second)
    reloaded = TurnHistoryStore(hass)
    await reloaded.async_start()
    assert await reloaded.async_query() == [first, second]
    assert "warning" in caplog.text.lower()


async def test_io_failures_are_warnings_and_memory_remains_usable(store, hass, caplog):
    with patch("pathlib.Path.mkdir", side_effect=OSError("read only")):
        await store.async_start()
        await store.async_append(summary())
    with patch("pathlib.Path.open", side_effect=OSError("unreadable")):
        assert await store.async_query() == [summary()]
    assert store.recent() == (summary(),)
    assert "warning" in caplog.text.lower()


async def test_runtime_frozen_once_nonblocking_and_close_drains(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    runtime = ControlCenterRuntime(hass)
    await runtime.async_start()
    runtime.begin_turn("once", "s", parent_turn_id=None, is_followup=False)
    runtime.speech_started("once", mono=1, started_at=dt_util.utcnow())
    runtime.stt_final("once", "开灯", mono=2)
    runtime.local_route_finished(
        "once", handled=True, response_kind="action_done", speech=None, mono=3
    )
    runtime.playback_state("once", "playing", mono=4)
    assert not runtime.history.recent()
    result = runtime.playback_state("once", "completed", mono=5)
    assert result.status == "success"
    assert runtime.playback_state("once", "completed", mono=6) is None
    await runtime.async_close()
    assert runtime.history.recent() == (result,)
    assert await runtime.history.async_query() == [result]
    files = await hass.async_add_executor_job(
        lambda: list(path_for(hass).parent.glob("*.jsonl"))
    )
    assert len(files) == 1
    assert (
        len((await hass.async_add_executor_job(files[0].read_text)).splitlines()) == 1
    )


async def test_observer_callback_failure_never_changes_terminal(caplog):
    def broken(record):
        raise RuntimeError("broken history publisher")

    observer = ControlCenterObserver(on_frozen=broken)
    observer.begin_turn("t", "s", parent_turn_id=None, is_followup=False)
    assert observer.terminate("t", "cancelled", mono=1).status == "cancelled"
    assert not observer.active("t")
    assert "warning" in caplog.text.lower()


async def test_entry_runtime_wires_store_and_drains_on_unload(
    hass, enable_custom_integrations, tmp_path
):
    from test_services import _loaded_entry

    hass.config.config_dir = str(tmp_path)
    entry, runtime = await _loaded_entry(hass)
    center = runtime["control_center"]
    assert isinstance(center, ControlCenterRuntime)
    center.begin_turn("unload", "s", parent_turn_id=None, is_followup=False)
    record = center.terminate("unload", "cancelled", mono=1)
    assert await hass.config_entries.async_unload(entry.entry_id)
    reloaded = TurnHistoryStore(hass)
    await reloaded.async_start()
    assert reloaded.recent() == (record,)


async def test_failed_runtime_append_keeps_success_and_next_turn(
    hass, tmp_path, caplog
):
    hass.config.config_dir = str(tmp_path)
    runtime = ControlCenterRuntime(hass)
    await runtime.async_start()
    runtime.begin_turn("first", "s", parent_turn_id=None, is_followup=False)
    runtime.speech_started("first", mono=1, started_at=dt_util.utcnow())
    runtime.stt_final("first", "你好", mono=2)
    runtime.local_route_finished(
        "first", handled=True, response_kind="query_answer", speech="你好", mono=3
    )
    with patch("pathlib.Path.open", side_effect=OSError("disk full")):
        record = runtime.playback_state("first", "completed", mono=4)
        await runtime.async_close()
    assert record.status == "success"
    assert runtime.history.recent() == (record,)
    runtime.begin_turn("second", "s", parent_turn_id="first", is_followup=True)
    assert runtime.active("second")
    runtime.terminate("second", "cancelled", mono=5)
    await runtime.async_close()
    assert len(runtime.history.recent()) == 2
    assert "history append failed" in caplog.text


async def test_disk_only_records_support_filters(store):
    await store.async_start()
    old = summary(201, route="qwen", status="failed", user_text="Older Weather")
    await store.async_append(old)
    for i in range(200):
        await store.async_append(summary(i))
    assert old not in store.recent()
    assert await store.async_query(
        route="qwen",
        result="failed",
        source="qwen",
        search="WEATHER",
        since=NOW - timedelta(minutes=4),
    ) == [old]


@pytest.mark.parametrize(
    "bad_field", ["tool_text", "tool_source", "event_source", "naive_timestamp"]
)
async def test_malformed_nested_row_does_not_hide_good_search_results(
    store, hass, bad_field
):
    await store.async_start()
    good = summary(0, route="local", user_text="hello")
    await store.async_append(good)
    bad = summary(1).to_dict()
    bad["tools"] = [
        {
            "tool_call_id": "q1",
            "source": "qwen",
            "internal_name": "foo",
            "display_text": "hello",
            "result": "success",
        }
    ]
    if bad_field == "tool_text":
        bad["tools"][0]["display_text"] = None
    elif bad_field == "tool_source":
        bad["tools"][0]["source"] = []
    elif bad_field == "naive_timestamp":
        bad["started_at"] = NOW.replace(tzinfo=None).isoformat()
    else:
        bad["events"] = [
            {"offset_ms": 1, "kind": "user", "source": [], "text": "hello"}
        ]

    def corrupt():
        with path_for(hass).open("a") as stream:
            stream.write(json.dumps(bad) + "\n")

    await hass.async_add_executor_job(corrupt)
    reloaded = TurnHistoryStore(hass)
    await reloaded.async_start()
    assert reloaded.recent() == (good,)
    assert await reloaded.async_query(search="hello", source="local") == [good]
    assert await reloaded.async_query(search="hello") == [good]


async def test_conversation_filter_excludes_unstarted_turns_in_memory_and_on_disk(
    store,
):
    """C38: wake timeouts stay available to errors, never ordinary conversations."""
    await store.async_start()
    spoken = summary(0, user_text="你好")
    empty = summary(1, started_at=None, total_ms=None, status="failed")
    for row in (spoken, empty):
        await store.async_append(row)
    for history in (store, TurnHistoryStore(store._hass)):
        await history.async_start()
        assert await history.async_query(kind="conversation") == [spoken]
        assert empty in await history.async_query(kind="error")
        assert await history.async_get(empty.turn_id) == empty
