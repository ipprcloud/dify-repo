from datetime import datetime
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from werkzeug.exceptions import BadRequest, Forbidden, NotFound

import controllers.console.explore.installed_app as module


def unwrap(func):
    while hasattr(func, "__wrapped__"):
        func = func.__wrapped__
    return func


class ScalarResult:
    def __init__(self, items: list[MagicMock]):
        self._items = items

    def all(self):
        return self._items


def build_installed_app(installed_app_id: str, app_id: str, created_by: str):
    app = MagicMock(id=app_id, created_by=created_by)
    installed_app = MagicMock()
    installed_app.id = installed_app_id
    installed_app.app_id = app_id
    installed_app.app = app
    installed_app.app_owner_tenant_id = "t2"
    installed_app.is_pinned = False
    installed_app.last_used_at = datetime(2024, 1, 1)
    return installed_app


@pytest.fixture
def tenant_id():
    return "t1"


@pytest.fixture
def current_user(tenant_id):
    user = MagicMock()
    user.id = "u1"
    user.current_tenant = MagicMock(id=tenant_id)
    return user


@pytest.fixture
def installed_app():
    app = MagicMock()
    app.id = "ia1"
    app.app = MagicMock(id="a1")
    app.app_owner_tenant_id = "t2"
    app.is_pinned = False
    app.last_used_at = datetime(2024, 1, 1)
    return app


@pytest.fixture
def payload_patch():
    def _patch(payload):
        return patch.object(
            type(module.console_ns),
            "payload",
            new_callable=PropertyMock,
            return_value=payload,
        )

    return _patch


