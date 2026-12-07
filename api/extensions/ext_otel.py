"""Single shared OTel initialization for legacy telemetry and opt-in Agent365 spans.

Bindings are validated by ext_agent365 first. Legacy destinations/instrumentation
remain controlled by ENABLE_OTEL. Agent365 failures are isolated and logged
without raw configuration, credentials or validation input.
"""

import atexit
import logging
import os
import platform
import socket
from typing import Union

from configs import dify_config
from dify_app import DifyApp

logger = logging.getLogger(__name__)


def init_app(app: DifyApp):
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter as GRPCMetricExporter
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GRPCSpanExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter as HTTPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter as HTTPSpanExporter
    from opentelemetry.metrics import set_meter_provider
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import ConsoleMetricExporter, PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor,
        ConsoleSpanExporter,
    )
    from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio
    from opentelemetry.semconv._incubating.attributes.deployment_attributes import (  # type: ignore[import-untyped]
        DEPLOYMENT_ENVIRONMENT_NAME,
    )
    from opentelemetry.semconv._incubating.attributes.host_attributes import (  # type: ignore[import-untyped]
        HOST_ARCH,
        HOST_ID,
        HOST_NAME,
    )
    from opentelemetry.semconv._incubating.attributes.os_attributes import (  # type: ignore[import-untyped]
        OS_DESCRIPTION,
        OS_TYPE,
        OS_VERSION,
    )
    from opentelemetry.semconv._incubating.attributes.process_attributes import (  # type: ignore[import-untyped]
        PROCESS_PID,
    )
    from opentelemetry.semconv.attributes.service_attributes import (  # type: ignore[import-untyped]
        SERVICE_NAME,
        SERVICE_VERSION,
    )
    from opentelemetry.trace import get_tracer_provider, set_tracer_provider

    from extensions.otel.instrumentation import init_instruments
    from extensions.otel.runtime import setup_context_propagation, shutdown_tracer

    if app.extensions.get("dify_otel_provider") is not None:
        return
    if isinstance(get_tracer_provider(), TracerProvider):
        logger.warning("OTel provider already configured externally; skipping duplicate initialization")
        return
    setup_context_propagation()
    # Initialize OpenTelemetry
    # Follow Semantic Convertions 1.32.0 to define resource attributes
    resource = Resource(
        attributes={
            SERVICE_NAME: dify_config.APPLICATION_NAME,
            SERVICE_VERSION: f"dify-{dify_config.project.version}-{dify_config.COMMIT_SHA}",
            PROCESS_PID: os.getpid(),
            DEPLOYMENT_ENVIRONMENT_NAME: f"{dify_config.DEPLOY_ENV}-{dify_config.EDITION}",
            HOST_NAME: socket.gethostname(),
            HOST_ARCH: platform.machine(),
            "custom.deployment.git_commit": dify_config.COMMIT_SHA,
            HOST_ID: platform.node(),
            OS_TYPE: platform.system().lower(),
            OS_DESCRIPTION: platform.platform(),
            OS_VERSION: platform.version(),
        }
    )
    exporter: Union[GRPCSpanExporter, HTTPSpanExporter, ConsoleSpanExporter]
    metric_exporter: Union[GRPCMetricExporter, HTTPMetricExporter, ConsoleMetricExporter]
    protocol = (dify_config.OTEL_EXPORTER_OTLP_PROTOCOL or "").lower()
    if dify_config.OTEL_EXPORTER_TYPE == "otlp":
        if protocol == "grpc":
            # Auto-detect TLS: https:// uses secure, everything else is insecure
            endpoint = dify_config.OTLP_BASE_ENDPOINT
            insecure = not endpoint.startswith("https://")

            # Header field names must consist of lowercase letters, check RFC7540
            grpc_headers = (
                (("authorization", f"Bearer {dify_config.OTLP_API_KEY}"),) if dify_config.OTLP_API_KEY else ()
            )

            exporter = GRPCSpanExporter(
                endpoint=endpoint,
                headers=grpc_headers,
                insecure=insecure,
            )
            metric_exporter = GRPCMetricExporter(
                endpoint=endpoint,
                headers=grpc_headers,
                insecure=insecure,
            )
        else:
            headers = {"Authorization": f"Bearer {dify_config.OTLP_API_KEY}"} if dify_config.OTLP_API_KEY else None

            trace_endpoint = dify_config.OTLP_TRACE_ENDPOINT
            if not trace_endpoint:
                trace_endpoint = dify_config.OTLP_BASE_ENDPOINT + "/v1/traces"
            exporter = HTTPSpanExporter(
                endpoint=trace_endpoint,
                headers=headers,
            )

            metric_endpoint = dify_config.OTLP_METRIC_ENDPOINT
            if not metric_endpoint:
                metric_endpoint = dify_config.OTLP_BASE_ENDPOINT + "/v1/metrics"
            metric_exporter = HTTPMetricExporter(
                endpoint=metric_endpoint,
                headers=headers,
            )
    else:
        exporter = ConsoleSpanExporter()
        metric_exporter = ConsoleMetricExporter()

    provider = None
    use_business_spans = dify_config.AGENT365_ENABLED and dify_config.AGENT365_SPANS_ENABLED
    binding_data = app.extensions.get("agent365_bindings")
    if use_business_spans and binding_data is not None:
        try:
            from integrations.agent365.pipeline import configure

            registry, bindings = binding_data
            provider = configure(
                dify_config, resource, registry, bindings, exporter if dify_config.ENABLE_OTEL else None
            )
            app.extensions["agent365_span_status"] = {
                "spans_enabled": True,
                "microsoft_export_requested": dify_config.AGENT365_EXPORT_ENABLED,
                "customer_ingestion_verified": False,
            }
        except Exception as exc:
            logger.warning("Agent365 span setup disabled (%s)", type(exc).__name__)
            from integrations.agent365.observation import install

            install(None)
            app.extensions["agent365_span_status"] = {"spans_enabled": False, "error_type": type(exc).__name__}
            # A third-party setup call may have registered a provider before failing.
            # Never attempt to replace that global singleton.
            current_provider = get_tracer_provider()
            if isinstance(current_provider, TracerProvider):
                provider = current_provider
                if dify_config.ENABLE_OTEL:
                    provider.add_span_processor(BatchSpanProcessor(exporter))
    if provider is None and dify_config.ENABLE_OTEL:
        provider = TracerProvider(resource=resource, sampler=ParentBasedTraceIdRatio(dify_config.OTEL_SAMPLING_RATE))
        set_tracer_provider(provider)
        provider.add_span_processor(
            BatchSpanProcessor(
                exporter,
                max_queue_size=dify_config.OTEL_MAX_QUEUE_SIZE,
                schedule_delay_millis=dify_config.OTEL_BATCH_EXPORT_SCHEDULE_DELAY,
                max_export_batch_size=dify_config.OTEL_MAX_EXPORT_BATCH_SIZE,
                export_timeout_millis=dify_config.OTEL_BATCH_EXPORT_TIMEOUT,
            )
        )
    if not dify_config.ENABLE_OTEL:
        exporter.shutdown()
        metric_exporter.shutdown()
    else:
        reader = PeriodicExportingMetricReader(
            metric_exporter,
            export_interval_millis=dify_config.OTEL_METRIC_EXPORT_INTERVAL,
            export_timeout_millis=dify_config.OTEL_METRIC_EXPORT_TIMEOUT,
        )
        set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))
        init_instruments(app)

    if provider is None:
        return
    app.extensions["dify_otel_provider"] = provider

    atexit.register(shutdown_tracer)


def is_enabled():
    return dify_config.ENABLE_OTEL or (dify_config.AGENT365_ENABLED and dify_config.AGENT365_SPANS_ENABLED)
