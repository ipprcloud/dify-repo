"""Business spans with trusted per-execution identity and bounded lifecycle state.

Content capture is explicit: metadata omits content, redacted emits placeholders,
and full captures bounded business text through content.py. Credentials, files,
ambient log events and exception bodies are never serialized.
An execution scope lives in its actual runner thread, including streamed model
consumption; it is not ended when an HTTP handler merely returns a generator.
"""

from __future__ import annotations

import json
import threading
import time
from _thread import LockType
from collections.abc import Mapping
from contextlib import suppress
from uuid import UUID, uuid4

from opentelemetry import context, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import Decision, ParentBasedTraceIdRatio, Sampler, SamplingResult
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from opentelemetry.util.types import AttributeValue

from integrations.agent365.content import ContentPolicy, TextCapture, business_json, message_json, message_text
from integrations.agent365.identity import AgentBinding, IdentityRegistry

SCOPE_NAME = "dify.agent365"
OWN_SPAN = "dify.agent365.business_span"
EXECUTION_KEY = context.create_key("dify.agent365.execution")
BUSINESS_PARENT_KEY = context.create_key("dify.agent365.parent")
LEGACY_SAMPLED_KEY = context.create_key("dify.agent365.legacy_sampled")
EXPORT_ATTRIBUTES = frozenset(
    {
        OWN_SPAN,
        "dify.app.id",
        "dify.app.mode",
        "dify.tenant.id",
        "dify.task.id",
        "dify.conversation.id",
        "dify.message.id",
        "dify.workflow.run.id",
        "dify.content.policy",
        "dify.execution.status",
        "dify.time_to_first_chunk_ms",
        "gen_ai.agent.id",
        "gen_ai.agent.name",
        "microsoft.tenant.id",
        "microsoft.a365.agent.blueprint.id",
        "microsoft.channel.name",
        "gen_ai.conversation.id",
        "microsoft.session.id",
        "gen_ai.operation.name",
        "gen_ai.request.model",
        "gen_ai.provider.name",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.tool.name",
        "gen_ai.tool.type",
        "gen_ai.tool.call.id",
        "error.type",
    }
)


def _uuid(value: object) -> str | None:
    try:
        return str(UUID(str(value))) if value is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


def redacted_message(role: str) -> str:
    return json.dumps([{"role": role, "parts": [{"type": "text", "content": "[redacted]"}]}])


def export_copy(span: ReadableSpan, policy: ContentPolicy | None = None) -> ReadableSpan:
    """Remove ambient logging/exception data without changing the legacy export copy.

    Dify's existing exception logger can add exception text to the current span.
    Rebuild at the export boundary: no events, links, status descriptions or unknown
    attributes. Only explicitly configured full capture retains business content.
    """
    original = span.attributes or {}
    if policy is None:
        value = original.get("dify.content.policy")
        policy = "full" if value == "full" else ("redacted" if value == "redacted" else "metadata")
    attributes = {key: value for key, value in original.items() if key in EXPORT_ATTRIBUTES}
    attributes["dify.content.policy"] = policy
    if policy == "redacted":
        for key, role in (("gen_ai.input.messages", "user"), ("gen_ai.output.messages", "assistant")):
            if key in original:
                attributes[key] = redacted_message(role)
        for key in ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result"):
            if key in original:
                attributes[key] = "[redacted]"
    elif policy == "full":
        from integrations.agent365.content import MAX_CONTENT_BYTES

        for key in (
            "gen_ai.input.messages",
            "gen_ai.output.messages",
            "gen_ai.tool.call.arguments",
            "gen_ai.tool.call.result",
        ):
            value = original.get(key)
            if isinstance(value, str) and len(value.encode("utf-8")) <= MAX_CONTENT_BYTES:
                attributes[key] = value
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=(),
        links=(),
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class BusinessSampler(Sampler):
    """Sample adapter spans even under unsampled HTTP parents; preserve ordinary sampling.

    The original decision is captured before attaching the business root, so its
    forced sample does not turn on previously unsampled generic instrumentation.
    """

    legacy: ParentBasedTraceIdRatio

    def __init__(self, rate: float) -> None:
        self.legacy = ParentBasedTraceIdRatio(rate)

    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None, links=None, trace_state=None):
        if attributes and attributes.get(OWN_SPAN) is True:
            return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes, trace_state)
        if context.get_value(LEGACY_SAMPLED_KEY, parent_context) is False:
            return SamplingResult(Decision.DROP, trace_state=trace_state)
        return self.legacy.should_sample(parent_context, trace_id, name, kind, attributes, links, trace_state)

    def get_description(self) -> str:
        return f"DifyAgent365({self.legacy.get_description()})"


