"""Small runner/tool hooks; disabled calls do not load OTel, config, or the Microsoft SDK.

Business functions are called exactly once. Exceptions and generator protocol
operations propagate unchanged. The tool proxy attaches context only while the
underlying iterator advances, avoiding context leaks across yielded responses.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar, cast
from uuid import uuid4

if TYPE_CHECKING:
    from integrations.agent365.content import TextCapture
    from integrations.agent365.spans import ExecutionScope, Operation, SpanObserver

P = ParamSpec("P")
R = TypeVar("R")
_span_observer: SpanObserver | None = None


def install(observer: SpanObserver | None) -> None:
    global _span_observer
    _span_observer = observer


def current_scope() -> ExecutionScope | None:
    if _span_observer is None:
        return None
    from opentelemetry import context

    from integrations.agent365.spans import EXECUTION_KEY

    scope = context.get_value(EXECUTION_KEY)
    return scope if getattr(scope, "observer", None) is _span_observer else None


def observe_application(function: Callable[P, R]) -> Callable[P, R]:
    """Decorate a consuming runner, rather than the HTTP/service generator factory."""
    signature = inspect.signature(function)

    @functools.wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        observer = _span_observer
        if observer is None:
            return function(*args, **kwargs)
        scope = None
        token = None
        try:
            from opentelemetry import context

            arguments = signature.bind(*args, **kwargs).arguments
            entity = arguments.get("application_generate_entity")
            if entity is None:
                entity = getattr(arguments.get("self"), "application_generate_entity", None)
            message = arguments.get("message")
            if message is None:
                message = getattr(arguments.get("self"), "message", None)
            scope = observer.begin(entity, message)
            if scope:
                token = context.attach(scope.context)
        except Exception:
            if scope:
                with _ignore_observer_errors():
                    scope.close("observer_setup_failed")
            scope = None
        error_type = None
        try:
            return function(*args, **kwargs)
        except BaseException as exc:
            error_type = "cancelled" if isinstance(exc, GeneratorExit) else type(exc).__name__
            raise
        finally:
            if scope:
                with _ignore_observer_errors():
                    scope.close(error_type)
            if token is not None:
                with _ignore_observer_errors():
                    context.detach(token)

    return wrapped


def _ignore_observer_errors():
    from contextlib import suppress

    return suppress(Exception)


def model_callbacks(callbacks, provider: str):
    """Copy only when observing; preserve original callback objects and their order."""
    try:
        scope = current_scope()
        if scope is None:
            return callbacks
        from integrations.agent365.callbacks import ModelObservationCallback

        return [*(callbacks or []), ModelObservationCallback(scope, provider)]
    except Exception:
        return callbacks


def observe_queue_event(task_id: str, event_name: str, event: object | None = None) -> None:
    try:
        scope = current_scope()
        if scope:
            scope.queue_event(task_id, event_name, event)
    except Exception:
        return


class ObservedToolGenerator(Generator):
    """Transparent send/throw/close proxy; never consume or buffer a yielded value."""

    generator: Generator
    scope: ExecutionScope
    tool_name: str
    operation: Operation | None
    finished: bool
    parameters: object
    output: TextCapture

    def __init__(self, generator: Generator, scope: ExecutionScope, tool_name: str, parameters: object = None) -> None:
        from integrations.agent365.content import TextCapture

        self.generator = generator
        self.scope = scope
        self.tool_name = tool_name[:128]
        self.operation: Operation | None = None
        self.finished = False
        self.parameters = parameters if scope.content_policy == "full" else None
        self.output = TextCapture()

    def _advance(self, function: Callable[..., Any], *args):
        token = None
        try:
            from opentelemetry import context

            if not self.finished and self.operation is None:
                self.operation = self.scope.operation(
                    "execute_tool",
                    {
                        "gen_ai.tool.name": self.tool_name,
                        "gen_ai.tool.type": "function",
                        "gen_ai.tool.call.id": str(uuid4()),
                    },
                )
                if self.operation and self.scope.redacted:
                    self.operation.span.set_attribute("gen_ai.tool.call.arguments", "[redacted]")
                elif self.operation and self.scope.content_policy == "full":
                    from integrations.agent365.content import business_json

                    self.operation.span.set_attribute("gen_ai.tool.call.arguments", business_json(self.parameters))
            if self.operation and not self.operation.ended:
                token = context.attach(self.operation.parent_context)
        except Exception:
            token = None
        try:
            result = function(*args)
            if self.operation and self.scope.redacted:
                with _ignore_observer_errors():
                    self.operation.span.set_attribute("gen_ai.tool.call.result", "[redacted]")
            elif self.operation and self.scope.content_policy == "full":
                with _ignore_observer_errors():
                    from integrations.agent365.content import business_json, tool_text

                    self.output.append(tool_text(result))
                    self.operation.span.set_attribute("gen_ai.tool.call.result", business_json(self.output.text()))
            return result
        except BaseException as exc:
            self.finished = True
            if self.operation:
                with _ignore_observer_errors():
                    self.operation.finish(
                        None
                        if isinstance(exc, StopIteration)
                        else ("cancelled" if isinstance(exc, GeneratorExit) else type(exc).__name__)
                    )
            raise
        finally:
            if token is not None:
                with _ignore_observer_errors():
                    context.detach(token)

    def send(self, value):
        return self._advance(self.generator.send, value)

    def throw(self, *args):
        return self._advance(self.generator.throw, *args)

    def close(self):
        token = None
        if self.operation and not self.operation.ended:
            with _ignore_observer_errors():
                from opentelemetry import context

                token = context.attach(self.operation.parent_context)
        try:
            return self.generator.close()
        finally:
            self.finished = True
            if self.operation:
                with _ignore_observer_errors():
                    self.operation.finish("cancelled")
            if token is not None:
                with _ignore_observer_errors():
                    context.detach(token)


def observe_tool(function: Callable[P, R]) -> Callable[P, R]:
    signature = inspect.signature(function)

    @functools.wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        result = function(*args, **kwargs)
        if _span_observer is None:
            return result
        try:
            scope = current_scope()
            arguments = signature.bind(*args, **kwargs).arguments
            # Explicit identities supplied by ToolEngine must agree with the scope.
            if scope and arguments.get("app_id") not in (None, str(scope.binding.dify_app_id)):
                return result
            if scope and isinstance(result, Generator):
                tool = arguments.get("tool")
                if tool is not None:
                    name = tool.entity.identity.name
                    return cast(R, ObservedToolGenerator(result, scope, str(name), arguments.get("tool_parameters")))
        except Exception:
            return result
        return result

    return wrapped
