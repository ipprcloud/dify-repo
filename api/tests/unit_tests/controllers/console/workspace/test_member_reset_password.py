from contextlib import ExitStack, contextmanager
from unittest.mock import MagicMock, patch

import pytest
from werkzeug.exceptions import Forbidden, HTTPException

from controllers.console.workspace.members import MemberResetPasswordApi
from models.account import Account, TenantAccountRole


def unwrap(func):
    while hasattr(func, "__wrapped__"):
        func = func.__wrapped__
    return func


def make_account(*, is_admin_or_owner: bool):
    account = Account(name="User", email="user@example.com")
    account.role = TenantAccountRole.ADMIN if is_admin_or_owner else TenantAccountRole.EDITOR
    account._current_tenant = MagicMock(id="tenant1")
    return account


@contextmanager
def patch_console_guards(*, is_admin_or_owner: bool = False):
    account = make_account(is_admin_or_owner=is_admin_or_owner)
    user_proxy = MagicMock()
    user_proxy._get_current_object.return_value = account
    user_proxy.is_authenticated = True
    with ExitStack() as stack:
        stack.enter_context(patch("controllers.console.workspace.members.dify_config.EDITION", "CLOUD"))
        stack.enter_context(patch("libs.login.dify_config.LOGIN_DISABLED", True))
        stack.enter_context(
            patch("controllers.console.workspace.members.current_account_with_tenant", return_value=(account, "tenant1"))
        )
        stack.enter_context(
            patch("controllers.console.wraps.current_account_with_tenant", return_value=(account, "tenant1"))
        )
        stack.enter_context(patch("libs.login.current_user", user_proxy))
        yield account


class TestMemberResetPasswordApi:
    def test_reset_password_forbidden_for_non_admin(self, app):
        api = MemberResetPasswordApi()
        with (
            app.test_request_context("/"),
            patch_console_guards(is_admin_or_owner=False),
        ):
            with pytest.raises(Forbidden):
                api.post("member-1")

    def test_reset_password_member_not_found(self, app):
        api = MemberResetPasswordApi()
        method = unwrap(api.post)

        tenant = MagicMock()
        user = MagicMock(current_tenant=tenant)

        with (
            app.test_request_context("/"),
            patch("controllers.console.workspace.members.current_account_with_tenant", return_value=(user, "t1")),
            patch("controllers.console.workspace.members.db.session.get") as get_mock,
        ):
            get_mock.return_value = None
            with pytest.raises(HTTPException) as exc_info:
                method(api, "nonexistent-id")
            assert exc_info.value.code == 404

    def test_reset_password_success(self, app):
        api = MemberResetPasswordApi()
        method = unwrap(api.post)

        tenant = MagicMock()
        user = MagicMock(current_tenant=tenant)
        member = MagicMock()
        member.id = "member-1"
        member.name = "Test Member"
        member.email = "member@test.com"
        member.password = None
        member.password_salt = None

        expected_password = "dGVzdC1iYXNlNjQtcGFzc3dvcmQ="

        with (
            app.test_request_context("/"),
            patch("controllers.console.workspace.members.current_account_with_tenant", return_value=(user, "t1")),
            patch("controllers.console.workspace.members.db.session.get") as get_mock,
            patch("controllers.console.workspace.members.TenantService.is_member", return_value=True),
            patch(
                "controllers.console.workspace.members.AccountService.reset_account_password",
                return_value=expected_password,
            ),
        ):
            get_mock.return_value = member
            result, status = method(api, "member-1")

        assert status == 200
        assert "password" in result
        assert result["password"] == expected_password

    def test_reset_password_member_not_in_tenant(self, app):
        api = MemberResetPasswordApi()
        method = unwrap(api.post)

        tenant = MagicMock()
        user = MagicMock(current_tenant=tenant)
        member = MagicMock()
        member.id = "member-1"

        with (
            app.test_request_context("/"),
            patch("controllers.console.workspace.members.current_account_with_tenant", return_value=(user, "t1")),
            patch("controllers.console.workspace.members.db.session.get") as get_mock,
            patch("controllers.console.workspace.members.TenantService.is_member", return_value=False),
        ):
            get_mock.return_value = member
            with pytest.raises(HTTPException) as exc_info:
                method(api, "member-1")
            assert exc_info.value.code == 404

    def test_reset_password_no_tenant(self, app):
        api = MemberResetPasswordApi()
        method = unwrap(api.post)

        user = MagicMock(current_tenant=None)

        with (
            app.test_request_context("/"),
            patch("controllers.console.workspace.members.current_account_with_tenant", return_value=(user, "t1")),
        ):
            with pytest.raises(ValueError):
                method(api, "member-1")