class LegacyExporter(SpanExporter):
    """Keep new business spans out of the pre-existing OTLP destination."""

    exporter: SpanExporter

    def __init__(self, exporter: SpanExporter) -> None:
        self.exporter = exporter

    def export(self, spans) -> SpanExportResult:
        retained = [s for s in spans if not s.instrumentation_scope or s.instrumentation_scope.name != SCOPE_NAME]
        return self.exporter.export(retained) if retained else SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.exporter.force_flush(timeout_millis)


class BoundExporter(SpanExporter):
    """Enforce configured application/tenant/instance identity on a local export boundary."""

    exporter: SpanExporter
    registry: IdentityRegistry

    def __init__(self, exporter: SpanExporter, registry: IdentityRegistry) -> None:
        self.exporter = exporter
        self.registry = registry

    def export(self, spans) -> SpanExportResult:
        retained = [export_copy(span) for span in spans if is_bound_span(span, self.registry)]
        return self.exporter.export(retained) if retained else SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.exporter.force_flush(timeout_millis)


def is_bound_span(span: ReadableSpan, registry: IdentityRegistry) -> bool:
    if not span.instrumentation_scope or span.instrumentation_scope.name != SCOPE_NAME:
        return False
    attrs = span.attributes or {}
    app_id, tenant_id = attrs.get("dify.app.id"), attrs.get("dify.tenant.id")
    if not isinstance(app_id, str) or not isinstance(tenant_id, str):
        return False
    binding = registry.resolve(app_id, tenant_id)
    return bool(
        binding
        and (
            attrs.get("gen_ai.agent.id") == str(binding.agent_app_id)
            and attrs.get("microsoft.tenant.id") == str(binding.microsoft_tenant_id)
        )
    )


class Operation:
    span: Span
    parent_context: Context
    started_ns: int
    ended: bool
    _lock: LockType
    scope: ExecutionScope

    def __init__(self, span: Span, parent: Context, scope: ExecutionScope) -> None:
        self.span = span
        # Keep the ambient OTel span unchanged for existing Dify instrumentation.
        # Adapter parentage travels in a separate context key, never in baggage.
        self.parent_context = context.set_value(BUSINESS_PARENT_KEY, span, parent)
        self.started_ns = time.perf_counter_ns()
        self.ended = False
        self.scope = scope
        self._lock = threading.Lock()

    def finish(self, error_type: str | None = None) -> None:
        with self._lock:
            if self.ended:
                return
            self.ended = True
            if error_type:
                self.span.set_attribute("error.type", error_type[:128])
                self.span.set_status(Status(StatusCode.ERROR))
            else:
                self.span.set_status(Status(StatusCode.OK))
            self.span.end()
        self.scope.discard(self)

    def record_output(self, text: str = "") -> None:
        if self.scope.redacted:
            self.span.set_attribute("gen_ai.output.messages", redacted_message("assistant"))
        elif self.scope.content_policy == "full":
            self.span.set_attribute("gen_ai.output.messages", message_json("assistant", text))


