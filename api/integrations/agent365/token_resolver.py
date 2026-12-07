"""Deployment-owned Blueprint FMI exchange, cached independently for every agent identity.

Only the export worker calls this resolver. It never uses Dify model credentials or
caller-provided identity. Responses are obtained from MSAL's trusted authority;
the claim checks below are additional identity/audience checks, not JWT signature
verification. Secrets and raw MSAL responses must never enter diagnostic logs.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
from _thread import LockType
from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr, TypeAdapter

from integrations.agent365.identity import AgentBinding

logger = logging.getLogger(__name__)
RESOURCE_ID = "9b975845-388f-4429-889e-eab1ef63949c"
OBSERVABILITY_SCOPE = f"api://{RESOURCE_ID}/.default"
EXCHANGE_SCOPE = "api://AzureADTokenExchange/.default"


class BlueprintCredential(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    microsoft_tenant_id: UUID
    blueprint_app_id: UUID
    client_secret: SecretStr


def parse_credentials(raw: str) -> list[BlueprintCredential]:
    if len(raw.encode("utf-8")) > 1_048_576:
        raise ValueError("Credential configuration exceeds size limit")
    credentials = TypeAdapter(list[BlueprintCredential]).validate_json(raw)
    keys = {(item.microsoft_tenant_id, item.blueprint_app_id) for item in credentials}
    if len(keys) != len(credentials) or any(not item.client_secret.get_secret_value() for item in credentials):
        raise ValueError("Ambiguous or empty Blueprint credentials")
    return credentials


def _validate_token(token: str, binding: AgentBinding, now: float) -> float:
    if len(token) > 65536:
        raise ValueError("Token size exceeded")
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if claims.get("tid") != str(binding.microsoft_tenant_id):
        raise ValueError("Token tenant mismatch")
    if claims.get("azp", claims.get("appid")) != str(binding.agent_app_id):
        raise ValueError("Token agent mismatch")
    if claims.get("aud") not in {RESOURCE_ID, f"api://{RESOURCE_ID}"}:
        raise ValueError("Token audience mismatch")
    expiry = float(claims["exp"])
    if not now + 60 < expiry < now + 86400:
        raise ValueError("Token expiry outside accepted window")
    return expiry


class AgentTokenResolver:
    """Bounded by configured bindings; unknown identities never allocate cache entries.

    A per-instance lock prevents concurrent refresh. Failed exchange is cooled down
    for five seconds. Forked processes discard tokens and locks before first use.
    """

    _bindings: dict[tuple[str, str], AgentBinding]
    _credentials: dict[tuple[UUID, UUID], BlueprintCredential]
    _cache: dict[tuple[str, str], tuple[str, float]]
    _fail_until: dict[tuple[str, str], float]
    _locks: dict[tuple[str, str], LockType]
    _factory: Callable[..., Any]
    _clock: Callable[[], float]
    _timeout: float
    _pid: int

    def __init__(
        self,
        bindings: list[AgentBinding],
        credentials: list[BlueprintCredential],
        *,
        timeout: float = 10,
        factory: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if factory is None:
            from msal import ConfidentialClientApplication

            factory = ConfidentialClientApplication
        self._bindings = {(str(b.agent_app_id), str(b.microsoft_tenant_id)): b for b in bindings if b.enabled}
        self._credentials = {(c.microsoft_tenant_id, c.blueprint_app_id): c for c in credentials}
        for binding in self._bindings.values():
            if (binding.microsoft_tenant_id, binding.blueprint_app_id) not in self._credentials:
                raise ValueError("Missing Blueprint credential for an enabled binding")
        self._factory = factory
        self._clock = clock
        self._timeout = timeout
        self.after_fork()
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self.after_fork)

    def after_fork(self) -> None:
        self._pid = os.getpid()
        self._cache = {}
        self._fail_until = {}
        self._locks = {key: threading.Lock() for key in self._bindings}

    def __call__(self, agent_id: str, tenant_id: str) -> str | None:
        try:
            key = (str(UUID(agent_id)), str(UUID(tenant_id)))
        except (ValueError, TypeError, AttributeError):
            return None
        binding = self._bindings.get(key)
        if binding is None:
            return None
        if self._pid != os.getpid():
            self.after_fork()
        with self._locks[key]:
            now = self._clock()
            cached = self._cache.get(key)
            if cached and now < cached[1] - 60:
                return cached[0]
            if now < self._fail_until.get(key, 0):
                return None
            try:
                credential = self._credentials[(binding.microsoft_tenant_id, binding.blueprint_app_id)]
                authority = f"https://login.microsoftonline.com/{binding.microsoft_tenant_id}"
                blueprint = self._factory(
                    client_id=str(binding.blueprint_app_id),
                    client_credential=credential.client_secret.get_secret_value(),
                    authority=authority,
                    timeout=self._timeout,
                )
                # MSAL 1.35 accepts extension form fields through data, not a
                # top-level fmi_path keyword. Each refresh creates a new client,
                # so MSAL's scope-only cache cannot mix different instance paths.
                exchange = blueprint.acquire_token_for_client(
                    scopes=[EXCHANGE_SCOPE], data={"fmi_path": str(binding.agent_app_id)}
                )
                assertion = exchange.get("access_token") if isinstance(exchange, dict) else None
                if not isinstance(assertion, str) or not assertion:
                    raise ValueError("FMI exchange failed")
                instance = self._factory(
                    client_id=str(binding.agent_app_id),
                    client_credential={"client_assertion": assertion},
                    authority=authority,
                    timeout=self._timeout,
                )
                result = instance.acquire_token_for_client(scopes=[OBSERVABILITY_SCOPE])
                token = result.get("access_token") if isinstance(result, dict) else None
                if not isinstance(token, str):
                    raise ValueError("Observability exchange failed")
                expiry = _validate_token(token, binding, self._clock())
                self._cache[key] = (token, expiry)
                self._fail_until.pop(key, None)
                return token
            except Exception as exc:
                self._cache.pop(key, None)
                self._fail_until[key] = self._clock() + 5
                logger.warning("Agent365 token exchange failed (%s)", type(exc).__name__)
                return None
