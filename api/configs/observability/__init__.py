from configs.observability.agent365 import Agent365Config
from configs.observability.otel.otel_config import OTelConfig


class ObservabilityConfig(OTelConfig, Agent365Config):
    """
    Observability configuration settings
    """

    pass
