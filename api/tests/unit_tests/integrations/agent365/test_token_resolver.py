"""FMI exchange uses synthetic tokens; a real MSAL client also checks the HTTP contract offline."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from integrations.agent365.identity import AgentBinding
from integrations.agent365.token_resolver import (
    EXCHANGE_SCOPE,
    OBSERVABILITY_SCOPE,
    RESOURCE_ID,
    AgentTokenResolver,
    BlueprintCredential,
    parse_credentials,
)


def make_binding(**kwargs):
    values = {
        "dify_tenant_id": uuid4(),
        "dify_app_id": uuid4(),
        "microsoft_tenant_id": uuid4(),
        "blueprint_app_id": uuid4(),
        "agent_app_id": uuid4(),
        "agent_name": "Test",
    }
    return AgentBinding(**(values | kwargs))


def token_for(binding, **overrides):
    claims = {
        "tid": str(binding.microsoft_tenant_id),
        "appid": str(binding.agent_app_id),
        "aud": RESOURCE_ID,
        "exp": 4600,
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims | overrides).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def credentials(binding):
    return BlueprintCredential(
        microsoft_tenant_id=binding.microsoft_tenant_id,
        blueprint_app_id=binding.blueprint_app_id,
        client_secret="SECRET",
    )


def test_fmi_flow_cache_and_unknown_identity_rejection():
    binding = make_binding()
    blueprint, instance = MagicMock(), MagicMock()
    blueprint.acquire_token_for_client.return_value = {"access_token": "INTERMEDIATE"}
    expected = token_for(binding)
    instance.acquire_token_for_client.return_value = {"access_token": expected}
    factory = MagicMock(side_effect=[blueprint, instance])
    resolver = AgentTokenResolver([binding], [credentials(binding)], factory=factory, clock=lambda: 1000)
    key = str(binding.agent_app_id), str(binding.microsoft_tenant_id)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: resolver(*key), range(8))) == [expected] * 8
    assert factory.call_count == 2
    blueprint.acquire_token_for_client.assert_called_once_with(scopes=[EXCHANGE_SCOPE], data={"fmi_path": key[0]})
    instance.acquire_token_for_client.assert_called_once_with(scopes=[OBSERVABILITY_SCOPE])
    assert factory.call_args_list[1].kwargs["client_credential"] == {"client_assertion": "INTERMEDIATE"}
    assert resolver(str(uuid4()), key[1]) is None
    assert resolver(key[0], str(uuid4())) is None
    assert factory.call_count == 2


def test_same_tenant_different_agents_never_share_tokens():
    first = make_binding()
    second = make_binding(microsoft_tenant_id=first.microsoft_tenant_id, blueprint_app_id=first.blueprint_app_id)
    by_id = {str(b.agent_app_id): token_for(b) for b in (first, second)}

    def factory(**kwargs):
        result = MagicMock()
        token = by_id.get(kwargs["client_id"], "INTERMEDIATE")
        result.acquire_token_for_client.return_value = {"access_token": token}
        return result

    resolver = AgentTokenResolver([first, second], [credentials(first)], factory=factory, clock=lambda: 1000)
    for binding in (first, second):
        assert resolver(str(binding.agent_app_id), str(binding.microsoft_tenant_id)) == by_id[str(binding.agent_app_id)]


def test_real_msal_sends_fmi_path_as_form_data_without_network():
    from msal import ConfidentialClientApplication

    binding = make_binding()
    tenant = str(binding.microsoft_tenant_id)
    authority = f"https://login.microsoftonline.com/{tenant}"
    expected = token_for(binding)
    posts = []

    class Response:
        status_code = 200
        headers = {}

        def __init__(self, payload):
            self.text = json.dumps(payload)

        def json(self):
            return json.loads(self.text)

    class OfflineHttp:
        def get(self, url, **kwargs):
            assert url.startswith(authority + "/")
            return Response(
                {
                    "authorization_endpoint": authority + "/oauth2/v2.0/authorize",
                    "token_endpoint": authority + "/oauth2/v2.0/token",
                    "issuer": authority + "/v2.0",
                }
            )

        # Keep a strict signature: unsupported top-level FMI kwargs must fail.
        def post(self, url, headers=None, data=None, params=None, timeout=None):
            assert url == authority + "/oauth2/v2.0/token"
            posts.append(dict(data))
            assert data["grant_type"] == "client_credentials"
            if data["client_id"] == str(binding.blueprint_app_id):
                assert data["fmi_path"] == str(binding.agent_app_id)
                assert data["scope"] == EXCHANGE_SCOPE
                token = "INTERMEDIATE"
            else:
                assert data["client_id"] == str(binding.agent_app_id)
                assert data["client_assertion"] == "INTERMEDIATE"
                assert data["scope"] == OBSERVABILITY_SCOPE
                token = expected
            return Response({"access_token": token, "token_type": "Bearer", "expires_in": 3600})

    def factory(**kwargs):
        return ConfidentialClientApplication(**kwargs, instance_discovery=False, http_client=OfflineHttp())

    resolver = AgentTokenResolver([binding], [credentials(binding)], factory=factory, clock=lambda: 1000)
    assert resolver(str(binding.agent_app_id), tenant) == expected
    assert len(posts) == 2


@pytest.mark.parametrize("override", [{"tid": "wrong"}, {"appid": "wrong"}, {"aud": "wrong"}, {"exp": 1001}])
def test_wrong_token_identity_audience_or_expiry_is_rejected_and_cooled_down(override, caplog):
    binding = make_binding()
    app = MagicMock()
    app.acquire_token_for_client.return_value = {"access_token": token_for(binding, **override), "error": "SECRET"}
    factory = MagicMock(return_value=app)
    resolver = AgentTokenResolver([binding], [credentials(binding)], factory=factory, clock=lambda: 1000)
    assert resolver(str(binding.agent_app_id), str(binding.microsoft_tenant_id)) is None
    assert resolver(str(binding.agent_app_id), str(binding.microsoft_tenant_id)) is None
    assert factory.call_count == 2
    assert "SECRET" not in caplog.text


def test_cache_is_cleared_on_fork_and_refresh_failure_does_not_reuse_stale_token(caplog):
    binding = make_binding()
    clock = [1000]
    app = MagicMock()
    app.acquire_token_for_client.return_value = {"access_token": token_for(binding)}
    factory = MagicMock(return_value=app)
    resolver = AgentTokenResolver([binding], [credentials(binding)], factory=factory, clock=lambda: clock[0])
    key = str(binding.agent_app_id), str(binding.microsoft_tenant_id)
    assert resolver(*key)
    clock[0] = 4560
    factory.side_effect = RuntimeError("SECRET")
    assert resolver(*key) is None
    assert not resolver._cache
    resolver.after_fork()
    assert not resolver._cache
    assert not resolver._fail_until
    assert "SECRET" not in caplog.text


def test_credential_configuration_is_bounded_unique_and_redacted():
    binding = make_binding()
    raw = json.dumps([credentials(binding).model_dump(mode="json")])
    # Serialize the real value only for this synthetic fixture.
    item = json.loads(raw)[0]
    item["client_secret"] = "SECRET"
    assert "SECRET" not in repr(parse_credentials(json.dumps([item])))
    with pytest.raises(ValueError):
        parse_credentials(json.dumps([item, item]))
    with pytest.raises(ValueError):
        AgentTokenResolver([binding], [], factory=MagicMock())
