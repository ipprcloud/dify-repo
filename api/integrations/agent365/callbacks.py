"""Duck-typed Dify LLM callbacks; credentials are ignored under every content policy.

Not importing the model runtime base keeps telemetry usable in isolated tests and
avoids adding another import cycle. Dify invokes these methods by protocol.
"""

from __future__ import annotations

import time

from integrations.agent365.content import message_text, prompt_json
from integrations.agent365.spans import ExecutionScope, Operation, redacted_message


class ModelObservationCallback:
    raise_error = False
    scope: ExecutionScope
    provider: str
    operation: Operation | None
    first_chunk: bool

    def __init__(self, scope: ExecutionScope, provider: str) -> None:
        self.scope = scope
        self.provider = provider[:128]
        self.operation: Operation | None = None
        self.first_chunk = False

    def on_before_invoke(self, llm_instance=None, model="", prompt_messages=None, **kwargs) -> None:
        try:
            if self.operation:
                self.operation.finish("interrupted")
            self.first_chunk = False
            self.operation = self.scope.operation(
                "chat", {"gen_ai.request.model": str(model)[:128], "gen_ai.provider.name": self.provider}
            )
            if self.operation and self.scope.redacted:
                self.operation.span.set_attribute("gen_ai.input.messages", redacted_message("user"))
            elif self.operation and self.scope.content_policy == "full":
                self.operation.span.set_attribute("gen_ai.input.messages", prompt_json(prompt_messages))
        except Exception:
            return

    def on_new_chunk(self, llm_instance=None, chunk=None, **kwargs) -> None:
        try:
            if self.operation and not self.first_chunk:
                self.first_chunk = True
                self.operation.span.set_attribute(
                    "dify.time_to_first_chunk_ms", (time.perf_counter_ns() - self.operation.started_ns) / 1_000_000
                )
        except Exception:
            return

    def on_after_invoke(self, llm_instance=None, result=None, **kwargs) -> None:
        try:
            if self.operation:
                usage = getattr(result, "usage", None)
                for attribute, field in (
                    ("gen_ai.usage.input_tokens", "prompt_tokens"),
                    ("gen_ai.usage.output_tokens", "completion_tokens"),
                ):
                    value = getattr(usage, field, None)
                    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10**12:
                        self.operation.span.set_attribute(attribute, value)
                text = message_text(getattr(result, "message", None)) if self.scope.content_policy == "full" else ""
                self.operation.record_output(text)
                self.scope.record_model_output(text)
                self.operation.finish()
        except Exception:
            return

    def on_invoke_error(self, llm_instance=None, ex=None, **kwargs) -> None:
        try:
            if self.operation:
                self.operation.finish(type(ex).__name__)
        except Exception:
            return
