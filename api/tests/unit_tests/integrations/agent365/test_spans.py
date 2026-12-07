"""Run real OTel spans against memory exporters, without Dify services or credentials."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from integrations.agent365.identity import AgentBinding, IdentityRegistry
from integrations.agent365.observation import (
    current_scope,
    install,
    model_callbacks,
    observe_application,
    observe_queue_event,
    observe_tool,
)
from integrations.agent365.spans import SCOPE_NAME, BoundExporter, BusinessSampler, LegacyExporter, SpanObserver


@pytest.fixture
def setup_observer():
    tenant, ms_tenant, blueprint = uuid4(), uuid4(), uuid4()
    bindings = [
        AgentBinding(
            dify_tenant_id=tenant,
            dify_app_id=uuid4(),
            microsoft_tenant_id=ms_tenant,
            blueprint_app_id=blueprint,
            agent_app_id=uuid4(),
            agent_name=f"Agent {i}",
        )
        for i in range(2)
    ]
    registry = IdentityRegistry(bindings)
    sampler = BusinessSampler(0)
    provider = TracerProvider(sampler=sampler)
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    observer = SpanObserver(registry, provider.get_tracer(SCOPE_NAME), sampler, redacted=True)
    install(observer)
    yield observer, provider, sink, bindings
    install(None)
    provider.shutdown()


def entity(binding):
    return SimpleNamespace(
        app_config=SimpleNamespace(app_id=str(binding.dify_app_id), tenant_id=str(binding.dify_tenant_id)),
        task_id=str(uuid4()),
        conversation_id=str(uuid4()),
        invoke_from=SimpleNamespace(value="service-api"),
    )


def test_multiple_applications_and_concurrent_calls_keep_identity(setup_observer):
    observer, provider, sink, bindings = setup_observer

    @observe_application
    def run(application_generate_entity):
        callback = model_callbacks([], "provider")[0]
        callback.on_before_invoke(model="test", credentials={"api_key": "SECRET"}, prompt_messages="SECRET")
        callback.on_new_chunk(chunk="SECRET")
        callback.on_after_invoke(result=SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3)))
        return "business result"

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(run, [entity(b) for b in bindings for _ in range(5)])) == ["business result"] * 10
    spans = sink.get_finished_spans()
    assert len(spans) == 20
    roots = {s.context.span_id: s for s in spans if s.name == "invoke_agent"}
    models = [s for s in spans if s.name == "chat"]
    assert len(roots) == len(models) == 10
    for model in models:
        root = roots[model.parent.span_id]
        assert model.attributes["gen_ai.agent.id"] == root.attributes["gen_ai.agent.id"]
        assert model.attributes["dify.app.id"] == root.attributes["dify.app.id"]
        assert model.attributes["gen_ai.usage.input_tokens"] == 10
        assert model.attributes["gen_ai.usage.output_tokens"] == 3
        assert "dify.time_to_first_chunk_ms" in model.attributes
    assert "SECRET" not in repr(spans)
    assert current_scope() is None


def test_unknown_or_mismatched_workspace_skips_spans(setup_observer):
    _, _, sink, bindings = setup_observer
    calls = []

    @observe_application
    def run(application_generate_entity):
        calls.append(1)

    bad = entity(bindings[0])
    bad.app_config.tenant_id = str(uuid4())
    run(bad)
    assert calls == [1]
    assert not sink.get_finished_spans()


def test_business_failure_is_never_retried_or_serialized(setup_observer):
    _, _, sink, bindings = setup_observer
    error = RuntimeError("SECRET error body")
    calls = []

    @observe_application
    def run(application_generate_entity):
        calls.append(1)
        raise error

    with pytest.raises(RuntimeError) as caught:
        run(entity(bindings[0]))
    assert caught.value is error
    assert calls == [1]
    root = sink.get_finished_spans()[0]
    assert root.status.status_code.name == "ERROR"
    assert root.attributes["error.type"] == "RuntimeError"
    assert not root.events
    assert "SECRET" not in repr(root.attributes)
    assert current_scope() is None


def test_published_failure_is_recorded_when_runner_returns_normally(setup_observer):
    _, _, sink, bindings = setup_observer

    @observe_application
    def run(application_generate_entity):
        observe_queue_event(str(uuid4()), "error")  # unrelated task cannot change this root
        assert not current_scope().failed
        observe_queue_event(application_generate_entity.task_id, "workflow_failed")

    run(entity(bindings[0]))
    assert sink.get_finished_spans()[0].status.status_code.name == "ERROR"


def test_each_model_retry_gets_its_own_span(setup_observer):
    _, _, sink, bindings = setup_observer

    @observe_application
    def run(application_generate_entity):
        callback = model_callbacks([], "provider")[0]
        callback.on_before_invoke(model="one")
        callback.on_invoke_error(ex=ValueError("SECRET"))
        callback.on_before_invoke(model="two")
        callback.on_after_invoke(result=SimpleNamespace(usage=None))

    run(entity(bindings[0]))
    models = [s for s in sink.get_finished_spans() if s.name == "chat"]
    assert [s.status.status_code.name for s in models] == ["ERROR", "OK"]
    assert models[0].context.span_id != models[1].context.span_id
    assert sink.get_finished_spans()[-1].status.status_code.name == "OK"


def test_tool_generator_remains_lazy_and_preserves_send_throw_and_return(setup_observer):
    _, _, sink, bindings = setup_observer
    advances = []
    tool = SimpleNamespace(entity=SimpleNamespace(identity=SimpleNamespace(name="lookup")))

    @observe_tool
    def execute(tool, app_id):
        advances.append(1)
        received = yield "first"
        try:
            yield received
        except ValueError:
            yield "handled"
        return 42

    @observe_application
    def run(application_generate_entity):
        stream = execute(tool, application_generate_entity.app_config.app_id)
        root_span = trace.get_current_span()
        assert advances == []
        assert next(stream) == "first"
        assert trace.get_current_span() is root_span
        assert stream.send("second") == "second"
        assert stream.throw(ValueError("SECRET")) == "handled"
        with pytest.raises(StopIteration) as stop:
            next(stream)
        assert stop.value.value == 42

    run(entity(bindings[0]))
    assert advances == [1]
    tool_span, root = sink.get_finished_spans()
    assert tool_span.name == "execute_tool"
    assert tool_span.parent.span_id == root.context.span_id
    assert tool_span.attributes["gen_ai.tool.call.result"] == "[redacted]"


def test_unfinished_model_and_tool_are_closed_at_execution_end(setup_observer):
    _, _, sink, bindings = setup_observer

    @observe_application
    def run(application_generate_entity):
        callback = model_callbacks([], "provider")[0]
        callback.on_before_invoke(model="streaming")

    run(entity(bindings[0]))
    model, root = sink.get_finished_spans()
    assert model.attributes["error.type"] == "cancelled"
    assert model.end_time <= root.end_time


def test_business_spans_survive_unsampled_http_parent_without_sampling_generic_children(setup_observer):
    _, provider, sink, bindings = setup_observer
    parent = SpanContext(123, 456, is_remote=True, trace_flags=TraceFlags(0))
    token = context.attach(trace.set_span_in_context(NonRecordingSpan(parent)))
    try:

        @observe_application
        def run(application_generate_entity):
            with provider.get_tracer("legacy").start_as_current_span("db") as span:
                assert not span.is_recording()
            callback = model_callbacks([], "provider")[0]
            callback.on_before_invoke(model="test")
            callback.on_after_invoke()

        run(entity(bindings[0]))
    finally:
        context.detach(token)
    assert len(sink.get_finished_spans()) == 2
    root = sink.get_finished_spans()[-1]
    assert root.context.trace_id == 123
    assert root.parent.span_id == 456


def test_local_and_legacy_export_boundaries_are_separate(setup_observer):
    observer, provider, sink, bindings = setup_observer

    @observe_application
    def run(application_generate_entity):
        return None

    run(entity(bindings[0]))
    spans = sink.get_finished_spans()
    local, legacy = InMemorySpanExporter(), InMemorySpanExporter()
    BoundExporter(local, observer.registry).export(spans)
    LegacyExporter(legacy).export(spans)
    assert len(local.get_finished_spans()) == 1
    assert not legacy.get_finished_spans()


def test_callback_list_and_disabled_generator_are_unchanged():
    install(None)
    callbacks = [object()]
    assert model_callbacks(callbacks, "provider") is callbacks

    @observe_tool
    def tool():
        yield 1

    stream = tool()
    assert inspect_is_generator(stream)


def test_business_parentage_preserves_original_instrumentation_context(setup_observer):
    _, provider, sink, bindings = setup_observer
    sampled = SpanContext(789, 456, is_remote=True, trace_flags=TraceFlags(1))
    parent = trace.set_span_in_context(NonRecordingSpan(sampled))
    tracer = provider.get_tracer("legacy")
    tool = SimpleNamespace(entity=SimpleNamespace(identity=SimpleNamespace(name="nested")))

    @observe_tool
    def execute(tool):
        with tracer.start_as_current_span("db"):
            pass
        callback = model_callbacks([], "provider")[0]
        callback.on_before_invoke(model="test")
        callback.on_after_invoke()
        yield "ok"

    @observe_application
    def run(application_generate_entity):
        assert trace.get_current_span().name == "http"
        assert list(execute(tool)) == ["ok"]
        assert trace.get_current_span().name == "http"

    with tracer.start_as_current_span("http", context=parent):
        run(entity(bindings[0]))
    by_name = {span.name: span for span in sink.get_finished_spans()}
    assert by_name["db"].parent.span_id == by_name["http"].context.span_id
    assert by_name["invoke_agent"].parent.span_id == by_name["http"].context.span_id
    assert by_name["chat"].parent.span_id == by_name["execute_tool"].context.span_id
    assert by_name["execute_tool"].parent.span_id == by_name["invoke_agent"].context.span_id


def inspect_is_generator(value):
    import inspect

    return inspect.isgenerator(value)
