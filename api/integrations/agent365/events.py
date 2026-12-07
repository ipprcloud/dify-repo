"""Bounded, allowlisted metadata snapshots, not Microsoft OTLP payloads.

Never serialize an entire TraceTask, ORM object, request, or generator. Prompts,
responses, credentials, exception messages and tool arguments are excluded.
Capture time is explicit and must not be confused with operation start/end.
"""

import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid4

from integrations.agent365.identity import AgentBinding

SUPPORTED_EVENTS = frozenset(
    {
        "workflow",
        "message",
        "tool",
        "node_execution",
        "draft_node_execution",
        "dataset_retrieval",
        "moderation",
        "suggested_question",
        "generate_conversation_name",
        "prompt_generation",
    }
)
ID_FIELDS = ("workflow_run_id", "workflow_id", "message_id", "conversation_id", "node_execution_id")
NUMBER_FIELDS = ("total_tokens", "prompt_tokens", "completion_tokens", "elapsed_time")
STATUSES = frozenset({"running", "succeeded", "failed", "stopped", "paused", "partial-succeeded"})


def build_preview(event_name: str, binding: AgentBinding, payload: Mapping[str, object]) -> str:
    """Copy only supported scalar fields. No object coercion or generator consumption."""
    if event_name not in SUPPORTED_EVENTS:
        raise ValueError("Unsupported preview event")
    attributes: dict[str, str | int | float] = {}
    for key in ID_FIELDS:
        value = payload.get(key)
        if isinstance(value, UUID):
            attributes[key] = str(value)
        elif isinstance(value, str) and len(value) <= 36:
            try:
                attributes[key] = str(UUID(value))
            except ValueError:
                continue
    for key in NUMBER_FIELDS:
        value = payload.get(key)
        if (
            type(value) is int
            and 0 <= value <= 2**63 - 1
            or type(value) is float
            and math.isfinite(value)
            and 0 <= value <= 2**63 - 1
        ):
            attributes[key] = value
    status = payload.get("status")
    if isinstance(status, str) and status in STATUSES:
        attributes["status"] = status
    return json.dumps(
        {
            "schema_version": 1,
            "record_type": "agent365.local_preview",
            "event_id": str(uuid4()),
            "observed_at": datetime.now(UTC).isoformat(),
            "source_event": event_name,
            "dify_tenant_id": str(binding.dify_tenant_id),
            "dify_app_id": str(binding.dify_app_id),
            "microsoft_tenant_id": str(binding.microsoft_tenant_id),
            "agent_app_id": str(binding.agent_app_id),
            "blueprint_app_id": str(binding.blueprint_app_id),
            "attributes": attributes,
        },
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
    )