class TestInstalledAppsListApi:
    def test_get_installed_apps(self, app, current_user, tenant_id, installed_app):
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        session = MagicMock()
        session.scalars.return_value.all.return_value = [installed_app]

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="owner"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=False)),
            ),
        ):
            result = method(api)

        assert "installed_apps" in result
        assert result["installed_apps"][0]["editable"] is True
        assert result["installed_apps"][0]["uninstallable"] is False

    def test_get_installed_apps_with_app_id_filter(self, app, current_user, tenant_id):
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        session = MagicMock()
        session.scalars.return_value.all.return_value = []

        with (
            app.test_request_context("/?app_id=a1"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="member"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=False)),
            ),
        ):
            result = method(api)

        assert result == {"installed_apps": []}

    def test_get_installed_apps_filters_to_current_users_created_apps(self, app, current_user, tenant_id):
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        owned = build_installed_app("ia-owned", "a-owned", "u1")
        foreign = build_installed_app("ia-foreign", "a-foreign", "u2")
        session = MagicMock()

        def scalars_side_effect(statement):
            compiled = statement.compile()
            if "apps.created_by" in str(compiled) and compiled.params.get("created_by_1") == "u1":
                return ScalarResult([owned])
            return ScalarResult([owned, foreign])

        session.scalars.side_effect = scalars_side_effect

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="member"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=False)),
            ),
        ):
            result = method(api)

        statement = session.scalars.call_args[0][0]
        compiled = statement.compile()

        assert "apps.created_by" in str(compiled)
        assert compiled.params["created_by_1"] == "u1"
        assert [item["id"] for item in result["installed_apps"]] == ["ia-owned"]

    def test_get_installed_apps_with_foreign_app_id_returns_empty_list_for_non_privileged_user(
        self,
        app,
        current_user,
        tenant_id,
    ):
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        foreign = build_installed_app("ia-foreign", "a-foreign", "u2")
        session = MagicMock()

        def scalars_side_effect(statement):
            compiled = statement.compile()
            has_creator_filter = "apps.created_by" in str(compiled)
            has_app_id_filter = compiled.params.get("app_id_1") == "a-foreign"
            if has_creator_filter and has_app_id_filter:
                return ScalarResult([])
            return ScalarResult([foreign])

        session.scalars.side_effect = scalars_side_effect

        with (
            app.test_request_context("/?app_id=a-foreign"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="member"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=False)),
            ),
        ):
            result = method(api)

        statement = session.scalars.call_args[0][0]
        compiled = statement.compile()

        assert "apps.created_by" in str(compiled)
        assert compiled.params["created_by_1"] == "u1"
        assert compiled.params["app_id_1"] == "a-foreign"
        assert result == {"installed_apps": []}

    def test_get_installed_apps_keeps_full_tenant_scope_for_privileged_user(self, app, current_user, tenant_id):
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        owned = build_installed_app("ia-owned", "a-owned", "u1")
        foreign = build_installed_app("ia-foreign", "a-foreign", "u2")
        session = MagicMock()
        session.scalars.return_value = ScalarResult([owned, foreign])

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="owner"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=False)),
            ),
        ):
            result = method(api)

        statement = session.scalars.call_args[0][0]

        assert "apps.created_by" not in str(statement.compile())
        assert [item["id"] for item in result["installed_apps"]] == ["ia-owned", "ia-foreign"]

    def test_get_installed_apps_applies_creator_filter_before_webapp_auth(self, app, current_user, tenant_id):
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        owned = build_installed_app("ia-owned", "a-owned", "u1")
        foreign = build_installed_app("ia-foreign", "a-foreign", "u2")
        session = MagicMock()

        def scalars_side_effect(statement):
            compiled = statement.compile()
            if "apps.created_by" in str(compiled) and compiled.params.get("created_by_1") == "u1":
                return ScalarResult([owned])
            return ScalarResult([owned, foreign])

        session.scalars.side_effect = scalars_side_effect

        mock_webapp_setting = MagicMock(access_mode="restricted")

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="member"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=True)),
            ),
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_get_app_access_mode_by_id",
                return_value={"a-owned": mock_webapp_setting},
            ) as batch_get_mode,
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_is_user_allowed_to_access_webapps",
                return_value={"a-owned": True},
            ) as batch_check_permission,
        ):
            result = method(api)

        batch_get_mode.assert_called_once_with(["a-owned"])
        batch_check_permission.assert_called_once_with(user_id="u1", app_ids=["a-owned"])
        assert [item["id"] for item in result["installed_apps"]] == ["ia-owned"]

    def test_get_installed_apps_with_webapp_auth_enabled(self, app, current_user, tenant_id, installed_app):
        """Test filtering when webapp_auth is enabled."""
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        session = MagicMock()
        session.scalars.return_value.all.return_value = [installed_app]

        mock_webapp_setting = MagicMock()
        mock_webapp_setting.access_mode = "restricted"

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="owner"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=True)),
            ),
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_get_app_access_mode_by_id",
                return_value={"a1": mock_webapp_setting},
            ),
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_is_user_allowed_to_access_webapps",
                return_value={"a1": True},
            ),
        ):
            result = method(api)

        assert len(result["installed_apps"]) == 1

    def test_get_installed_apps_with_webapp_auth_user_denied(self, app, current_user, tenant_id, installed_app):
        """Test filtering when user doesn't have access."""
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        session = MagicMock()
        session.scalars.return_value.all.return_value = [installed_app]

        mock_webapp_setting = MagicMock()
        mock_webapp_setting.access_mode = "restricted"

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="member"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=True)),
            ),
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_get_app_access_mode_by_id",
                return_value={"a1": mock_webapp_setting},
            ),
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_is_user_allowed_to_access_webapps",
                return_value={"a1": False},
            ),
        ):
            result = method(api)

        assert result["installed_apps"] == []

    def test_get_installed_apps_with_sso_verified_access(self, app, current_user, tenant_id, installed_app):
        """Test that sso_verified access mode apps are skipped in filtering."""
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        session = MagicMock()
        session.scalars.return_value.all.return_value = [installed_app]

        mock_webapp_setting = MagicMock()
        mock_webapp_setting.access_mode = "sso_verified"

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="owner"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=True)),
            ),
            patch.object(
                module.EnterpriseService.WebAppAuth,
                "batch_get_app_access_mode_by_id",
                return_value={"a1": mock_webapp_setting},
            ),
        ):
            result = method(api)

        assert len(result["installed_apps"]) == 0

    def test_get_installed_apps_filters_null_apps(self, app, current_user, tenant_id):
        """Test that installed apps with null app are filtered out."""
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        installed_app_with_null = MagicMock()
        installed_app_with_null.app = None

        session = MagicMock()
        session.scalars.return_value.all.return_value = [installed_app_with_null]

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
            patch.object(module.TenantService, "get_user_role", return_value="owner"),
            patch.object(
                module.FeatureService,
                "get_system_features",
                return_value=MagicMock(webapp_auth=MagicMock(enabled=False)),
            ),
        ):
            result = method(api)

        assert result["installed_apps"] == []

    def test_get_installed_apps_current_tenant_none(self, app, tenant_id, installed_app):
        """Test error when current_user.current_tenant is None."""
        api = module.InstalledAppsListApi()
        method = unwrap(api.get)

        current_user = MagicMock()
        current_user.current_tenant = None

        session = MagicMock()
        session.scalars.return_value.all.return_value = [installed_app]

        with (
            app.test_request_context("/"),
            patch.object(module, "current_account_with_tenant", return_value=(current_user, tenant_id)),
            patch.object(module.db, "session", session),
        ):
            with pytest.raises(ValueError, match="current_user.current_tenant must not be None"):
                method(api)


