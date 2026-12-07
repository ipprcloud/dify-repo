"""Narrow event hooks that never modify TraceTask, routing gates, or business payloads.

The queue hook is authoritative for normal trace tasks. The gateway hook is only
used for enterprise-only events that would otherwise be discarded before enqueue.
No Microsoft SDK, configuration, or database imports occur on the disabled path.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.ops.ops_trace_manager import TraceTask
    from integrations.agent365.runtime import PreviewObserver

_observer: PreviewObserver | None = None


def set_observer(observer: PreviewObserver | None) -> None:
    """Startup-only installation; close the previous preview if a Flask app is rebuilt."""
    global _observer
    previous = _observer
    _observer = observer
    if previous is not None and previous is not observer:
        previous.close()


def after_fork() -> None:
    if _observer is not None:
        _observer.after_fork()


def shutdown() -> None:
    if _observer is not None:
        _observer.close()


def observe_event(event_name: str, context: Mapping[str, object], payload: Mapping[str, object]) -> None:
    observer = _observer
    if observer is None:
        return
    try:
        app_id = context.get("app_id")
        tenant_id = context.get("tenant_id")
        if not isinstance(app_id, str) or (tenant_id is not None and not isinstance(tenant_id, str)):
            return
        observer.observe(event_name, app_id, tenant_id, payload)
    except Exception:
        # No exception text: payloads may contain credentials. Runtime counts its own failures.
        return


def observe_task(task: TraceTask, app_id: str | None) -> None:
    """Observe only scalar task metadata, without invoking task.execute() or touching its kwargs."""
    if _observer is None or app_id is None:
        return
    try:
        payload = {
            key: task.kwargs.get(key)
            for key in (
                "workflow_run_id",
                "workflow_id",
                "message_id",
                "conversation_id",
                "node_execution_id",
                "total_tokens",
                "prompt_tokens",
                "completion_tokens",
                "elapsed_time",
                "status",
            )
        }
        for key, value in (
            ("workflow_run_id", task.workflow_run_id),
            ("message_id", task.message_id),
            ("conversation_id", task.conversation_id),
            ("total_tokens", task.workflow_total_tokens),
        ):
            if value is not None:
                payload[key] = value
        observe_event(task.trace_type, {"app_id": app_id, "tenant_id": task.kwargs.get("tenant_id")}, payload)
    except Exception:
        return
