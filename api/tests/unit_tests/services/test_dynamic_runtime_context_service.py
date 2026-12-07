import base64
import json
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from services.dynamic_runtime_context_service import DynamicRuntimeContextService


class TestDynamicRuntimeContextService:
    @pytest.fixture
    def app(self) -> Flask:
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    def test_get_dynamic_api_key_from_headers(self, app: Flask) -> None:
        with app.test_request_context(headers={"Upstream-Api-Key": "sk-test"}):
            assert DynamicRuntimeContextService.get_dynamic_api_key_from_headers() == "sk-test"

    def test_get_dynamic_api_key_from_headers_without_request_context(self) -> None:
        assert DynamicRuntimeContextService.get_dynamic_api_key_from_headers() is None

    def test_get_passthrough_user_from_headers(self, app: Flask) -> None:
        with app.test_request_context(headers={"Upstream-Passthrough-User": "header-user"}):
            assert DynamicRuntimeContextService.get_passthrough_user_from_headers() == "header-user"

    def test_get_passthrough_user_from_headers_without_request_context(self) -> None:
        assert DynamicRuntimeContextService.get_passthrough_user_from_headers() is None

    def test_get_env_overrides_from_headers(self, app: Flask) -> None:
        encoded_overrides = base64.b64encode(
            json.dumps({"third_user": "alice", "template_id": 1}).encode("utf-8")
        ).decode("utf-8")

        with app.test_request_context(headers={"Upstream-Env-Variables": encoded_overrides}):
            assert DynamicRuntimeContextService.get_env_overrides_from_headers() == {
                "third_user": "alice",
                "template_id": 1,
            }

    def test_get_env_overrides_from_headers_returns_none_for_invalid_base64(self, app: Flask) -> None:
        with app.test_request_context(headers={"Upstream-Env-Variables": "%%not-base64%%"}):
            assert DynamicRuntimeContextService.get_env_overrides_from_headers() is None

    def test_get_env_overrides_from_headers_returns_none_for_invalid_json(self, app: Flask) -> None:
        encoded_overrides = base64.b64encode(b"{invalid json").decode("utf-8")

        with app.test_request_context(headers={"Upstream-Env-Variables": encoded_overrides}):
            assert DynamicRuntimeContextService.get_env_overrides_from_headers() is None

    def test_get_env_overrides_from_headers_returns_none_for_non_object_json(self, app: Flask) -> None:
        encoded_overrides = base64.b64encode(json.dumps(["third_user"]).encode("utf-8")).decode("utf-8")

        with app.test_request_context(headers={"Upstream-Env-Variables": encoded_overrides}):
            assert DynamicRuntimeContextService.get_env_overrides_from_headers() is None

    def test_set_and_get_request_dynamic_api_key(self, app: Flask) -> None:
        with app.test_request_context():
            DynamicRuntimeContextService.set_request_dynamic_api_key("sk-request")

            assert DynamicRuntimeContextService.get_request_dynamic_api_key() == "sk-request"

    def test_get_request_dynamic_api_key_without_request_context(self) -> None:
        assert DynamicRuntimeContextService.get_request_dynamic_api_key() is None

    def test_set_and_get_request_passthrough_user(self, app: Flask) -> None:
        with app.test_request_context():
            DynamicRuntimeContextService.set_request_passthrough_user("request-user")

            assert DynamicRuntimeContextService.get_request_passthrough_user() == "request-user"

    def test_get_request_passthrough_user_without_request_context(self) -> None:
        assert DynamicRuntimeContextService.get_request_passthrough_user() is None

    def test_build_runtime_context(self) -> None:
        runtime_context = DynamicRuntimeContextService.build_runtime_context(
            api_key="sk-test",
            passthrough_user="header-user",
            env_overrides={"third_user": "alice"},
        )

        assert runtime_context == {
            "api_key": "sk-test",
            "env_overrides": {"third_user": "alice"},
            "passthrough_user": "header-user",
            "version": 2,
        }

    def test_get_request_runtime_context(self, app: Flask) -> None:
        with app.test_request_context():
            DynamicRuntimeContextService.set_request_dynamic_api_key("sk-request")
            DynamicRuntimeContextService.set_request_passthrough_user("header-user")
            DynamicRuntimeContextService.set_request_env_overrides({"third_user": "alice"})

            assert DynamicRuntimeContextService.get_request_runtime_context() == {
                "api_key": "sk-request",
                "env_overrides": {"third_user": "alice"},
                "passthrough_user": "header-user",
                "version": 2,
            }

    def test_get_request_runtime_context_with_env_overrides_only(self, app: Flask) -> None:
        with app.test_request_context():
            DynamicRuntimeContextService.set_request_env_overrides({"third_user": "alice"})

            assert DynamicRuntimeContextService.get_request_runtime_context() == {
                "env_overrides": {"third_user": "alice"},
                "version": 2,
            }

    def test_set_and_get_request_binding_id(self, app: Flask) -> None:
        with app.test_request_context():
            DynamicRuntimeContextService.set_request_binding_id("binding-123")

            assert DynamicRuntimeContextService.get_request_binding_id() == "binding-123"

    def test_ensure_request_binding_id(self, app: Flask) -> None:
        with app.test_request_context():
            binding_id = DynamicRuntimeContextService.ensure_request_binding_id()

            assert binding_id is not None
            assert DynamicRuntimeContextService.get_request_binding_id() == binding_id

    def test_build_binding_mapping_key(self) -> None:
        assert DynamicRuntimeContextService.build_binding_mapping_key("binding-123") == "dynamic_api_key:binding:binding-123"

    def test_build_task_mapping_key(self) -> None:
        assert DynamicRuntimeContextService.build_task_mapping_key("task-123") == "dynamic_api_key:task:task-123"

    def test_build_conversation_mapping_key(self) -> None:
        assert (
            DynamicRuntimeContextService.build_conversation_mapping_key("conv-123")
            == "dynamic_api_key:conversation:conv-123"
        )

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_set_binding_runtime_context_mapping(self, mock_redis: MagicMock) -> None:
        DynamicRuntimeContextService.set_binding_runtime_context_mapping(
            "binding-123",
            api_key="sk-binding",
            passthrough_user="header-user",
        )

        mock_redis.set.assert_called_once()
        redis_key, redis_value = mock_redis.set.call_args.args[:2]
        assert redis_key == "dynamic_api_key:binding:binding-123"
        assert '"api_key": "sk-binding"' in redis_value
        assert '"env_overrides"' not in redis_value
        assert '"passthrough_user": "header-user"' in redis_value
        assert mock_redis.set.call_args.kwargs == {"ex": 86400}

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_runtime_context_prefers_conversation_mapping(self, mock_redis: MagicMock, app: Flask) -> None:
        mock_redis.get.side_effect = [
            '{"api_key": "sk-conv", "passthrough_user": "conv-user", "env_overrides": {"third_user": "alice"}, "version": 2}'
        ]

        with app.test_request_context():
            assert DynamicRuntimeContextService.resolve_runtime_context(
                binding_id="binding-123",
                task_id="task-123",
                conversation_id="conv-123",
            ) == {
                "api_key": "sk-conv",
                "env_overrides": {"third_user": "alice"},
                "passthrough_user": "conv-user",
                "version": 2,
            }

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_env_overrides_prefers_request_value_over_cached_conversation_mapping(
        self, mock_redis: MagicMock, app: Flask
    ) -> None:
        encoded_overrides = base64.b64encode(json.dumps({"third_user": "runtime-user"}).encode("utf-8")).decode(
            "utf-8"
        )
        mock_redis.get.side_effect = [
            '{"env_overrides": {"third_user": "cached-user"}, "version": 2}',
            None,
            None,
        ]

        with app.test_request_context(headers={"Upstream-Env-Variables": encoded_overrides}):
            DynamicRuntimeContextService.capture_request_runtime_context_from_headers()

            assert DynamicRuntimeContextService.resolve_env_overrides(
                binding_id="binding-123",
                task_id="task-123",
                conversation_id="conv-123",
            ) == {"third_user": "runtime-user"}

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_runtime_context_compat_reads_legacy_string_value(
        self, mock_redis: MagicMock, app: Flask
    ) -> None:
        mock_redis.get.side_effect = [None, None, b"sk-binding"]

        with app.test_request_context():
            assert DynamicRuntimeContextService.resolve_runtime_context(
                binding_id="binding-123",
                task_id="task-123",
                conversation_id="conv-123",
            ) == {
                "api_key": "sk-binding",
                "version": 2,
            }

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_runtime_context_returns_none_for_brace_prefixed_invalid_json(
        self, mock_redis: MagicMock, app: Flask
    ) -> None:
        mock_redis.get.side_effect = [None, None, b"{invalid json"]

        with app.test_request_context():
            assert (
                DynamicRuntimeContextService.resolve_runtime_context(
                    binding_id="binding-123",
                    task_id="task-123",
                    conversation_id="conv-123",
                )
                is None
            )

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_runtime_context_compat_reads_legacy_object_without_env_overrides(
        self, mock_redis: MagicMock, app: Flask
    ) -> None:
        mock_redis.get.side_effect = [None, None, b'{"api_key": "sk-binding", "passthrough_user": "legacy-user"}']

        with app.test_request_context():
            assert DynamicRuntimeContextService.resolve_runtime_context(
                binding_id="binding-123",
                task_id="task-123",
                conversation_id="conv-123",
            ) == {
                "api_key": "sk-binding",
                "passthrough_user": "legacy-user",
                "version": 2,
            }

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_dynamic_api_key_falls_back_to_request_runtime_context(
        self, mock_redis: MagicMock, app: Flask
    ) -> None:
        mock_redis.get.return_value = None

        with app.test_request_context():
            DynamicRuntimeContextService.set_request_dynamic_api_key("sk-request")
            DynamicRuntimeContextService.set_request_passthrough_user("header-user")
            DynamicRuntimeContextService.set_request_binding_id("binding-request")

            assert (
                DynamicRuntimeContextService.resolve_dynamic_api_key(
                    binding_id="binding-123", task_id="task-123", conversation_id="conv-123"
                )
                == "sk-request"
            )
            assert (
                DynamicRuntimeContextService.resolve_passthrough_user(
                    binding_id="binding-123", task_id="task-123", conversation_id="conv-123"
                )
                == "header-user"
            )

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_runtime_context_uses_execution_context(self, mock_redis: MagicMock) -> None:
        mock_redis.get.return_value = (
            '{"api_key": "sk-binding", "passthrough_user": "ctx-user", '
            '"env_overrides": {"third_user": "alice"}, "version": 2}'
        )

        DynamicRuntimeContextService.set_current_execution_context(
            binding_id="binding-ctx",
            task_id="task-ctx",
            conversation_id="conv-ctx",
        )
        try:
            assert DynamicRuntimeContextService.resolve_dynamic_api_key() == "sk-binding"
            assert DynamicRuntimeContextService.resolve_passthrough_user() == "ctx-user"
            assert DynamicRuntimeContextService.resolve_env_overrides() == {"third_user": "alice"}
        finally:
            DynamicRuntimeContextService.clear_current_execution_context()

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_materialize_runtime_context_mappings(self, mock_redis: MagicMock) -> None:
        mock_redis.get.return_value = (
            '{"api_key": "sk-binding", "passthrough_user": "header-user", '
            '"env_overrides": {"third_user": "alice"}, "version": 2}'
        )

        runtime_context = DynamicRuntimeContextService.materialize_runtime_context_mappings(
            binding_id="binding-123",
            task_id="task-123",
            conversation_id="conv-123",
        )

        assert runtime_context == {
            "api_key": "sk-binding",
            "env_overrides": {"third_user": "alice"},
            "passthrough_user": "header-user",
            "version": 2,
        }
        assert mock_redis.set.call_count == 2

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_capture_request_runtime_context_from_headers_with_env_overrides_only(
        self, mock_redis: MagicMock, app: Flask
    ) -> None:
        encoded_overrides = base64.b64encode(json.dumps({"third_user": "alice"}).encode("utf-8")).decode("utf-8")

        with app.test_request_context(headers={"Upstream-Env-Variables": encoded_overrides}):
            binding_id = DynamicRuntimeContextService.capture_request_runtime_context_from_headers()

            assert binding_id is not None
            assert DynamicRuntimeContextService.get_request_runtime_context() == {
                "env_overrides": {"third_user": "alice"},
                "version": 2,
            }
            mock_redis.set.assert_called_once()

    @patch("services.dynamic_runtime_context_service.redis_client")
    def test_resolve_runtime_context_returns_none_when_missing(self, mock_redis: MagicMock, app: Flask) -> None:
        mock_redis.get.side_effect = [None, None, None]

        with app.test_request_context():
            assert DynamicRuntimeContextService.resolve_runtime_context(
                binding_id="binding-123",
                task_id="task-123",
                conversation_id="conv-123",
            ) is None

    def test_dynamic_api_key_header_gate_matches_whitelist(self, app: Flask) -> None:
        with patch("services.dynamic_runtime_context_service.dify_config") as mock_config:
            mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True
            with app.test_request_context(
                "/api/chat-messages",
                method="POST",
                headers={"Upstream-Api-Key": "sk-test"},
            ):
                assert DynamicRuntimeContextService.is_dynamic_api_key_header_enabled_for_request(
                    path_whitelist=frozenset({"/api/chat-messages"})
                ) is True

    def test_dynamic_api_key_header_gate_bypasses_non_whitelist_path(self, app: Flask) -> None:
        with patch("services.dynamic_runtime_context_service.dify_config") as mock_config:
            mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True
            with app.test_request_context(
                "/api/messages",
                method="POST",
                headers={"Upstream-Api-Key": "sk-test"},
            ):
                assert DynamicRuntimeContextService.is_dynamic_api_key_header_enabled_for_request(
                    path_whitelist=frozenset({"/api/chat-messages"})
                ) is False
