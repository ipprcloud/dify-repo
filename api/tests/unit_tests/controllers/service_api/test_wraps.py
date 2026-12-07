"""
Unit tests for Service API wraps (authentication decorators)
"""

import base64
import json
import uuid
from unittest.mock import Mock, patch

import pytest
from flask import Flask
from werkzeug.exceptions import Forbidden, NotFound, Unauthorized

from controllers.service_api.wraps import (
    DatasetApiResource,
    FetchUserArg,
    WhereisUserArg,
    cloud_edition_billing_knowledge_limit_check,
    cloud_edition_billing_rate_limit_check,
    cloud_edition_billing_resource_check,
    is_dynamic_api_key_header_enabled_for_request,
    validate_and_get_api_token,
    validate_app_token,
    validate_dataset_token,
)
from enums.cloud_plan import CloudPlan
from models.account import TenantStatus
from models.model import ApiToken
from tests.unit_tests.conftest import (
    setup_mock_dataset_tenant_query,
    setup_mock_tenant_account_query,
)


class TestValidateAndGetApiToken:
    """Test suite for validate_and_get_api_token function"""

    @pytest.fixture
    def app(self):
        """Create Flask test application."""
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    def test_missing_authorization_header(self, app):
        """Test that Unauthorized is raised when Authorization header is missing."""
        # Arrange
        with app.test_request_context("/", method="GET"):
            # No Authorization header

            # Act & Assert
            with pytest.raises(Unauthorized) as exc_info:
                validate_and_get_api_token("app")
            assert "Authorization header must be provided" in str(exc_info.value)

    def test_invalid_auth_scheme(self, app):
        """Test that Unauthorized is raised when auth scheme is not Bearer."""
        # Arrange
        with app.test_request_context("/", method="GET", headers={"Authorization": "Basic token123"}):
            # Act & Assert
            with pytest.raises(Unauthorized) as exc_info:
                validate_and_get_api_token("app")
            assert "Authorization scheme must be 'Bearer'" in str(exc_info.value)

    @patch("controllers.service_api.wraps.record_token_usage")
    @patch("controllers.service_api.wraps.ApiTokenCache")
    @patch("controllers.service_api.wraps.fetch_token_with_single_flight")
    def test_valid_token_returns_api_token(self, mock_fetch_token, mock_cache_cls, mock_record_usage, app):
        """Test that valid token returns the ApiToken object."""
        # Arrange
        mock_api_token = Mock(spec=ApiToken)
        mock_api_token.token = "valid_token_123"
        mock_api_token.type = "app"

        mock_cache_instance = Mock()
        mock_cache_instance.get.return_value = None  # Cache miss
        mock_cache_cls.get = mock_cache_instance.get
        mock_fetch_token.return_value = mock_api_token

        # Act
        with app.test_request_context("/", method="GET", headers={"Authorization": "Bearer valid_token_123"}):
            result = validate_and_get_api_token("app")

        # Assert
        assert result == mock_api_token

    @patch("controllers.service_api.wraps.record_token_usage")
    @patch("controllers.service_api.wraps.ApiTokenCache")
    @patch("controllers.service_api.wraps.fetch_token_with_single_flight")
    def test_invalid_token_raises_unauthorized(self, mock_fetch_token, mock_cache_cls, mock_record_usage, app):
        """Test that invalid token raises Unauthorized."""
        # Arrange
        from werkzeug.exceptions import Unauthorized

        mock_cache_instance = Mock()
        mock_cache_instance.get.return_value = None  # Cache miss
        mock_cache_cls.get = mock_cache_instance.get
        mock_fetch_token.side_effect = Unauthorized("Access token is invalid")

        # Act & Assert
        with app.test_request_context("/", method="GET", headers={"Authorization": "Bearer invalid_token"}):
            with pytest.raises(Unauthorized) as exc_info:
                validate_and_get_api_token("app")
            assert "Access token is invalid" in str(exc_info.value)


