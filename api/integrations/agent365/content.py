"""Bounded, explicit business-content capture for opt-in full telemetry.

Never serialize an invocation entity, model configuration, credential object or
file wholesale. Only text messages and primitive business inputs/results cross
this boundary. Binary attachments, reasoning, tool logs and credential fields do
not. Bounds keep streaming capture and Microsoft's request size predictable.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from itertools import islice
from typing import Literal

ContentPolicy = Literal["metadata", "redacted", "full"]
MAX_CONTENT_BYTES = 8192
MAX_TEXT_CHARS = 4096
_CREDENTIAL_FIELDS = frozenset(
    {
        "credentials",
        "credential",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "client_secret",
        "authorization",
    }
)


def _business_value(value: object, depth: int = 0) -> object:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return value[:MAX_TEXT_CHARS]
    if depth >= 4:
        return "[depth limit]"
    if isinstance(value, Mapping):
        return {
            key[:128]: "[excluded credential]"
            if key.lower().replace("-", "_") in _CREDENTIAL_FIELDS
            else _business_value(item, depth + 1)
            for key, item in islice(value.items(), 32)
            if isinstance(key, str)
        }
    if isinstance(value, list | tuple):
        return [_business_value(item, depth + 1) for item in value[:32]]
    return "[unsupported value]"


def business_json(value: object) -> str:
    """Encode basic business values, retaining valid JSON when an oversized value is clipped."""
    encoded = json.dumps(_business_value(value), ensure_ascii=False, allow_nan=False)
    if len(encoded.encode("utf-8")) <= MAX_CONTENT_BYTES:
        return encoded
    # A bounded preview is explicit and remains valid JSON, unlike slicing JSON bytes.
    preview = encoded.encode("utf-8")[: MAX_CONTENT_BYTES // 4].decode("utf-8", errors="ignore")
    return json.dumps({"truncated": True, "preview": preview}, ensure_ascii=False)


def message_json(role: str, text: str) -> str:
    """Represent text in the Microsoft GenAI message schema without attachments or reasoning."""
    text = text[:MAX_TEXT_CHARS]
    while True:
        encoded = json.dumps([{"role": role, "parts": [{"type": "text", "content": text}]}], ensure_ascii=False)
        if len(encoded.encode("utf-8")) <= MAX_CONTENT_BYTES:
            return encoded
        text = text[: len(text) // 2] + "[truncated]"


def message_text(message: object) -> str:
    """Read only text content from a model message, excluding images, files and tool metadata."""
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content[:MAX_TEXT_CHARS]
    if isinstance(content, list | tuple):
        parts: list[str] = []
        remaining = MAX_TEXT_CHARS
        for part in content[:32]:
            kind = getattr(getattr(part, "type", None), "value", getattr(part, "type", None))
            text = getattr(part, "data", None)
            if kind == "text" and isinstance(text, str):
                parts.append(text[:remaining])
                remaining -= len(parts[-1])
            if remaining <= 0:
                break
        return "".join(parts)
    return ""


def prompt_json(messages: object) -> str:
    """Capture a bounded list of typed model prompts; never inspect callback credentials."""
    captured: list[dict[str, object]] = []
    remaining = MAX_TEXT_CHARS
    if isinstance(messages, Sequence) and not isinstance(messages, str | bytes):
        for message in messages[:16]:
            role = getattr(getattr(message, "role", None), "value", getattr(message, "role", None))
            if role not in {"system", "user", "assistant", "tool"}:
                continue
            text = message_text(message)[:remaining]
            captured.append({"role": role, "parts": [{"type": "text", "content": text}]})
            remaining -= len(text)
            if remaining <= 0:
                break
    encoded = json.dumps(captured, ensure_ascii=False)
    # Preserve a valid message schema even for many non-ASCII messages.
    if len(encoded.encode("utf-8")) > MAX_CONTENT_BYTES:
        return message_json("user", encoded)
    return encoded


class TextCapture:
    """A bounded stream copy. Consuming business generators remains the caller's responsibility."""

    parts: list[str]
    length: int

    def __init__(self) -> None:
        self.parts = []
        self.length = 0

    def append(self, text: str) -> None:
        remaining = MAX_TEXT_CHARS - self.length
        if remaining > 0 and text:
            part = text[:remaining]
            self.parts.append(part)
            self.length += len(part)

    def text(self) -> str:
        return "".join(self.parts)


def tool_text(result: object) -> str:
    """Copy only a yielded text/JSON tool message; metadata, logs and binary blobs are excluded."""
    if isinstance(result, str):
        return result[:MAX_TEXT_CHARS]
    kind = getattr(getattr(result, "type", None), "value", getattr(result, "type", None))
    message = getattr(result, "message", None)
    if kind == "text":
        text = getattr(message, "text", None)
        return text[:MAX_TEXT_CHARS] if isinstance(text, str) else ""
    if kind == "json":
        return business_json(getattr(message, "json_object", None))
    return ""
