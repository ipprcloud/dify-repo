"""Isolated observer contracts: no database, broker, model, or Microsoft access required."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from integrations.agent365 import hooks
from integrations.agent365.events import build_preview
from integrations.agent365.identity import AgentBinding, IdentityRegistry, parse_bindings
from integrations.agent365.runtime import PreviewObserver


def binding(**overrides: object) -> AgentBinding:
    values = {
        "dify_tenant_id": uuid4(),
        "dify_app_id": uuid4(),
        "microsoft_tenant_id": uuid4(),
        "blueprint_app_id": uuid4(),
        "agent_app_id": uuid4(),
        "agent_name": "测试应用",
    }
    values.update(overrides)
    return AgentBinding.model_validate(values)


@pytest.fixture(autouse=True)
def reset_hooks():
    hooks.set_observer(None)
    yield
    hooks.set_observer(None)


def test_same_workspace_apps_have_distinct_identities():
    first = binding()
    second = binding(dify_tenant_id=first.dify_tenant_id, microsoft_tenant_id=first.microsoft_tenant_id)
    registry = IdentityRegistry([first, second])
    assert registry.resolve(str(first.dify_app_id)) == first
    assert registry.resolve(str(second.dify_app_id)) == second
    assert registry.resolve(str(first.dify_app_id), str(uuid4())) is None
    assert registry.resolve(str(uuid4())) is None


@pytest.mark.parametrize("field", ["dify_app_id", "agent_app_id"])
def test_ambiguous_identity_rejected(field):
    first = binding()
    second = binding(microsoft_tenant_id=first.microsoft_tenant_id, **{field: getattr(first, field)})
    with pytest.raises(ValueError, match="Duplicate"):
        IdentityRegistry([first, second])


def test_disabled_binding_is_not_fallback():
    item = binding(enabled=False)
    assert IdentityRegistry([item]).resolve(str(item.dify_app_id)) is None


def test_config_rejects_unexpected_secret_fields():
    item = binding().model_dump(mode="json")
    item["client_secret"] = "must-not-be-accepted"
    with pytest.raises(ValueError):
        parse_bindings(json.dumps([item]))


def test_config_roundtrip_and_limits():
    item = binding()
    assert parse_bindings(json.dumps([item.model_dump(mode="json")])) == [item]
    with pytest.raises(ValueError, match="size limit"):
        parse_bindings(" " * 1_048_577)


def test_snapshot_does_not_serialize_secrets_or_consume_generators():
    def response():
        pytest.fail("Telemetry consumed a business generator")
        yield "secret"

    payload = {
        "workflow_run_id": str(uuid4()),
        "total_tokens": 42,
        "credentials": {"api_key": "secret"},
        "inputs": "secret-prompt",
        "outputs": response(),
        "tool_parameters": {"token": "secret"},
        "status": "failed",
        "error": "secret-exception",
        "elapsed_time": float("nan"),
    }
    record = build_preview("workflow", binding(), payload)
    assert "secret" not in record
    attributes = json.loads(record)["attributes"]
    assert attributes == {"workflow_run_id": payload["workflow_run_id"], "total_tokens": 42, "status": "failed"}
    assert payload["credentials"] == {"api_key": "secret"}


def test_invalid_identifiers_and_numeric_abuse_are_excluded():
    record = build_preview(
        "message",
        binding(),
        {
            "message_id": "secret-in-id",
            "status": "secret-status",
            "total_tokens": True,
            "prompt_tokens": -1,
            "completion_tokens": 10**100,
            "elapsed_time": float("inf"),
        },
    )
    assert json.loads(record)["attributes"] == {}


def test_disabled_hook_does_not_touch_task():
    class Unreadable:
        def __getattribute__(self, name):
            raise AssertionError("Disabled hook read a task")

    hooks.observe_task(Unreadable(), str(uuid4()))


def test_task_hook_keeps_input_intact_and_routes_identity():
    item = binding()
    received = []
    delivered = threading.Event()

    def sink(record):
        received.append(json.loads(record))
        delivered.set()

    observer = PreviewObserver(IdentityRegistry([item]), sink=sink)
    hooks.set_observer(observer)
    task = SimpleNamespace(
        trace_type="workflow",
        workflow_run_id=str(uuid4()),
        message_id=None,
        conversation_id=None,
        workflow_total_tokens=10,
        kwargs={"inputs": "secret"},
        app_id=None,
    )
    hooks.observe_task(task, str(item.dify_app_id))
    assert delivered.wait(2)
    assert task.app_id is None
    assert task.kwargs == {"inputs": "secret"}
    assert received[0]["agent_app_id"] == str(item.agent_app_id)
    assert received[0]["attributes"]["workflow_run_id"] == task.workflow_run_id


def test_queue_full_does_not_wait_for_sink_and_close_is_bounded():
    item = binding()
    entered = threading.Event()
    release = threading.Event()

    def slow_sink(record):
        entered.set()
        release.wait(5)

    observer = PreviewObserver(IdentityRegistry([item]), capacity=1, sink=slow_sink)
    try:
        observer.observe("message", str(item.dify_app_id), None, {})
        assert entered.wait(2)
        observer.observe("message", str(item.dify_app_id), None, {})
        observer.observe("message", str(item.dify_app_id), None, {})
        assert observer.snapshot()["queue_full"] == 1
        assert observer.snapshot()["queued"] == 1
        observer.close(timeout=0)
        assert observer.snapshot()["shutdown_discarded"] == 1
        observer.observe("message", str(item.dify_app_id), None, {})
        assert observer.snapshot()["queued"] == 0
    finally:
        release.set()
        observer.close()


def test_sink_failure_does_not_stop_later_records():
    item = binding()
    completed = threading.Event()
    attempts = []

    def sink(record):
        attempts.append(record)
        if len(attempts) == 1:
            raise RuntimeError("sink unavailable")
        completed.set()

    observer = PreviewObserver(IdentityRegistry([item]), sink=sink)
    try:
        for _ in range(2):
            observer.observe("tool", str(item.dify_app_id), None, {})
        assert completed.wait(2)
        assert observer.snapshot()["sink_failed"] == 1
    finally:
        observer.close()


def test_unknown_oversized_and_mismatched_records_are_counted():
    item = binding()
    observer = PreviewObserver(IdentityRegistry([item]), max_bytes=10)
    observer.observe("unknown", str(item.dify_app_id), None, {})
    observer.observe("tool", str(item.dify_app_id), str(uuid4()), {})
    observer.observe("tool", str(item.dify_app_id), None, {})
    assert observer.snapshot() == {"unsupported": 1, "unmapped_or_mismatched": 1, "oversized": 1, "queued": 0}
    observer.close()


def test_concurrent_apps_do_not_mix_identities():
    first = binding()
    second = binding(dify_tenant_id=first.dify_tenant_id)
    received = []
    completed = threading.Event()

    def sink(record):
        received.append(json.loads(record))
        if len(received) == 40:
            completed.set()

    observer = PreviewObserver(IdentityRegistry([first, second]), sink=sink)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            tasks = [
                pool.submit(observer.observe, "message", str(item.dify_app_id), None, {})
                for item in [first, second] * 20
            ]
            for task in tasks:
                task.result(timeout=2)
        assert completed.wait(2)
        expected = {str(item.dify_app_id): str(item.agent_app_id) for item in [first, second]}
        assert all(row["agent_app_id"] == expected[row["dify_app_id"]] for row in received)
        assert len({UUID(row["event_id"]) for row in received}) == 40
    finally:
        observer.close()


def test_expired_records_are_dropped_without_calling_sink():
    item = binding()
    entered = threading.Event()
    release = threading.Event()
    records = []

    def sink(record):
        records.append(record)
        entered.set()
        release.wait(2)

    observer = PreviewObserver(IdentityRegistry([item]), max_age=0.05, sink=sink)
    try:
        observer.observe("message", str(item.dify_app_id), None, {})
        assert entered.wait(2)
        observer.observe("message", str(item.dify_app_id), None, {})
        # Wait for the queued record to expire while the first sink is blocked.
        assert not release.wait(0.1)
        release.set()
        deadline = time.monotonic() + 2
        while observer.snapshot().get("expired", 0) == 0 and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        assert len(records) == 1
        assert observer.snapshot()["expired"] == 1
    finally:
        release.set()
        observer.close()


def test_child_process_state_has_no_parent_queue_or_thread():
    item = binding()
    observer = PreviewObserver(IdentityRegistry([item]))
    parent_queue = observer._queue
    parent_lock = observer._lock
    observer.close()
    observer.after_fork()
    assert observer._queue is not parent_queue
    assert observer._lock is not parent_lock
    assert observer._thread is None
    assert observer.snapshot() == {"queued": 0}
    observer.close()
