"""Immutable deployment-owned bindings; an unknown application never gets a fallback identity."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from integrations.agent365.content import ContentPolicy


class AgentBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dify_tenant_id: UUID
    dify_app_id: UUID
    microsoft_tenant_id: UUID
    blueprint_app_id: UUID
    agent_app_id: UUID
    enabled: bool = True
    agent_name: str = Field(min_length=1, max_length=128)
    content_policy: ContentPolicy | None = None


class IdentityRegistry:
    """Unique app and Microsoft instance bindings, validated before observation starts.

    The extension checks app ownership against Dify's database. When event context
    contains a tenant ID, it must agree with that verified deployment binding.
    """

    _bindings: dict[str, AgentBinding]

    def __init__(self, bindings: list[AgentBinding]) -> None:
        self._bindings = {}
        identities: set[tuple[UUID, UUID]] = set()
        for binding in bindings:
            app_id = str(binding.dify_app_id)
            identity = (binding.microsoft_tenant_id, binding.agent_app_id)
            if app_id in self._bindings or identity in identities:
                raise ValueError("Duplicate application or Microsoft instance binding")
            self._bindings[app_id] = binding
            identities.add(identity)

    def resolve(self, app_id: str, tenant_id: str | None = None) -> AgentBinding | None:
        try:
            binding = self._bindings.get(str(UUID(app_id)))
            if not binding or not binding.enabled:
                return None
            if tenant_id is not None and UUID(tenant_id) != binding.dify_tenant_id:
                return None
            return binding
        except (ValueError, TypeError, AttributeError):
            return None


def parse_bindings(raw: str) -> list[AgentBinding]:
    """Parse bounded configuration without ever evaluating or importing its contents."""
    if len(raw.encode("utf-8")) > 1_048_576:
        raise ValueError("Binding configuration exceeds size limit")
    bindings = TypeAdapter(list[AgentBinding]).validate_json(raw)
    IdentityRegistry(bindings)  # Check ambiguity even for disabled bindings.
    return bindings
