"""Opt-in Agent365 preview, business spans and S2S export, independent of enterprise gates."""

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings


class Agent365Config(BaseSettings):
    AGENT365_ENABLED: bool = Field(default=False, description="Enable Agent365 adapter and metadata preview")
    AGENT365_SPANS_ENABLED: bool = Field(
        default=False, description="Enable business spans; console until export enabled"
    )
    AGENT365_EXPORT_ENABLED: bool = Field(default=False, description="Enable Microsoft S2S export; also requires spans")
    AGENT365_CONTENT_POLICY: Literal["metadata", "redacted", "full"] = "metadata"
    AGENT365_CREDENTIALS_JSON: SecretStr = SecretStr("[]")
    AGENT365_TOKEN_TIMEOUT_SECONDS: float = Field(default=10, ge=1, le=30)
    AGENT365_MAX_ACTIVE_OPERATIONS: int = Field(default=256, ge=1, le=4096)
    AGENT365_EXPORT_QUEUE_SIZE: int = Field(default=256, ge=1, le=10000)
    AGENT365_EXPORT_BATCH_SIZE: int = Field(default=64, ge=1, le=512)
    AGENT365_EXPORT_DELAY_MS: int = Field(default=5000, ge=100, le=60000)
    AGENT365_EXPORT_TIMEOUT_MS: int = Field(default=10000, ge=1000, le=30000)
    # Distro detects these standard variables independently of Dify's OTLP_* settings.
    # Model them explicitly so initialization can reject unintended extra destinations.
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT: str = ""
    OTEL_EXPORTER_OTLP_METRICS_ENDPOINT: str = ""
    OTEL_EXPORTER_OTLP_LOGS_ENDPOINT: str = ""
    AGENT365_BINDINGS_JSON: str = Field(default="[]", max_length=1_048_576)
    AGENT365_QUEUE_SIZE: int = Field(default=256, ge=1, le=10000)
    AGENT365_MAX_EVENT_BYTES: int = Field(default=8192, ge=1024, le=65536)
    AGENT365_MAX_EVENT_AGE_SECONDS: int = Field(default=60, ge=1, le=3600)