class TestInstalledAppsCreateApi:
    def test_post_success(self, app, tenant_id, payload_patch):
        api = module.InstalledAppsListApi()
        method = unwrap(api.post)

        recommended = MagicMock()
        recommended.install_count = 0

        app_entity = MagicMock()
        app_entity.id = "a1"
        app_entity.is_public = True
        app_entity.tenant_id = "t2"

        session = MagicMock()
        # scalar() is called for recommended_app and installed_app lookups
        session.scalar.side_effect = [recommended, None]
        # get() is called for app PK lookup
        session.get.return_value = app_entity

        with (
            app.test_request_context("/", json={"app_id": "a1"}),
            payload_patch({"app_id": "a1"}),
            patch.object(module.db, "session", session),
            patch.object(module, "current_account_with_tenant", return_value=(None, tenant_id)),
        ):
            result = method(api)

        assert result == {"message": "App installed successfully"}
        assert recommended.install_count == 1

    def test_post_recommended_not_found(self, app, payload_patch):
        api = module.InstalledAppsListApi()
        method = unwrap(api.post)

        session = MagicMock()
        session.scalar.return_value = None

        with (
            app.test_request_context("/", json={"app_id": "a1"}),
            payload_patch({"app_id": "a1"}),
            patch.object(module.db, "session", session),
        ):
            with pytest.raises(NotFound):
                method(api)

    def test_post_app_not_public(self, app, tenant_id, payload_patch):
        api = module.InstalledAppsListApi()
        method = unwrap(api.post)

        recommended = MagicMock()
        app_entity = MagicMock(is_public=False)

        session = MagicMock()
        # scalar() returns recommended_app
        session.scalar.return_value = recommended
        # get() returns the app entity
        session.get.return_value = app_entity

        with (
            app.test_request_context("/", json={"app_id": "a1"}),
            payload_patch({"app_id": "a1"}),
            patch.object(module.db, "session", session),
            patch.object(module, "current_account_with_tenant", return_value=(None, tenant_id)),
        ):
            with pytest.raises(Forbidden):
                method(api)


class TestInstalledAppApi:
    def test_delete_success(self, tenant_id, installed_app):
        api = module.InstalledAppApi()
        method = unwrap(api.delete)

        with (
            patch.object(module, "current_account_with_tenant", return_value=(None, tenant_id)),
            patch.object(module.db, "session"),
        ):
            resp, status = method(installed_app)

        assert status == 204
        assert resp["result"] == "success"

    def test_delete_owned_by_current_tenant(self, tenant_id):
        api = module.InstalledAppApi()
        method = unwrap(api.delete)

        installed_app = MagicMock(app_owner_tenant_id=tenant_id)

        with patch.object(module, "current_account_with_tenant", return_value=(None, tenant_id)):
            with pytest.raises(BadRequest):
                method(installed_app)

    def test_patch_update_pin(self, app, payload_patch, installed_app):
        api = module.InstalledAppApi()
        method = unwrap(api.patch)

        with (
            app.test_request_context("/", json={"is_pinned": True}),
            payload_patch({"is_pinned": True}),
            patch.object(module.db, "session"),
        ):
            result = method(installed_app)

        assert installed_app.is_pinned is True
        assert result["result"] == "success"

    def test_patch_no_change(self, app, payload_patch, installed_app):
        api = module.InstalledAppApi()
        method = unwrap(api.patch)

        with app.test_request_context("/", json={}), payload_patch({}), patch.object(module.db, "session"):
            result = method(installed_app)

        assert result["result"] == "success"
