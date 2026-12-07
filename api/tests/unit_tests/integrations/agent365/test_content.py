"""Verify full content opt-in, bounded serialization and per-app export isolation."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from integrations.agent365.content import MAX_CONTENT_BYTES, TextCapture, business_json, message_json, prompt_json
from integrations.agent365.identity import AgentBinding, IdentityRegistry
from integrations.agent365.observation import (
    install,
    model_callbacks,
    observe_application,
    observe_queue_event,
    observe_tool,
)
from integrations.agent365.spans import SCOPE_NAME, BusinessSampler, SpanObserver, export_copy


@pytest.fixture
def capture():
    binding = AgentBinding(
        dify_tenant_id=uuid4(),
        dify_app_id=uuid4(),
        microsoft_tenant_id=uuid4(),
        blueprint_app_id=uuid4(),
        agent_app_id=uuid4(),
        agent_name="full content test",
        content_policy="full",
    )
    sampler = BusinessSampler(0)
    provider = TracerProvider(sampler=sampler)
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    install(SpanObserver(IdentityRegistry([binding]), provider.get_tracer(SCOPE_NAME), sampler, redacted=True))
    yield binding, sink
    install(None)
    provider.shutdown()


@pytest.mark.parametrize("mode", ["chat", "completion", "agent-chat", "advanced-chat", "workflow"])
def test_full_content_for_five_modes_keeps_actual_inputs_outputs_without_credentials(capture, mode):
    binding, sink = capture
    entity = SimpleNamespace(
        app_config=SimpleNamespace(
            app_id=str(binding.dify_app_id), tenant_id=str(binding.dify_tenant_id), app_mode=mode
        ),
        task_id=str(uuid4()),
        query="采购两支笔",
        inputs={"quantity": 2, "api_key": "DO_NOT_EXPORT"},
        model_conf=SimpleNamespace(credentials={"api_key": "DO_NOT_EXPORT"}),
    )

    @observe_application
    def run(application_generate_entity):
        callback = model_callbacks([], "test-provider")[0]
        prompt = SimpleNamespace(role="user", content="采购两支笔，每支3元")
        callback.on_before_invoke(
            model="test-model", prompt_messages=[prompt], credentials={"api_key": "DO_NOT_EXPORT"}
        )
        callback.on_after_invoke(result=SimpleNamespace(message=SimpleNamespace(content="共6元"), usage=None))
        observe_queue_event(entity.task_id, "workflow_succeeded", SimpleNamespace(outputs={"answer": "共6元"}))
        return "original result"

    assert run(entity) == "original result"
    spans = [export_copy(span) for span in sink.get_finished_spans()]
    assert len(spans) == 2
    root = next(span for span in spans if span.name == "invoke_agent")
    model = next(span for span in spans if span.name == "chat")
    assert "采购两支笔" in root.attributes["gen_ai.input.messages"]
    assert "共6元" in root.attributes["gen_ai.output.messages"]
    assert "采购两支笔，每支3元" in model.attributes["gen_ai.input.messages"]
    assert "共6元" in model.attributes["gen_ai.output.messages"]
    assert "DO_NOT_EXPORT" not in repr([span.attributes for span in spans])
    assert model.parent.span_id == root.context.span_id
    # Deployment redacted policy always wins at the export boundary.
    redacted = export_copy(root, "redacted")
    assert "采购" not in repr(redacted.attributes)
    assert "[redacted]" in redacted.attributes["gen_ai.input.messages"]


def test_full_tool_capture_keeps_generator_lazy_and_excludes_metadata(capture):
    binding, sink = capture
    tool = SimpleNamespace(entity=SimpleNamespace(identity=SimpleNamespace(name="lookup")))
    advances = []

    @observe_tool
    def execute(tool, app_id, tool_parameters):
        advances.append(True)
        yield SimpleNamespace(type="text", message=SimpleNamespace(text="库存20支"))
        yield SimpleNamespace(type="log", message=SimpleNamespace(data={"api_key": "DO_NOT_EXPORT"}))
        yield SimpleNamespace(type="blob", message=SimpleNamespace(blob=b"DO_NOT_EXPORT"))
        return 42

    @observe_application
    def run(application_generate_entity):
        stream = execute(tool, str(binding.dify_app_id), {"name": "笔", "authorization": "DO_NOT_EXPORT"})
        assert not advances
        assert next(stream).message.text == "库存20支"
        next(stream)
        next(stream)
        with pytest.raises(StopIteration) as stopped:
            next(stream)
        assert stopped.value.value == 42

    entity = SimpleNamespace(
        app_config=SimpleNamespace(app_id=str(binding.dify_app_id), tenant_id=str(binding.dify_tenant_id)),
        task_id=str(uuid4()),
    )
    advances.clear()
    run(entity)
    tool_span = next(span for span in sink.get_finished_spans() if span.name == "execute_tool")
    assert "笔" in tool_span.attributes["gen_ai.tool.call.arguments"]
    assert "库存20支" in tool_span.attributes["gen_ai.tool.call.result"]
    assert "DO_NOT_EXPORT" not in repr(tool_span.attributes)


def test_content_limits_keep_json_valid_and_stream_memory_bounded():
    value = business_json({"long": '中文\\"' * 20000})
    assert len(value.encode()) <= MAX_CONTENT_BYTES
    assert json.loads(value)
    message = message_json("user", "\x00中文" * 20000)
    assert len(message.encode()) <= MAX_CONTENT_BYTES
    assert json.loads(message)[0]["role"] == "user"
    stream = TextCapture()
    for _ in range(100):
        stream.append("x" * 1000)
    assert len(stream.text()) <= 4096


def test_failed_workflow_correlates_run_id_without_reporting_intermediate_model_answer(capture):
    binding, sink = capture
    run_id = str(uuid4())
    entity = SimpleNamespace(
        app_config=SimpleNamespace(
            app_id=str(binding.dify_app_id), tenant_id=str(binding.dify_tenant_id), app_mode="workflow"
        ),
        task_id=str(uuid4()),
        workflow_execution_id=run_id,
        inputs={"query": "synthetic failure"},
    )

    @observe_application
    def run(application_generate_entity):
        callback = model_callbacks([], "test")[0]
        callback.on_before_invoke(model="test")
        callback.on_after_invoke(result=SimpleNamespace(message=SimpleNamespace(content="intermediate"), usage=None))
        observe_queue_event(entity.task_id, "text_chunk", SimpleNamespace(text="intermediate"))
        observe_queue_event(entity.task_id, "workflow_failed")

    run(entity)
    root = next(span for span in sink.get_finished_spans() if span.name == "invoke_agent")
    assert root.attributes["gen_ai.conversation.id"] == root.attributes["dify.workflow.run.id"] == run_id
    assert root.status.status_code.name == "ERROR"
    assert "gen_ai.output.messages" not in root.attributes


def test_model_prompt_capture_ignores_binary_and_unknown_objects():
    message = SimpleNamespace(
        role="user",
        content=[
            SimpleNamespace(type="text", data="你好"),
            SimpleNamespace(type="image", data="DO_NOT_EXPORT"),
        ],
    )
    assert "你好" in prompt_json([message])
    assert "DO_NOT_EXPORT" not in prompt_json([message])
    assert "DO_NOT_EXPORT" not in business_json(SimpleNamespace(credentials="DO_NOT_EXPORT"))