class ExecutionScope:
    """One runner execution; every model attempt and tool invocation gets its own span."""

    observer: SpanObserver
    binding: AgentBinding
    redacted: bool
    content_policy: ContentPolicy
    output: TextCapture
    closed: bool
    failed: bool
    task_id: str
    _lock: LockType
    _active: dict[int, Operation]
    attributes: dict[str, AttributeValue]
    root: Span
    context: Context

    def __init__(
        self, observer: SpanObserver, binding: AgentBinding, identifiers: Mapping[str, str], channel: str
    ) -> None:
        self.observer = observer
        self.binding = binding
        self.content_policy = binding.content_policy or observer.content_policy
        self.redacted = self.content_policy == "redacted"
        self.output = TextCapture()
        self.closed = False
        self.failed = False
        self.task_id = identifiers["dify.task.id"]
        self._lock = threading.Lock()
        self._active: dict[int, Operation] = {}
        self.attributes: dict[str, AttributeValue] = {
            OWN_SPAN: True,
            "dify.app.id": str(binding.dify_app_id),
            "dify.tenant.id": str(binding.dify_tenant_id),
            "gen_ai.agent.id": str(binding.agent_app_id),
            "gen_ai.agent.name": binding.agent_name,
            "microsoft.tenant.id": str(binding.microsoft_tenant_id),
            "microsoft.a365.agent.blueprint.id": str(binding.blueprint_app_id),
            "microsoft.channel.name": channel,
            "dify.content.policy": self.content_policy,
            **identifiers,
        }
        conversation = identifiers.get("dify.conversation.id", identifiers.get("dify.workflow.run.id", self.task_id))
        self.attributes["gen_ai.conversation.id"] = conversation
        self.attributes["microsoft.session.id"] = conversation
        parent = context.get_current()
        self.root = observer.tracer.start_span(
            "invoke_agent",
            kind=SpanKind.SERVER,
            attributes={**self.attributes, "gen_ai.operation.name": "invoke_agent"},
        )
        legacy_sampled = observer.sampler.legacy.should_sample(
            parent, self.root.get_span_context().trace_id, "legacy", SpanKind.INTERNAL
        ).decision.is_sampled()
        legacy_sampled = (
            context.get_value(LEGACY_SAMPLED_KEY, parent)
            if (context.get_value(LEGACY_SAMPLED_KEY, parent) is not None)
            else legacy_sampled
        )
        self.context = context.set_value(BUSINESS_PARENT_KEY, self.root, parent)
        self.context = context.set_value(LEGACY_SAMPLED_KEY, legacy_sampled, self.context)
        self.context = context.set_value(EXECUTION_KEY, self, self.context)
        if self.redacted:
            self.root.set_attribute("gen_ai.input.messages", redacted_message("user"))

    def record_input(self, entity: object) -> None:
        if self.content_policy != "full":
            return
        query = getattr(entity, "query", "")
        inputs = getattr(entity, "inputs", {})
        text = business_json({"query": query, "inputs": inputs}) if inputs else query
        self.root.set_attribute("gen_ai.input.messages", message_json("user", text if isinstance(text, str) else ""))

    def record_model_output(self, text: str) -> None:
        # Queue events supply the final application answer; a model answer is only
        # a fallback for paths that don't publish text chunks (e.g. custom runners).
        if (
            self.content_policy == "full"
            and self.attributes.get("dify.app.mode") != "workflow"
            and not self.output.length
        ):
            self.root.set_attribute("gen_ai.output.messages", message_json("assistant", text))

    def operation(self, operation: str, attributes: Mapping[str, AttributeValue]) -> Operation | None:
        with self._lock:
            if self.closed or len(self._active) >= self.observer.max_operations:
                return None
            parent = context.get_current()
            if context.get_value(EXECUTION_KEY, parent) is not self:
                parent = self.context
            business_parent = context.get_value(BUSINESS_PARENT_KEY, parent)
            span_parent = (
                trace.set_span_in_context(business_parent, parent) if isinstance(business_parent, Span) else parent
            )
            span = self.observer.tracer.start_span(
                operation,
                context=span_parent,
                attributes={**self.attributes, **attributes, "gen_ai.operation.name": operation},
                kind=SpanKind.CLIENT,
            )
            operation_state = Operation(span, parent, self)
            self._active[id(operation_state)] = operation_state
            return operation_state

    def discard(self, operation: Operation) -> None:
        with self._lock:
            self._active.pop(id(operation), None)

    def queue_event(self, task_id: str, event_name: str, event: object | None = None) -> None:
        if task_id != self.task_id or self.closed:
            return
        if event_name in {"error", "workflow_failed", "workflow_partial_succeeded", "stop"}:
            self.failed = True
            self.root.set_attribute("error.type", f"dify.{event_name}")
            self.root.set_attribute("dify.execution.status", event_name)
        elif event_name in {"message_end", "workflow_succeeded"} and self.redacted:
            self.root.set_attribute("gen_ai.output.messages", redacted_message("assistant"))
        if self.content_policy == "full":
            if event_name in {"text_chunk", "message_replace"}:
                if self.attributes.get("dify.app.mode") == "workflow":
                    return  # Model node chunks are not the workflow's final structured outputs.
                text = getattr(event, "text", "")
                if isinstance(text, str):
                    if event_name == "message_replace":
                        self.output = TextCapture()
                    self.output.append(text)
            elif event_name == "agent_message":
                delta = getattr(getattr(event, "chunk", None), "delta", None)
                self.output.append(message_text(getattr(delta, "message", None)))
            elif event_name == "message_end":
                result = getattr(event, "llm_result", None)
                text = message_text(getattr(result, "message", None))
                if text:
                    self.output = TextCapture()
                    self.output.append(text)
            elif event_name == "workflow_succeeded":
                if self.attributes.get("dify.app.mode") == "workflow" or not self.output.length:
                    self.root.set_attribute(
                        "gen_ai.output.messages",
                        message_json("assistant", business_json(getattr(event, "outputs", {}))),
                    )
                return
            if self.output.length:
                self.root.set_attribute("gen_ai.output.messages", message_json("assistant", self.output.text()))

    def close(self, error_type: str | None = None) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            active = list(self._active.values())
        for operation in active:
            operation.finish("cancelled")
        if error_type:
            self.failed = True
            self.root.set_attribute("error.type", error_type[:128])
        self.root.set_status(Status(StatusCode.ERROR if self.failed else StatusCode.OK))
        self.root.end()