class TestValidateAppToken:
    """Test suite for validate_app_token decorator"""

    @pytest.fixture
    def app(self):
        """Create Flask test application."""
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    @patch("controllers.service_api.wraps.user_logged_in")
    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.current_app")
    def test_valid_app_token_allows_access(
        self, mock_current_app, mock_validate_token, mock_db, mock_user_logged_in, app
    ):
        """Test that valid app token allows access to decorated view."""
        # Arrange
        # Use standard Mock for login_manager to avoid AsyncMockMixin warnings
        mock_current_app.login_manager = Mock()

        mock_api_token = Mock()
        mock_api_token.app_id = str(uuid.uuid4())
        mock_api_token.tenant_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_app = Mock()
        mock_app.id = mock_api_token.app_id
        mock_app.status = "normal"
        mock_app.enable_api = True
        mock_app.tenant_id = mock_api_token.tenant_id

        mock_tenant = Mock()
        mock_tenant.status = TenantStatus.NORMAL
        mock_tenant.id = mock_api_token.tenant_id

        mock_account = Mock()
        mock_account.id = str(uuid.uuid4())

        mock_ta = Mock()
        mock_ta.account_id = mock_account.id

        # Use side_effect to return app first, then tenant
        mock_db.session.query.return_value.where.return_value.first.side_effect = [
            mock_app,
            mock_tenant,
            mock_account,
        ]

        # Mock the tenant owner query
        setup_mock_tenant_account_query(mock_db, mock_tenant, mock_ta)

        @validate_app_token
        def protected_view(app_model):
            return {"success": True, "app_id": app_model.id}

        # Act
        with app.test_request_context("/", method="GET", headers={"Authorization": "Bearer test_token"}):
            result = protected_view()

        # Assert
        assert result["success"] is True
        assert result["app_id"] == mock_app.id

    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    def test_app_not_found_raises_forbidden(self, mock_validate_token, mock_db, app):
        """Test that Forbidden is raised when app no longer exists."""
        # Arrange
        mock_api_token = Mock()
        mock_api_token.app_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_db.session.query.return_value.where.return_value.first.return_value = None

        @validate_app_token
        def protected_view(**kwargs):
            return {"success": True}

        # Act & Assert
        with app.test_request_context("/", method="GET"):
            with pytest.raises(Forbidden) as exc_info:
                protected_view()
            assert "no longer exists" in str(exc_info.value)

    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    def test_app_status_abnormal_raises_forbidden(self, mock_validate_token, mock_db, app):
        """Test that Forbidden is raised when app status is abnormal."""
        # Arrange
        mock_api_token = Mock()
        mock_api_token.app_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_app = Mock()
        mock_app.status = "abnormal"
        mock_db.session.query.return_value.where.return_value.first.return_value = mock_app

        @validate_app_token
        def protected_view(**kwargs):
            return {"success": True}

        # Act & Assert
        with app.test_request_context("/", method="GET"):
            with pytest.raises(Forbidden) as exc_info:
                protected_view()
            assert "status is abnormal" in str(exc_info.value)

    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    def test_app_api_disabled_raises_forbidden(self, mock_validate_token, mock_db, app):
        """Test that Forbidden is raised when app API is disabled."""
        # Arrange
        mock_api_token = Mock()
        mock_api_token.app_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_app = Mock()
        mock_app.status = "normal"
        mock_app.enable_api = False
        mock_db.session.query.return_value.where.return_value.first.return_value = mock_app

        @validate_app_token
        def protected_view(**kwargs):
            return {"success": True}

        # Act & Assert
        with app.test_request_context("/", method="GET"):
            with pytest.raises(Forbidden) as exc_info:
                protected_view()
            assert "API service has been disabled" in str(exc_info.value)

    @patch("controllers.service_api.wraps.user_logged_in")
    @patch("controllers.service_api.wraps.EndUserService")
    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.current_app")
    @patch("controllers.service_api.wraps.DynamicRuntimeContextService")
    @patch("controllers.service_api.wraps.is_dynamic_api_key_header_enabled_for_request", return_value=True)
    def test_fetch_user_arg_prefers_header_user_when_dynamic_header_enabled(
        self,
        mock_dynamic_gate,
        mock_dynamic_service,
        mock_current_app,
        mock_validate_token,
        mock_db,
        mock_end_user_service,
        mock_user_logged_in,
        app,
    ):
        mock_current_app.login_manager = Mock()
        mock_api_token = Mock()
        mock_api_token.app_id = str(uuid.uuid4())
        mock_api_token.tenant_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_app = Mock()
        mock_app.id = mock_api_token.app_id
        mock_app.status = "normal"
        mock_app.enable_api = True
        mock_app.tenant_id = mock_api_token.tenant_id

        mock_tenant = Mock()
        mock_tenant.status = TenantStatus.NORMAL
        mock_tenant.id = mock_api_token.tenant_id

        mock_db.session.query.return_value.where.return_value.first.side_effect = [mock_app, mock_tenant]
        mock_dynamic_service.capture_request_runtime_context_from_headers.return_value = "binding-123"
        mock_end_user = Mock()
        mock_end_user_service.get_or_create_end_user.return_value = mock_end_user

        @validate_app_token(fetch_user_arg=FetchUserArg(fetch_from=WhereisUserArg.JSON, required=True))
        def protected_view(app_model, end_user):
            return {"app_id": app_model.id, "end_user": end_user}

        with app.test_request_context(
            "/chat-messages",
            method="POST",
            headers={
                "Authorization": "Bearer test_token",
                "Upstream-Api-Key": "sk-test",
                "Upstream-Passthrough-User": "header-user",
            },
            json={"user": "body-user"},
        ):
            result = protected_view()

        assert result["app_id"] == mock_app.id
        assert result["end_user"] == mock_end_user
        mock_dynamic_gate.assert_called_once_with()
        mock_dynamic_service.capture_request_runtime_context_from_headers.assert_called_once_with()
        mock_end_user_service.get_or_create_end_user.assert_called_once_with(mock_app, "body-user")

    @patch("controllers.service_api.wraps.user_logged_in")
    @patch("controllers.service_api.wraps.EndUserService")
    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.current_app")
    @patch("controllers.service_api.wraps.DynamicRuntimeContextService")
    @patch("controllers.service_api.wraps.is_dynamic_api_key_header_enabled_for_request", return_value=True)
    def test_fetch_user_arg_falls_back_to_body_user_when_header_missing(
        self,
        mock_dynamic_gate,
        mock_dynamic_service,
        mock_current_app,
        mock_validate_token,
        mock_db,
        mock_end_user_service,
        mock_user_logged_in,
        app,
    ):
        mock_current_app.login_manager = Mock()
        mock_api_token = Mock()
        mock_api_token.app_id = str(uuid.uuid4())
        mock_api_token.tenant_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_app = Mock()
        mock_app.id = mock_api_token.app_id
        mock_app.status = "normal"
        mock_app.enable_api = True
        mock_app.tenant_id = mock_api_token.tenant_id

        mock_tenant = Mock()
        mock_tenant.status = TenantStatus.NORMAL
        mock_tenant.id = mock_api_token.tenant_id

        mock_db.session.query.return_value.where.return_value.first.side_effect = [mock_app, mock_tenant]
        mock_dynamic_service.capture_request_runtime_context_from_headers.return_value = "binding-123"
        mock_end_user = Mock()
        mock_end_user_service.get_or_create_end_user.return_value = mock_end_user

        @validate_app_token(fetch_user_arg=FetchUserArg(fetch_from=WhereisUserArg.JSON, required=True))
        def protected_view(app_model, end_user):
            return {"app_id": app_model.id, "end_user": end_user}

        with app.test_request_context(
            "/chat-messages",
            method="POST",
            headers={"Authorization": "Bearer test_token", "Upstream-Api-Key": "sk-test"},
            json={"user": "body-user"},
        ):
            result = protected_view()

        assert result["app_id"] == mock_app.id
        assert result["end_user"] == mock_end_user
        mock_dynamic_gate.assert_called_once_with()
        mock_dynamic_service.capture_request_runtime_context_from_headers.assert_called_once_with()
        mock_end_user_service.get_or_create_end_user.assert_called_once_with(mock_app, "body-user")


