"""One provider for Dify and Agent365, using the pinned Distro's public setup API.

Dify retains control over existing instrumentation, sampler and OTLP settings.
Distro auto-instrumentation, log collection, disk replay and SDK self-telemetry
are disabled. No customer endpoint is contacted merely by initializing spans.
"""

from __future__ import annotations

import os
from contextlib import suppress
from importlib.metadata import entry_points
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter

from integrations.agent365.identity import AgentBinding, IdentityRegistry
from integrations.agent365.observation import install
from integrations.agent365.spans import (
    SCOPE_NAME,
    BoundExporter,
    BusinessSampler,
    LegacyExporter,
    SpanObserver,
    export_copy,
    is_bound_span,
)
from integrations.agent365.token_resolver import AgentTokenResolver, parse_credentials

if TYPE_CHECKING:
    from configs.app_config import DifyConfig


def configure(
    config: DifyConfig,
    resource: Resource,
    registry: IdentityRegistry,
    bindings: list[AgentBinding],
    legacy_exporter: SpanExporter | None = None,
) -> TracerProvider:
    """Configure once at startup; validate all local settings before registering globals."""
    if config.AGENT365_EXPORT_BATCH_SIZE > config.AGENT365_EXPORT_QUEUE_SIZE:
        raise ValueError("Agent365 batch size exceeds queue capacity")
    sampler = BusinessSampler(config.OTEL_SAMPLING_RATE if config.ENABLE_OTEL else 0)
    policies = {binding.content_policy or config.AGENT365_CONTENT_POLICY for binding in bindings if binding.enabled}
    # Full content is bounded per field; smaller batches also bound the wire request
    # under Microsoft's 1 MB limit, including JSON escaping and span metadata.
    batch_size = min(config.AGENT365_EXPORT_BATCH_SIZE, 8) if "full" in policies else config.AGENT365_EXPORT_BATCH_SIZE
    # Complete local validation before starting any batch worker or installing globals.
    if config.AGENT365_EXPORT_ENABLED:
        if "metadata" in policies:
            raise ValueError("Microsoft export requires an explicit redacted or full content policy")
        credentials = parse_credentials(config.AGENT365_CREDENTIALS_JSON.get_secret_value())
        resolver = AgentTokenResolver(bindings, credentials, timeout=config.AGENT365_TOKEN_TIMEOUT_SECONDS)
        if not any(binding.enabled for binding in bindings):
            raise ValueError("Microsoft export requires an enabled application binding")
        # Standard OTLP env vars would make Distro silently add another destination.
        # Read them through the configuration model; preserve Dify's OTLP_* path.
        if any(
            getattr(config, key, "")
            for key in (
                "OTEL_EXPORTER_OTLP_ENDPOINT",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
                "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
            )
        ):
            raise ValueError("Configure existing OTLP destinations through Dify OTLP_* settings")
        from microsoft.opentelemetry import use_microsoft_opentelemetry
        from microsoft.opentelemetry.a365.core.exporters.enriched_span import EnrichedReadableSpan
        from microsoft.opentelemetry.a365.core.exporters.enriching_span_processor import (
            register_span_enricher,
            unregister_span_enricher,
        )

        def enforce_binding(span: ReadableSpan) -> ReadableSpan:
            # Distro falls back to the original span if an enricher raises, so
            # mapper/sanitizer failures must take the explicit rejection path.
            with suppress(Exception):
                if is_bound_span(span, registry):
                    attributes = span.attributes or {}
                    binding = registry.resolve(attributes["dify.app.id"], attributes["dify.tenant.id"])
                    if binding:
                        return export_copy(span, binding.content_policy or config.AGENT365_CONTENT_POLICY)
            # Only the Microsoft export copy is changed. Native Dify/third-party
            # spans, even with forged baggage, cannot inherit an agent identity.
            return EnrichedReadableSpan(
                span,
                extra_attributes={},
                excluded_attribute_keys={"gen_ai.operation.name", "gen_ai.agent.id", "microsoft.tenant.id"},
            )

        # Process-startup SDK bridge, never a read of configuration from os.environ.
        # Persist across fork so the SDK cannot start its separate usage telemetry.
        os.environ["MICROSOFT_OTEL_SDKSTATS_DISABLED"] = "true"
        instrumentation_options = {
            item.name: {"enabled": False} for item in entry_points(group="opentelemetry_instrumentor")
        }
    if config.AGENT365_EXPORT_ENABLED:
        registered = False
        try:
            register_span_enricher(enforce_binding)
            registered = True
            use_microsoft_opentelemetry(
                enable_a365=True,
                enable_azure_monitor=False,
                enable_console=False,
                disable_logging=True,
                disable_metrics=True,
                resource=resource,
                span_processors=[],
                instrumentation_options=instrumentation_options,
                a365_enable_observability_exporter=True,
                a365_token_resolver=resolver,
                a365_use_s2s_endpoint=True,
                a365_exporter_disable_offline_storage=True,
                a365_max_queue_size=config.AGENT365_EXPORT_QUEUE_SIZE,
                a365_max_export_batch_size=batch_size,
                a365_scheduled_delay_ms=config.AGENT365_EXPORT_DELAY_MS,
                a365_exporter_timeout_ms=config.AGENT365_EXPORT_TIMEOUT_MS,
            )
            provider = trace.get_tracer_provider()
            if not isinstance(provider, TracerProvider):
                raise RuntimeError("Distro did not install an SDK tracer provider")
        except Exception:
            if registered:
                unregister_span_enricher()
            raise
        # 1.5.0's public setup does not accept a sampler for its bare provider.
        # Assign the SDK's public sampler property during single-threaded startup,
        # before any business span can be created. Never replace a live provider.
        provider.sampler = sampler
    else:
        provider = TracerProvider(resource=resource, sampler=sampler)
        provider.add_span_processor(
            BatchSpanProcessor(
                BoundExporter(ConsoleSpanExporter(), registry),
                max_queue_size=config.AGENT365_EXPORT_QUEUE_SIZE,
                max_export_batch_size=batch_size,
                schedule_delay_millis=config.AGENT365_EXPORT_DELAY_MS,
                export_timeout_millis=config.AGENT365_EXPORT_TIMEOUT_MS,
            )
        )
        trace.set_tracer_provider(provider)
    # Start the original destination's worker only after SDK setup succeeds. A
    # failed Microsoft setup leaves its exporter usable by ext_otel's fallback.
    if legacy_exporter is not None:
        provider.add_span_processor(
            BatchSpanProcessor(
                LegacyExporter(legacy_exporter),
                max_queue_size=config.OTEL_MAX_QUEUE_SIZE,
                max_export_batch_size=config.OTEL_MAX_EXPORT_BATCH_SIZE,
                schedule_delay_millis=config.OTEL_BATCH_EXPORT_SCHEDULE_DELAY,
                export_timeout_millis=config.OTEL_BATCH_EXPORT_TIMEOUT,
            )
        )
    install(
        SpanObserver(
            registry,
            provider.get_tracer(SCOPE_NAME),
            sampler,
            content_policy=config.AGENT365_CONTENT_POLICY,
            max_operations=config.AGENT365_MAX_ACTIVE_OPERATIONS,
        )
    )
    return provider