class SpanObserver:
    """Creates roots only for database-validated bindings; does not infer user Entra IDs."""

    registry: IdentityRegistry
    tracer: Tracer
    sampler: BusinessSampler
    redacted: bool
    content_policy: ContentPolicy
    max_operations: int

    def __init__(
        self,
        registry: IdentityRegistry,
        tracer: Tracer,
        sampler: BusinessSampler,
        *,
        redacted: bool = False,
        content_policy: ContentPolicy | None = None,
        max_operations: int = 256,
    ) -> None:
        self.registry = registry
        self.tracer = tracer
        self.sampler = sampler
        self.content_policy = content_policy or ("redacted" if redacted else "metadata")
        self.redacted = self.content_policy == "redacted"
        self.max_operations = max_operations

    def begin(self, entity: object, message: object | None = None) -> ExecutionScope | None:
        config = getattr(entity, "app_config", None)
        app_id = _uuid(getattr(config, "app_id", None))
        tenant_id = _uuid(getattr(config, "tenant_id", None))
        if app_id is None or tenant_id is None:
            return None
        binding = self.registry.resolve(app_id, tenant_id)
        if binding is None:
            return None
        identifiers = {"dify.task.id": _uuid(getattr(entity, "task_id", None)) or str(uuid4())}
        mode = getattr(config, "app_mode", None)
        mode = getattr(mode, "value", mode)
        if mode in {"chat", "completion", "agent-chat", "advanced-chat", "workflow"}:
            identifiers["dify.app.mode"] = mode
        for key, value in (
            ("dify.conversation.id", getattr(entity, "conversation_id", None)),
            ("dify.message.id", getattr(message, "id", None)),
            ("dify.workflow.run.id", getattr(entity, "workflow_run_id", None)),
            ("dify.workflow.run.id", getattr(entity, "workflow_execution_id", None)),
        ):
            identifier = _uuid(value)
            if identifier:
                identifiers[key] = identifier
        invoke_from = getattr(entity, "invoke_from", None)
        channel = str(getattr(invoke_from, "value", "dify"))[:64]
        scope = ExecutionScope(self, binding, identifiers, channel)
        with suppress(Exception):
            scope.record_input(entity)
        return scope