class TestDynamicApiKeyRequestGating:
    """Test suite for dynamic api key request gating."""

    @pytest.fixture
    def app(self):
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_bypasses_when_feature_flag_disabled(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = False

        with app.test_request_context(
            "/chat-messages",
            method="POST",
            headers={"Upstream-Api-Key": "sk-test"},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is False

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_bypasses_when_path_not_in_whitelist(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True

        with app.test_request_context(
            "/chat-messages/task-1/stop",
            method="POST",
            headers={"Upstream-Api-Key": "sk-test"},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is False

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_bypasses_when_method_not_post(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True

        with app.test_request_context(
            "/chat-messages",
            method="GET",
            headers={"Upstream-Api-Key": "sk-test"},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is False

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_bypasses_when_header_missing(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True

        with app.test_request_context("/completion-messages", method="POST"):
            assert is_dynamic_api_key_header_enabled_for_request() is False

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_enables_when_all_conditions_match(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True

        with app.test_request_context(
            "/v1/completion-messages",
            method="POST",
            headers={"Upstream-Api-Key": "sk-test"},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is True

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_enables_for_workflow_run_when_all_conditions_match(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True

        with app.test_request_context(
            "/v1/workflows/run",
            method="POST",
            headers={"Upstream-Api-Key": "sk-test"},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is True

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_enables_when_only_env_variables_header_matches(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True
        encoded_overrides = base64.b64encode(json.dumps({"third_user": "alice"}).encode("utf-8")).decode("utf-8")

        with app.test_request_context(
            "/v1/completion-messages",
            method="POST",
            headers={"Upstream-Env-Variables": encoded_overrides},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is True

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_enables_for_dataset_pipeline_run_when_only_env_variables_header_matches(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True
        encoded_overrides = base64.b64encode(json.dumps({"third_user": "alice"}).encode("utf-8")).decode("utf-8")

        with app.test_request_context(
            "/v1/datasets/123e4567-e89b-12d3-a456-426614174000/pipeline/run",
            method="POST",
            headers={"Upstream-Env-Variables": encoded_overrides},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is True

    @patch("services.dynamic_runtime_context_service.dify_config")
    def test_enables_for_dataset_pipeline_datasource_run_when_only_env_variables_header_matches(self, mock_config, app):
        mock_config.ENABLE_DYNAMIC_API_KEY_HEADER = True
        encoded_overrides = base64.b64encode(json.dumps({"third_user": "alice"}).encode("utf-8")).decode("utf-8")

        with app.test_request_context(
            "/v1/datasets/123e4567-e89b-12d3-a456-426614174000/pipeline/datasource/nodes/node_abc/run",
            method="POST",
            headers={"Upstream-Env-Variables": encoded_overrides},
        ):
            assert is_dynamic_api_key_header_enabled_for_request() is True


class TestCloudEditionBillingResourceCheck:
    """Test suite for cloud_edition_billing_resource_check decorator"""

    @pytest.fixture
    def app(self):
        """Create Flask test application."""
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_features")
    def test_allows_when_under_limit(self, mock_get_features, mock_validate_token, app):
        """Test that request is allowed when under resource limit."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_features = Mock()
        mock_features.billing.enabled = True
        mock_features.members.limit = 10
        mock_features.members.size = 5
        mock_get_features.return_value = mock_features

        @cloud_edition_billing_resource_check("members", "app")
        def add_member():
            return "member_added"

        # Act
        with app.test_request_context("/", method="GET"):
            result = add_member()

        # Assert
        assert result == "member_added"

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_features")
    def test_rejects_when_at_limit(self, mock_get_features, mock_validate_token, app):
        """Test that Forbidden is raised when at resource limit."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_features = Mock()
        mock_features.billing.enabled = True
        mock_features.members.limit = 10
        mock_features.members.size = 10
        mock_get_features.return_value = mock_features

        @cloud_edition_billing_resource_check("members", "app")
        def add_member():
            return "member_added"

        # Act & Assert
        with app.test_request_context("/", method="GET"):
            with pytest.raises(Forbidden) as exc_info:
                add_member()
            assert "members has reached the limit" in str(exc_info.value)

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_features")
    def test_allows_when_billing_disabled(self, mock_get_features, mock_validate_token, app):
        """Test that request is allowed when billing is disabled."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_features = Mock()
        mock_features.billing.enabled = False
        mock_get_features.return_value = mock_features

        @cloud_edition_billing_resource_check("members", "app")
        def add_member():
            return "member_added"

        # Act
        with app.test_request_context("/", method="GET"):
            result = add_member()

        # Assert
        assert result == "member_added"


class TestCloudEditionBillingKnowledgeLimitCheck:
    """Test suite for cloud_edition_billing_knowledge_limit_check decorator"""

    @pytest.fixture
    def app(self):
        """Create Flask test application."""
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_features")
    def test_rejects_add_segment_in_sandbox(self, mock_get_features, mock_validate_token, app):
        """Test that add_segment is rejected in SANDBOX plan."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_features = Mock()
        mock_features.billing.enabled = True
        mock_features.billing.subscription.plan = CloudPlan.SANDBOX
        mock_get_features.return_value = mock_features

        @cloud_edition_billing_knowledge_limit_check("add_segment", "dataset")
        def add_segment():
            return "segment_added"

        # Act & Assert
        with app.test_request_context("/", method="GET"):
            with pytest.raises(Forbidden) as exc_info:
                add_segment()
            assert "upgrade to a paid plan" in str(exc_info.value)

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_features")
    def test_allows_other_operations_in_sandbox(self, mock_get_features, mock_validate_token, app):
        """Test that non-add_segment operations are allowed in SANDBOX."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_features = Mock()
        mock_features.billing.enabled = True
        mock_features.billing.subscription.plan = CloudPlan.SANDBOX
        mock_get_features.return_value = mock_features

        @cloud_edition_billing_knowledge_limit_check("search", "dataset")
        def search():
            return "search_results"

        # Act
        with app.test_request_context("/", method="GET"):
            result = search()

        # Assert
        assert result == "search_results"


class TestCloudEditionBillingRateLimitCheck:
    """Test suite for cloud_edition_billing_rate_limit_check decorator"""

    @pytest.fixture
    def app(self):
        """Create Flask test application."""
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_knowledge_rate_limit")
    def test_allows_within_rate_limit(self, mock_get_rate_limit, mock_validate_token, app):
        """Test that request is allowed when within rate limit."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_rate_limit = Mock()
        mock_rate_limit.enabled = True
        mock_rate_limit.limit = 100
        mock_get_rate_limit.return_value = mock_rate_limit

        # Mock redis operations
        with patch("controllers.service_api.wraps.redis_client") as mock_redis:
            mock_redis.zcard.return_value = 50  # Under limit

            @cloud_edition_billing_rate_limit_check("knowledge", "dataset")
            def knowledge_request():
                return "success"

            # Act
            with app.test_request_context("/", method="GET"):
                result = knowledge_request()

            # Assert
            assert result == "success"
            mock_redis.zadd.assert_called_once()
            mock_redis.zremrangebyscore.assert_called_once()

    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.FeatureService.get_knowledge_rate_limit")
    @patch("controllers.service_api.wraps.db")
    def test_rejects_over_rate_limit(self, mock_db, mock_get_rate_limit, mock_validate_token, app):
        """Test that Forbidden is raised when over rate limit."""
        # Arrange
        mock_validate_token.return_value = Mock(tenant_id="tenant123")

        mock_rate_limit = Mock()
        mock_rate_limit.enabled = True
        mock_rate_limit.limit = 10
        mock_rate_limit.subscription_plan = "pro"
        mock_get_rate_limit.return_value = mock_rate_limit

        with patch("controllers.service_api.wraps.redis_client") as mock_redis:
            mock_redis.zcard.return_value = 15  # Over limit

            @cloud_edition_billing_rate_limit_check("knowledge", "dataset")
            def knowledge_request():
                return "success"

            # Act & Assert
            with app.test_request_context("/", method="GET"):
                with pytest.raises(Forbidden) as exc_info:
                    knowledge_request()
                assert "rate limit" in str(exc_info.value)


class TestValidateDatasetToken:
    """Test suite for validate_dataset_token decorator"""

    @pytest.fixture
    def app(self):
        """Create Flask test application."""
        app = Flask(__name__)
        app.config["TESTING"] = True
        return app

    @patch("controllers.service_api.wraps.user_logged_in")
    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.current_app")
    def test_valid_dataset_token(self, mock_current_app, mock_validate_token, mock_db, mock_user_logged_in, app):
        """Test that valid dataset token allows access."""
        # Arrange
        # Use standard Mock for login_manager
        mock_current_app.login_manager = Mock()

        tenant_id = str(uuid.uuid4())
        mock_api_token = Mock()
        mock_api_token.tenant_id = tenant_id
        mock_validate_token.return_value = mock_api_token

        mock_tenant = Mock()
        mock_tenant.id = tenant_id
        mock_tenant.status = TenantStatus.NORMAL

        mock_ta = Mock()
        mock_ta.account_id = str(uuid.uuid4())

        mock_account = Mock()
        mock_account.id = mock_ta.account_id
        mock_account.current_tenant = mock_tenant

        # Mock the tenant account join query
        setup_mock_dataset_tenant_query(mock_db, mock_tenant, mock_ta)

        # Mock the account query
        mock_db.session.query.return_value.where.return_value.first.return_value = mock_account

        @validate_dataset_token
        def protected_view(tenant_id):
            return {"success": True, "tenant_id": tenant_id}

        # Act
        with app.test_request_context("/", method="GET", headers={"Authorization": "Bearer test_token"}):
            result = protected_view()

        # Assert
        assert result["success"] is True
        assert result["tenant_id"] == tenant_id

    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    def test_dataset_not_found_raises_not_found(self, mock_validate_token, mock_db, app):
        """Test that NotFound is raised when dataset doesn't exist."""
        # Arrange
        mock_api_token = Mock()
        mock_api_token.tenant_id = str(uuid.uuid4())
        mock_validate_token.return_value = mock_api_token

        mock_db.session.query.return_value.where.return_value.first.return_value = None

        @validate_dataset_token
        def protected_view(dataset_id=None, **kwargs):
            return {"success": True}

        # Act & Assert
        with app.test_request_context("/", method="GET"):
            with pytest.raises(NotFound) as exc_info:
                protected_view(dataset_id=str(uuid.uuid4()))
            assert "Dataset not found" in str(exc_info.value)

    @patch("controllers.service_api.wraps.user_logged_in")
    @patch("controllers.service_api.wraps.current_app")
    @patch("controllers.service_api.wraps.db")
    @patch("controllers.service_api.wraps.validate_and_get_api_token")
    @patch("controllers.service_api.wraps.DynamicRuntimeContextService")
    @patch("controllers.service_api.wraps.is_dynamic_api_key_header_enabled_for_request", return_value=True)
    def test_dataset_token_captures_runtime_context_when_only_env_header_present(
        self,
        mock_dynamic_gate,
        mock_dynamic_service,
        mock_validate_token,
        mock_db,
        mock_current_app,
        mock_user_logged_in,
        app,
    ):
        mock_current_app.login_manager = Mock()

        tenant_id = str(uuid.uuid4())
        dataset_id = str(uuid.uuid4())
        mock_api_token = Mock()
        mock_api_token.tenant_id = tenant_id
        mock_validate_token.return_value = mock_api_token

        mock_dataset = Mock()
        mock_dataset.enable_api = True

        mock_tenant = Mock()
        mock_tenant.id = tenant_id
        mock_tenant.status = TenantStatus.NORMAL

        mock_ta = Mock()
        mock_ta.account_id = str(uuid.uuid4())

        mock_account = Mock()
        mock_account.id = mock_ta.account_id
        mock_account.current_tenant = mock_tenant

        query_dataset = Mock()
        query_dataset.where.return_value.first.return_value = mock_dataset

        query_account = Mock()
        query_account.where.return_value.first.return_value = mock_account

        query_tenant_join = Mock()
        query_tenant_join.where.return_value.where.return_value.where.return_value.where.return_value.one_or_none.return_value = (
            mock_tenant,
            mock_ta,
        )

        mock_db.session.query.side_effect = [query_dataset, query_tenant_join, query_account]
        mock_dynamic_service.capture_request_runtime_context_from_headers.return_value = "binding-123"

        encoded_overrides = base64.b64encode(json.dumps({"third_user": "alice"}).encode("utf-8")).decode("utf-8")

        @validate_dataset_token
        def protected_view(tenant_id, dataset_id=None):
            return {"tenant_id": tenant_id, "dataset_id": dataset_id}

        with app.test_request_context(
            "/datasets/test/pipeline/run",
            method="POST",
            headers={"Authorization": "Bearer test_token", "Upstream-Env-Variables": encoded_overrides},
        ):
            result = protected_view(dataset_id=dataset_id)

        assert result["tenant_id"] == tenant_id
        mock_dynamic_gate.assert_called_once_with()
        mock_dynamic_service.capture_request_runtime_context_from_headers.assert_called_once_with()


class TestFetchUserArg:
    """Test suite for FetchUserArg model"""

    def test_fetch_user_arg_defaults(self):
        """Test FetchUserArg default values."""
        # Arrange & Act
        arg = FetchUserArg(fetch_from=WhereisUserArg.JSON)

        # Assert
        assert arg.fetch_from == WhereisUserArg.JSON
        assert arg.required is False

    def test_fetch_user_arg_required(self):
        """Test FetchUserArg with required=True."""
        # Arrange & Act
        arg = FetchUserArg(fetch_from=WhereisUserArg.QUERY, required=True)

        # Assert
        assert arg.fetch_from == WhereisUserArg.QUERY
        assert arg.required is True


class TestDatasetApiResource:
    """Test suite for DatasetApiResource base class"""

    def test_method_decorators_has_validate_dataset_token(self):
        """Test that DatasetApiResource has validate_dataset_token in method_decorators."""
        # Assert
        assert validate_dataset_token in DatasetApiResource.method_decorators

    def test_get_dataset_method_exists(self):
        """Test that get_dataset method exists on DatasetApiResource."""
        # Assert
        assert hasattr(DatasetApiResource, "get_dataset")
