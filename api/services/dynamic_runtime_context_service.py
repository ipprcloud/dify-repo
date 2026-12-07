"""Helpers for propagating request-scoped dynamic runtime context.

The Redis key prefix intentionally remains ``dynamic_api_key:*`` for backward
compatibility with existing mappings, even though the stored payload now
contains API key, passthrough user, and external environment override data.
"""

import base64
import binascii
import json
import logging
import uuid
from contextvars import ContextVar
from typing import NotRequired, TypedDict

from flask import g, has_request_context, request

from configs import dify_config
from extensions.ext_redis import redis_client

logger = logging.getLogger(__name__)

DYNAMIC_API_KEY_HEADER = "Upstream-Api-Key"
DYNAMIC_USER_HEADER = "Upstream-Passthrough-User"
DYNAMIC_ENV_VARIABLES_HEADER = "Upstream-Env-Variables"
REQUEST_DYNAMIC_API_KEY_ATTR = "dynamic_api_key"
REQUEST_PASSTHROUGH_USER_ATTR = "dynamic_user"
REQUEST_ENV_OVERRIDES_ATTR = "dynamic_env_overrides"
REQUEST_EFFECTIVE_USER_ATTR = REQUEST_PASSTHROUGH_USER_ATTR
REQUEST_DYNAMIC_BINDING_ID_ATTR = "dynamic_binding_id"
DYNAMIC_RUNTIME_CONTEXT_VERSION = 2
DYNAMIC_API_KEY_TTL = 86400

_current_binding_id: ContextVar[str | None] = ContextVar("dynamic_runtime_context_binding_id", default=None)
_current_task_id: ContextVar[str | None] = ContextVar("dynamic_runtime_context_task_id", default=None)
_current_conversation_id: ContextVar[str | None] = ContextVar("dynamic_runtime_context_conversation_id", default=None)


class DynamicRuntimeContext(TypedDict):
    version: int
    api_key: NotRequired[str]
    passthrough_user: NotRequired[str]
    env_overrides: NotRequired[dict[str, object]]


