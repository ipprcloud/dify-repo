"""Actual Dify routing regression tests, run in the existing backend image.

Skipped in the dependency-isolated observer test environment. No services are
started: persistence, legacy queues and observers are patched at their boundaries.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

pytest.importorskip("flask_sqlalchemy")

from core.ops import ops_trace_manager
from core.telemetry import gateway
from enterprise.telemetry.contracts import TelemetryCase
from extensions import ext_agent365
from integrations.agent365 import hooks


@pytest.fixture(autouse=True)
def reset_observer():
    from integrations.agent365.observation import install

    hooks.set_observer(None)
    install(None)
    yield
    hooks.set_observer(None)
    install(None)


@pytest.mark.parametrize("legacy_enabled", [True, False])
def test_preview_does_not_change_original_queue_gate(monkeypatch, legacy_enabled):
    observer = MagicMock()
    hooks.set_observer(observer)
    legacy_queue = MagicMock()
    monkeypatch.setattr(ops_trace_manager, "trace_manager_queue", legacy_queue)
    manager = SimpleNamespace(
        app_id=str(uuid4()),
        _enterprise_telemetry_enabled=legacy_enabled,
        trace_instance=None,
        start_timer=MagicMock(),
    )
    task = ops_trace_manager.TraceTask("message", message_id=str(uuid4()))
    ops_trace_manager.TraceQueueManager.add_trace_task(manager, task)
    observer.observe.assert_called_once()
    manager.start_timer.assert_called_once()
    assert legacy_queue.put.call_count == int(legacy_enabled)
    assert task.app_id == (manager.app_id if legacy_enabled else None)


def test_broken_observer_cannot_break_original_queue(monkeypatch):
    observer = MagicMock()
    observer.observe.side_effect = RuntimeError("observer failed")
    hooks.set_observer(observer)
    legacy_queue = MagicMock()
    monkeypatch.setattr(ops_trace_manager, "trace_manager_queue", legacy_queue)
    manager = SimpleNamespace(
        app_id=str(uuid4()),
        _enterprise_telemetry_enabled=True,
        trace_instance=None,
        start_timer=MagicMock(),
    )
    task = ops_trace_manager.TraceTask("message", message_id=str(uuid4()))
    ops_trace_manager.TraceQueueManager.add_trace_task(manager, task)
    legacy_queue.put.assert_called_once_with(task)


def test_enterprise_drop_is_observed_without_enabling_enterprise(monkeypatch):
    observer = MagicMock()
    hooks.set_observer(observer)
    monkeypatch.setattr(gateway, "is_enterprise_telemetry_enabled", lambda: False)
    legacy_emit = MagicMock()
    monkeypatch.setattr(gateway, "_emit_trace", legacy_emit)
    context = {"app_id": str(uuid4()), "tenant_id": str(uuid4())}
    gateway.emit(TelemetryCase.NODE_EXECUTION, context, {"node_execution_id": str(uuid4())})
    observer.observe.assert_called_once()
    legacy_emit.assert_not_called()


def test_normal_gateway_route_does_not_observe_twice(monkeypatch):
    observer = MagicMock()
    hooks.set_observer(observer)
    monkeypatch.setattr(gateway, "is_enterprise_telemetry_enabled", lambda: False)
    legacy_emit = MagicMock()
    monkeypatch.setattr(gateway, "_emit_trace", legacy_emit)
    gateway.emit(TelemetryCase.WORKFLOW_RUN, {"app_id": str(uuid4())}, {})
    legacy_emit.assert_called_once()
    observer.observe.assert_not_called()  # Queue is the sole observer for this route.


def test_disabled_extension_does_not_touch_app(monkeypatch):
    monkeypatch.setattr(ext_agent365, "dify_config", SimpleNamespace(AGENT365_ENABLED=False))
    app = MagicMock()
    ext_agent365.init_app(app)
    assert app.mock_calls == []


def test_invalid_config_does_not_leak_input_or_stop_startup(monkeypatch, caplog):
    monkeypatch.setattr(
        ext_agent365,
        "dify_config",
        SimpleNamespace(
            AGENT365_ENABLED=True,
            AGENT365_BINDINGS_JSON='{"client_secret":"sensitive-test-value"}',
        ),
    )
    app = MagicMock()
    ext_agent365.init_app(app)
    assert "sensitive-test-value" not in caplog.text
    assert "preview disabled" in caplog.text
    assert hooks._observer is None


def test_binding_ownership_mismatch_disables_preview(monkeypatch):
    import json

    import sqlalchemy.orm

    values = {
        key: str(uuid4())
        for key in (
            "dify_tenant_id",
            "dify_app_id",
            "microsoft_tenant_id",
            "blueprint_app_id",
            "agent_app_id",
        )
    }
    values["agent_name"] = "test"
    monkeypatch.setattr(
        ext_agent365,
        "dify_config",
        SimpleNamespace(
            AGENT365_ENABLED=True,
            AGENT365_BINDINGS_JSON=json.dumps([values]),
        ),
    )
    session = MagicMock()
    session.__enter__.return_value.scalar.return_value = None
    monkeypatch.setattr(sqlalchemy.orm, "Session", MagicMock(return_value=session))
    from extensions import ext_database

    monkeypatch.setattr(ext_database, "db", SimpleNamespace(engine=object()))
    ext_agent365.init_app(MagicMock())
    assert hooks._observer is None
    session.__enter__.return_value.scalar.assert_called_once()


def test_actual_model_and_tool_entrypoints_with_observer_enabled():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from core.model_manager import ModelInstance
    from core.tools.tool_engine import ToolEngine
    from dify_graph.model_runtime.model_providers.__base.large_language_model import LargeLanguageModel
    from integrations.agent365.identity import AgentBinding, IdentityRegistry
    from integrations.agent365.observation import install, observe_application
    from integrations.agent365.spans import SCOPE_NAME, BusinessSampler, SpanObserver

    binding = AgentBinding(
        dify_tenant_id=uuid4(),
        dify_app_id=uuid4(),
        microsoft_tenant_id=uuid4(),
        blueprint_app_id=uuid4(),
        agent_app_id=uuid4(),
        agent_name="test",
    )
    sampler = BusinessSampler(0)
    provider = TracerProvider(sampler=sampler)
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    install(SpanObserver(IdentityRegistry([binding]), provider.get_tracer(SCOPE_NAME), sampler))
    instance = ModelInstance.__new__(ModelInstance)
    instance.model_name = "test-model"
    instance.provider = "test-provider"
    instance.credentials = {"api_key": "SECRET"}
    instance.load_balancing_manager = None
    instance._resolve_runtime_user = MagicMock(return_value="dynamic-user")
    model = MagicMock(spec=LargeLanguageModel)
    instance.model_type_instance = model
    callbacks = [MagicMock()]
    result = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=7, completion_tokens=2))

    def invoke(**kwargs):
        assert kwargs["credentials"] is instance.credentials
        assert kwargs["user"] == "dynamic-user"
        assert len(kwargs["callbacks"]) == 2
        LargeLanguageModel._trigger_before_invoke_callbacks(model, **kwargs)
        LargeLanguageModel._trigger_after_invoke_callbacks(model, result=result, **kwargs)
        return result

    model.invoke.side_effect = invoke
    original_message = object()
    advances = []

    def invoke_tool(*args):
        advances.append(args)
        yield original_message

    tool = SimpleNamespace(
        entity=SimpleNamespace(identity=SimpleNamespace(name="test-tool", provider="test", icon=None)),
        runtime=SimpleNamespace(runtime_parameters={}),
        tool_provider_type=lambda: SimpleNamespace(value="builtin"),
        invoke=invoke_tool,
    )

    @observe_application
    def run(application_generate_entity):
        assert instance.invoke_llm([], callbacks=callbacks, stream=False) is result
        stream = ToolEngine._invoke(tool, {}, "user", app_id=str(binding.dify_app_id))
        assert advances == []
        messages = list(stream)
        assert messages[0] is original_message
        assert len(messages) == 2  # Original business result followed by ToolInvokeMeta.

    try:
        run(
            SimpleNamespace(
                app_config=SimpleNamespace(app_id=str(binding.dify_app_id), tenant_id=str(binding.dify_tenant_id)),
                task_id=str(uuid4()),
            )
        )
        spans = sink.get_finished_spans()
        assert [span.name for span in spans] == ["chat", "execute_tool", "invoke_agent"]
        assert spans[0].attributes["gen_ai.usage.input_tokens"] == 7
        assert "SECRET" not in repr([dict(span.attributes) for span in spans])
        assert len(callbacks) == 1
        assert len(advances) == 1
        callbacks[0].on_before_invoke.assert_called_once()
        callbacks[0].on_after_invoke.assert_called_once()
    finally:
        install(None)
        provider.shutdown()