class DynamicRuntimeContextService:
    """Runtime context helper for dynamic header overrides.

    This service centralizes the request/header helpers, Redis mapping storage,
    and runtime resolution used by both Web and Service API entry points.
    The internal `EndUser` chain remains unchanged; only `api_key` and
    `passthrough_user` affect existing user/provider behavior in this task.
    `env_overrides` is captured and propagated but not yet merged into runners.
    """

    @staticmethod
    def is_dynamic_runtime_context_header_enabled_for_request(
        *, path_whitelist: frozenset[str], method_whitelist: frozenset[str] | None = None
    ) -> bool:
        if not has_request_context():
            return False

        if not dify_config.ENABLE_DYNAMIC_API_KEY_HEADER:
            return False

        if request.path not in path_whitelist:
            return False

        allowed_methods = method_whitelist or frozenset({"POST"})
        if request.method.upper() not in allowed_methods:
            return False

        return bool(
            request.headers.get(DYNAMIC_API_KEY_HEADER)
            or request.headers.get(DYNAMIC_USER_HEADER)
            or request.headers.get(DYNAMIC_ENV_VARIABLES_HEADER)
        )

    @classmethod
    def is_dynamic_api_key_header_enabled_for_request(
        cls, *, path_whitelist: frozenset[str], method_whitelist: frozenset[str] | None = None
    ) -> bool:
        return cls.is_dynamic_runtime_context_header_enabled_for_request(
            path_whitelist=path_whitelist,
            method_whitelist=method_whitelist,
        )

    @staticmethod
    def get_dynamic_api_key_from_headers() -> str | None:
        if not has_request_context():
            return None
        return request.headers.get(DYNAMIC_API_KEY_HEADER)

    @staticmethod
    def get_passthrough_user_from_headers() -> str | None:
        if not has_request_context():
            return None
        return request.headers.get(DYNAMIC_USER_HEADER)

    @staticmethod
    def get_env_overrides_from_headers() -> dict[str, object] | None:
        if not has_request_context():
            return None

        encoded_value = request.headers.get(DYNAMIC_ENV_VARIABLES_HEADER)
        if not encoded_value:
            return None

        try:
            decoded_value = base64.b64decode(encoded_value, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            logger.warning(
                "Dynamic runtime env overrides ignored due to invalid base64: path=%s method=%s",
                request.path,
                request.method,
            )
            return None

        try:
            parsed_value = json.loads(decoded_value)
        except json.JSONDecodeError:
            logger.warning(
                "Dynamic runtime env overrides ignored due to invalid json: path=%s method=%s",
                request.path,
                request.method,
            )
            return None

        if not isinstance(parsed_value, dict):
            logger.warning(
                "Dynamic runtime env overrides ignored because payload is not an object: path=%s method=%s",
                request.path,
                request.method,
            )
            return None

        return {str(key): value for key, value in parsed_value.items()}

    @staticmethod
    def get_effective_user(body_user: str | None) -> str | None:
        """Compatibility shim for callers that still expect the internal user value.

        The repaired design keeps `EndUser` on the original Dify path, so the
        internal user always falls back to the body/query/form value instead of
        being overridden by `Upstream-Passthrough-User`.
        """

        return body_user

    @staticmethod
    def set_request_dynamic_api_key(api_key: str) -> None:
        if has_request_context():
            g.dynamic_api_key = api_key
            logger.debug(
                "Dynamic api key captured from request: path=%s method=%s has_dynamic_api_key=%s",
                request.path,
                request.method,
                True,
            )

    @staticmethod
    def get_request_dynamic_api_key() -> str | None:
        if not has_request_context():
            return None
        return getattr(g, REQUEST_DYNAMIC_API_KEY_ATTR, None)

    @staticmethod
    def set_request_passthrough_user(user: str | None) -> None:
        if has_request_context():
            setattr(g, REQUEST_PASSTHROUGH_USER_ATTR, user)
            logger.debug(
                "Dynamic passthrough user captured from request: path=%s method=%s passthrough_user_present=%s",
                request.path,
                request.method,
                bool(user),
            )

    @staticmethod
    def get_request_passthrough_user() -> str | None:
        if not has_request_context():
            return None
        return getattr(g, REQUEST_PASSTHROUGH_USER_ATTR, None)

    @staticmethod
    def set_request_env_overrides(env_overrides: dict[str, object] | None) -> None:
        if has_request_context():
            setattr(g, REQUEST_ENV_OVERRIDES_ATTR, env_overrides)
            logger.debug(
                "Dynamic runtime env overrides captured from request: path=%s method=%s env_override_count=%s",
                request.path,
                request.method,
                len(env_overrides) if env_overrides else 0,
            )

    @staticmethod
    def get_request_env_overrides() -> dict[str, object] | None:
        if not has_request_context():
            return None
        env_overrides = getattr(g, REQUEST_ENV_OVERRIDES_ATTR, None)
        if isinstance(env_overrides, dict) and env_overrides:
            return env_overrides
        return None

    @classmethod
    def set_request_effective_user(cls, user: str | None) -> None:
        cls.set_request_passthrough_user(user)

    @classmethod
    def get_request_effective_user(cls) -> str | None:
        return cls.get_request_passthrough_user()

    @classmethod
    def get_request_runtime_context(cls) -> DynamicRuntimeContext | None:
        api_key = cls.get_request_dynamic_api_key()
        passthrough_user = cls.get_request_passthrough_user()
        env_overrides = cls.get_request_env_overrides()
        if not any([api_key, passthrough_user, env_overrides]):
            return None

        return cls.build_runtime_context(
            api_key=api_key,
            passthrough_user=passthrough_user,
            env_overrides=env_overrides,
        )

    @staticmethod
    def set_request_binding_id(binding_id: str) -> None:
        if has_request_context():
            g.dynamic_binding_id = binding_id

    @staticmethod
    def get_request_binding_id() -> str | None:
        if not has_request_context():
            return None
        return getattr(g, REQUEST_DYNAMIC_BINDING_ID_ATTR, None)

    @classmethod
    def ensure_request_binding_id(cls) -> str | None:
        if not has_request_context():
            return None

        binding_id = cls.get_request_binding_id()
        if binding_id:
            logger.debug("Dynamic runtime context request binding reused: binding_id=%s", binding_id)
            return binding_id

        binding_id = str(uuid.uuid4())
        cls.set_request_binding_id(binding_id)
        logger.debug("Dynamic runtime context request binding created: binding_id=%s", binding_id)
        return binding_id

    @classmethod
    def set_current_execution_context(
        cls,
        *,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> None:
        _current_binding_id.set(binding_id)
        _current_task_id.set(task_id)
        _current_conversation_id.set(conversation_id)
        logger.debug(
            "Dynamic runtime context activated: binding_id=%s task_id=%s conversation_id=%s active=%s",
            binding_id,
            task_id,
            conversation_id,
            any([binding_id, task_id, conversation_id]),
        )

    @classmethod
    def clear_current_execution_context(cls) -> None:
        binding_id, task_id, conversation_id = cls.get_current_execution_context()
        logger.debug(
            "Dynamic runtime context cleared: binding_id=%s task_id=%s conversation_id=%s",
            binding_id,
            task_id,
            conversation_id,
        )
        _current_binding_id.set(None)
        _current_task_id.set(None)
        _current_conversation_id.set(None)

    @classmethod
    def get_current_execution_context(cls) -> tuple[str | None, str | None, str | None]:
        return _current_binding_id.get(), _current_task_id.get(), _current_conversation_id.get()

    @staticmethod
    def build_binding_mapping_key(binding_id: str) -> str:
        return f"dynamic_api_key:binding:{binding_id}"

    @staticmethod
    def build_task_mapping_key(task_id: str) -> str:
        return f"dynamic_api_key:task:{task_id}"

    @staticmethod
    def build_conversation_mapping_key(conversation_id: str) -> str:
        return f"dynamic_api_key:conversation:{conversation_id}"

    @staticmethod
    def build_runtime_context(
        api_key: str | None = None,
        passthrough_user: str | None = None,
        env_overrides: dict[str, object] | None = None,
    ) -> DynamicRuntimeContext:
        runtime_context: DynamicRuntimeContext = {"version": DYNAMIC_RUNTIME_CONTEXT_VERSION}
        if api_key:
            runtime_context["api_key"] = api_key
        if passthrough_user:
            runtime_context["passthrough_user"] = passthrough_user
        if env_overrides:
            runtime_context["env_overrides"] = env_overrides
        return runtime_context

    @classmethod
    def capture_request_runtime_context_from_headers(cls) -> str | None:
        dynamic_api_key = cls.get_dynamic_api_key_from_headers()
        passthrough_user = cls.get_passthrough_user_from_headers()
        env_overrides = cls.get_env_overrides_from_headers()
        if not any([dynamic_api_key, passthrough_user, env_overrides]):
            return None

        if dynamic_api_key:
            cls.set_request_dynamic_api_key(dynamic_api_key)
        cls.set_request_passthrough_user(passthrough_user)
        cls.set_request_env_overrides(env_overrides)

        binding_id = cls.ensure_request_binding_id()
        if binding_id:
            cls.set_binding_runtime_context_mapping(
                binding_id,
                api_key=dynamic_api_key,
                passthrough_user=passthrough_user,
                env_overrides=env_overrides,
            )

        logger.debug(
            "Dynamic runtime context captured from headers: path=%s method=%s binding_id=%s "
            "passthrough_user_present=%s env_overrides_present=%s",
            request.path if has_request_context() else None,
            request.method if has_request_context() else None,
            binding_id,
            bool(passthrough_user),
            bool(env_overrides),
        )
        return binding_id

    @classmethod
    def set_binding_runtime_context_mapping(
        cls,
        binding_id: str,
        *,
        api_key: str | None = None,
        passthrough_user: str | None = None,
        env_overrides: dict[str, object] | None = None,
    ) -> None:
        cls._set_runtime_context_mapping(
            cls.build_binding_mapping_key(binding_id),
            api_key=api_key,
            passthrough_user=passthrough_user,
            env_overrides=env_overrides,
        )
        logger.debug(
            "Dynamic runtime context binding mapping stored: binding_id=%s ttl=%s has_dynamic_api_key=%s "
            "passthrough_user_present=%s env_overrides_present=%s",
            binding_id,
            DYNAMIC_API_KEY_TTL,
            bool(api_key),
            bool(passthrough_user),
            bool(env_overrides),
        )

    @classmethod
    def set_task_runtime_context_mapping(
        cls,
        task_id: str,
        *,
        api_key: str | None = None,
        passthrough_user: str | None = None,
        env_overrides: dict[str, object] | None = None,
    ) -> None:
        cls._set_runtime_context_mapping(
            cls.build_task_mapping_key(task_id),
            api_key=api_key,
            passthrough_user=passthrough_user,
            env_overrides=env_overrides,
        )
        logger.debug(
            "Dynamic runtime context task mapping stored: task_id=%s ttl=%s has_dynamic_api_key=%s "
            "passthrough_user_present=%s env_overrides_present=%s",
            task_id,
            DYNAMIC_API_KEY_TTL,
            bool(api_key),
            bool(passthrough_user),
            bool(env_overrides),
        )

    @classmethod
    def set_conversation_runtime_context_mapping(
        cls,
        conversation_id: str,
        *,
        api_key: str | None = None,
        passthrough_user: str | None = None,
        env_overrides: dict[str, object] | None = None,
    ) -> None:
        cls._set_runtime_context_mapping(
            cls.build_conversation_mapping_key(conversation_id),
            api_key=api_key,
            passthrough_user=passthrough_user,
            env_overrides=env_overrides,
        )
        logger.debug(
            "Dynamic runtime context conversation mapping stored: conversation_id=%s ttl=%s "
            "has_dynamic_api_key=%s passthrough_user_present=%s env_overrides_present=%s",
            conversation_id,
            DYNAMIC_API_KEY_TTL,
            bool(api_key),
            bool(passthrough_user),
            bool(env_overrides),
        )

    @classmethod
    def set_binding_dynamic_api_key_mapping(cls, binding_id: str, api_key: str) -> None:
        cls.set_binding_runtime_context_mapping(binding_id, api_key=api_key)

    @classmethod
    def set_task_dynamic_api_key_mapping(cls, task_id: str, api_key: str) -> None:
        cls.set_task_runtime_context_mapping(task_id, api_key=api_key)

    @classmethod
    def set_conversation_dynamic_api_key_mapping(cls, conversation_id: str, api_key: str) -> None:
        cls.set_conversation_runtime_context_mapping(conversation_id, api_key=api_key)

    @classmethod
    def materialize_runtime_context_mappings(
        cls,
        *,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> DynamicRuntimeContext | None:
        runtime_context = None
        if binding_id:
            runtime_context = cls.resolve_runtime_context(binding_id=binding_id)
        elif conversation_id:
            runtime_context = cls.resolve_runtime_context(conversation_id=conversation_id)

        if not runtime_context:
            logger.debug(
                "Dynamic runtime context materialization skipped: binding_id=%s task_id=%s "
                "conversation_id=%s resolved=%s",
                binding_id,
                task_id,
                conversation_id,
                False,
            )
            return None

        api_key = runtime_context.get("api_key")
        passthrough_user = runtime_context.get("passthrough_user")
        env_overrides = runtime_context.get("env_overrides")
        if task_id:
            cls.set_task_runtime_context_mapping(
                task_id,
                api_key=api_key,
                passthrough_user=passthrough_user,
                env_overrides=env_overrides if isinstance(env_overrides, dict) else None,
            )
        if conversation_id:
            cls.set_conversation_runtime_context_mapping(
                conversation_id,
                api_key=api_key,
                passthrough_user=passthrough_user,
                env_overrides=env_overrides if isinstance(env_overrides, dict) else None,
            )

        logger.debug(
            "Dynamic runtime context materialized: binding_id=%s task_id=%s conversation_id=%s "
            "passthrough_user_present=%s env_overrides_present=%s",
            binding_id,
            task_id,
            conversation_id,
            bool(passthrough_user),
            bool(env_overrides),
        )

        return runtime_context

    @classmethod
    def materialize_dynamic_api_key_mappings(
        cls,
        *,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> str | None:
        runtime_context = cls.materialize_runtime_context_mappings(
            binding_id=binding_id,
            task_id=task_id,
            conversation_id=conversation_id,
        )
        if not runtime_context:
            return None
        return runtime_context.get("api_key")

    @classmethod
    def resolve_runtime_context(
        cls,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> DynamicRuntimeContext | None:
        current_binding_id, current_task_id, current_conversation_id = cls.get_current_execution_context()
        resolved_binding_id = binding_id or current_binding_id or cls.get_request_binding_id()
        resolved_conversation_id = conversation_id or current_conversation_id
        resolved_task_id = task_id or current_task_id
        resolved_runtime_context = None
        resolved_source = "none"

        if resolved_conversation_id:
            resolved_runtime_context = cls._decode_runtime_context(
                redis_client.get(cls.build_conversation_mapping_key(resolved_conversation_id))
            )
            if resolved_runtime_context:
                resolved_source = "conversation"

        if resolved_runtime_context is None and resolved_task_id:
            resolved_runtime_context = cls._decode_runtime_context(
                redis_client.get(cls.build_task_mapping_key(resolved_task_id))
            )
            if resolved_runtime_context:
                resolved_source = "task"

        if resolved_runtime_context is None and resolved_binding_id:
            resolved_runtime_context = cls._decode_runtime_context(
                redis_client.get(cls.build_binding_mapping_key(resolved_binding_id))
            )
            if resolved_runtime_context:
                resolved_source = "binding"

        if resolved_runtime_context is None:
            request_runtime_context = cls.get_request_runtime_context()
            if request_runtime_context:
                resolved_runtime_context = request_runtime_context
                resolved_source = "request"

        logger.debug(
            "Dynamic runtime context resolved: source=%s binding_id=%s task_id=%s conversation_id=%s resolved=%s "
            "passthrough_user_present=%s",
            resolved_source,
            resolved_binding_id,
            resolved_task_id,
            resolved_conversation_id,
            bool(resolved_runtime_context),
            bool(resolved_runtime_context and resolved_runtime_context.get("passthrough_user")),
        )

        return resolved_runtime_context

    @classmethod
    def resolve_dynamic_api_key(
        cls,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> str | None:
        runtime_context = cls.resolve_runtime_context(
            binding_id=binding_id,
            task_id=task_id,
            conversation_id=conversation_id,
        )
        if not runtime_context:
            return None
        return runtime_context.get("api_key")

    @classmethod
    def resolve_passthrough_user(
        cls,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> str | None:
        runtime_context = cls.resolve_runtime_context(
            binding_id=binding_id,
            task_id=task_id,
            conversation_id=conversation_id,
        )
        if not runtime_context:
            return None
        passthrough_user = runtime_context.get("passthrough_user")
        if isinstance(passthrough_user, str) and passthrough_user:
            return passthrough_user
        return None

    @classmethod
    def resolve_env_overrides(
        cls,
        binding_id: str | None = None,
        task_id: str | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, object] | None:
        request_env_overrides = cls.get_request_env_overrides()
        if request_env_overrides:
            return request_env_overrides

        current_binding_id, current_task_id, current_conversation_id = cls.get_current_execution_context()
        resolved_binding_id = binding_id or current_binding_id or cls.get_request_binding_id()
        resolved_task_id = task_id or current_task_id
        resolved_conversation_id = conversation_id or current_conversation_id

        for runtime_context in (
            cls._decode_runtime_context(
                redis_client.get(cls.build_binding_mapping_key(resolved_binding_id)) if resolved_binding_id else None
            ),
            cls._decode_runtime_context(
                redis_client.get(cls.build_task_mapping_key(resolved_task_id)) if resolved_task_id else None
            ),
            cls._decode_runtime_context(
                redis_client.get(cls.build_conversation_mapping_key(resolved_conversation_id))
                if resolved_conversation_id
                else None
            ),
        ):
            if not runtime_context:
                continue
            env_overrides = runtime_context.get("env_overrides")
            if isinstance(env_overrides, dict) and env_overrides:
                return env_overrides

        runtime_context = cls.resolve_runtime_context(
            binding_id=binding_id,
            task_id=task_id,
            conversation_id=conversation_id,
        )
        if not runtime_context:
            return None
        env_overrides = runtime_context.get("env_overrides")
        if isinstance(env_overrides, dict) and env_overrides:
            return env_overrides
        return None

    @classmethod
    def _set_runtime_context_mapping(
        cls,
        mapping_key: str,
        *,
        api_key: str | None = None,
        passthrough_user: str | None = None,
        env_overrides: dict[str, object] | None = None,
    ) -> None:
        runtime_context = cls.build_runtime_context(
            api_key=api_key,
            passthrough_user=passthrough_user,
            env_overrides=env_overrides,
        )
        redis_client.set(mapping_key, cls._encode_runtime_context(runtime_context), ex=DYNAMIC_API_KEY_TTL)

    @staticmethod
    def _encode_runtime_context(runtime_context: DynamicRuntimeContext) -> str:
        return json.dumps(runtime_context, sort_keys=True)

    @staticmethod
    def _decode_runtime_context(value: bytes | str | None) -> DynamicRuntimeContext | None:
        if value is None:
            return None

        if isinstance(value, bytes):
            raw_value = value.decode("utf-8")
        else:
            raw_value = value

        raw_value = raw_value.strip()
        if not raw_value:
            return None

        if not raw_value.startswith("{"):
            return DynamicRuntimeContextService.build_runtime_context(api_key=raw_value)

        try:
            parsed_value = json.loads(raw_value)
        except json.JSONDecodeError:
            logger.warning("Dynamic runtime context ignored because stored value is invalid JSON")
            return None

        if not isinstance(parsed_value, dict):
            return None

        api_key = parsed_value.get("api_key")
        passthrough_user = parsed_value.get("passthrough_user")
        env_overrides = parsed_value.get("env_overrides")

        normalized_api_key = api_key if isinstance(api_key, str) and api_key else None
        normalized_passthrough_user = passthrough_user if isinstance(passthrough_user, str) and passthrough_user else None
        normalized_env_overrides = env_overrides if isinstance(env_overrides, dict) and env_overrides else None

        if not any([normalized_api_key, normalized_passthrough_user, normalized_env_overrides]):
            return None

        runtime_context = DynamicRuntimeContextService.build_runtime_context(
            api_key=normalized_api_key,
            passthrough_user=normalized_passthrough_user,
            env_overrides=normalized_env_overrides,
        )

        return runtime_context
