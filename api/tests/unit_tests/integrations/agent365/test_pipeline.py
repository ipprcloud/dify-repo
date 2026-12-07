"""Exercise the real Microsoft pipeline in a child process, with all HTTP replaced.

The subprocess isolates OTel's global provider; synthetic tokens never reach a
real authority. Assertions cover native SDK serialization and identity partitioning.
"""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("bad_setting", ["metadata", "missing_credential", "extra_endpoint", "oversized_batch"])
def test_invalid_export_configuration_starts_no_provider_or_worker(monkeypatch, bad_setting):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4

    from opentelemetry.sdk.resources import Resource
    from pydantic import SecretStr

    from integrations.agent365 import pipeline
    from integrations.agent365.identity import AgentBinding, IdentityRegistry
    from integrations.agent365.token_resolver import BlueprintCredential

    binding = AgentBinding(
        dify_tenant_id=uuid4(),
        dify_app_id=uuid4(),
        microsoft_tenant_id=uuid4(),
        blueprint_app_id=uuid4(),
        agent_app_id=uuid4(),
        agent_name="test",
    )
    credential = BlueprintCredential(
        microsoft_tenant_id=binding.microsoft_tenant_id,
        blueprint_app_id=binding.blueprint_app_id,
        client_secret="SYNTHETIC",
    )
    config = SimpleNamespace(
        ENABLE_OTEL=False,
        AGENT365_EXPORT_ENABLED=True,
        AGENT365_CONTENT_POLICY="redacted",
        AGENT365_CREDENTIALS_JSON=SecretStr("[]"),
        AGENT365_TOKEN_TIMEOUT_SECONDS=1,
        AGENT365_EXPORT_QUEUE_SIZE=64,
        AGENT365_EXPORT_BATCH_SIZE=32,
    )
    monkeypatch.setattr(
        pipeline, "parse_credentials", lambda _: [] if bad_setting == "missing_credential" else [credential]
    )
    if bad_setting == "metadata":
        config.AGENT365_CONTENT_POLICY = "metadata"
    elif bad_setting == "extra_endpoint":
        config.OTEL_EXPORTER_OTLP_ENDPOINT = "http://unintended.invalid"
    elif bad_setting == "oversized_batch":
        config.AGENT365_EXPORT_BATCH_SIZE = 128
    worker, provider = MagicMock(), MagicMock()
    monkeypatch.setattr(pipeline, "BatchSpanProcessor", worker)
    monkeypatch.setattr(pipeline.trace, "set_tracer_provider", provider)
    with pytest.raises(ValueError):
        pipeline.configure(config, Resource({}), IdentityRegistry([binding]), [binding], MagicMock())
    worker.assert_not_called()
    provider.assert_not_called()


@pytest.mark.parametrize("policy", ["redacted", "full"])
def test_real_distro_pipeline_with_fake_transport(policy):
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--child", policy],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def run_fake_export(policy="redacted"):
    import base64
    import json
    import time
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from unittest.mock import patch
    from uuid import uuid4

    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from pydantic import SecretStr

    from integrations.agent365.identity import AgentBinding, IdentityRegistry
    from integrations.agent365.observation import current_scope, model_callbacks, observe_application, observe_tool
    from integrations.agent365.pipeline import configure
    from integrations.agent365.token_resolver import RESOURCE_ID

    tenant, blueprint, workspace = uuid4(), uuid4(), uuid4()
    bindings = [
        AgentBinding(
            dify_tenant_id=workspace,
            dify_app_id=uuid4(),
            microsoft_tenant_id=tenant,
            blueprint_app_id=blueprint,
            agent_app_id=uuid4(),
            agent_name=f"Test {i}",
        )
        for i in range(2)
    ]
    config = SimpleNamespace(
        ENABLE_OTEL=True,
        OTEL_SAMPLING_RATE=1,
        OTEL_MAX_QUEUE_SIZE=256,
        OTEL_MAX_EXPORT_BATCH_SIZE=64,
        OTEL_BATCH_EXPORT_SCHEDULE_DELAY=60000,
        OTEL_BATCH_EXPORT_TIMEOUT=5000,
        AGENT365_EXPORT_ENABLED=True,
        AGENT365_CONTENT_POLICY=policy,
        AGENT365_CREDENTIALS_JSON=SecretStr(
            json.dumps(
                [{"microsoft_tenant_id": str(tenant), "blueprint_app_id": str(blueprint), "client_secret": "SECRET"}]
            )
        ),
        AGENT365_TOKEN_TIMEOUT_SECONDS=1,
        AGENT365_EXPORT_QUEUE_SIZE=256,
        AGENT365_EXPORT_BATCH_SIZE=64,
        AGENT365_EXPORT_DELAY_MS=60000,
        AGENT365_EXPORT_TIMEOUT_MS=5000,
        AGENT365_MAX_ACTIVE_OPERATIONS=256,
    )
    requests = []

    def fake_request(session, method, url, **kwargs):
        assert method.lower() == "post"
        assert url.startswith("https://agent365.svc.cloud.microsoft/observabilityService/tenants/")
        requests.append((url, kwargs))
        return SimpleNamespace(status_code=200, headers={}, text="")

    def fake_msal(**kwargs):
        def acquire(**options):
            if kwargs["client_id"] == str(blueprint):
                assert options["data"]["fmi_path"] in {str(b.agent_app_id) for b in bindings}
                return {"access_token": "INTERMEDIATE"}
            claims = {"tid": str(tenant), "appid": kwargs["client_id"], "aud": RESOURCE_ID, "exp": time.time() + 3600}
            payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
            return {"access_token": f"header.{payload}.signature"}

        return SimpleNamespace(acquire_token_for_client=acquire)

    @observe_tool
    def tool_call(tool, app_id):
        yield "public tool result" if policy == "full" else "SECRET TOOL RESULT"

    @observe_application
    def run(application_generate_entity):
        ambient = current_scope().root
        ambient.add_event("SECRET LOG", {"exception.message": "SECRET"})
        ambient.set_attribute("unexpected.body", "SECRET")
        ambient.set_attribute("gen_ai.input.messages", "synthetic user request" if policy == "full" else "SECRET")
        callback = model_callbacks([], "test")[0]
        callback.on_before_invoke(
            model="test",
            credentials={"api_key": "SECRET"},
            prompt_messages=[SimpleNamespace(role="user", content="synthetic user request")],
        )
        callback.on_after_invoke(
            result=SimpleNamespace(
                message=SimpleNamespace(content="synthetic model answer"),
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3),
            )
        )
        tool = SimpleNamespace(entity=SimpleNamespace(identity=SimpleNamespace(name="test-tool")))
        assert list(tool_call(tool, application_generate_entity.app_config.app_id)) == [
            "public tool result" if policy == "full" else "SECRET TOOL RESULT"
        ]

    with patch("requests.Session.request", fake_request), patch("msal.ConfidentialClientApplication", fake_msal):
        legacy = InMemorySpanExporter()
        provider = configure(
            config, Resource.create({"service.name": "dify-test"}), IdentityRegistry(bindings), bindings, legacy
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(
                pool.map(
                    run,
                    [
                        SimpleNamespace(
                            app_config=SimpleNamespace(app_id=str(b.dify_app_id), tenant_id=str(workspace)),
                            task_id=str(uuid4()),
                        )
                        for b in bindings
                        for _ in range(5)
                    ],
                )
            )
        # A third-party span carrying an apparent agent identity must not leak into export.
        with trace.get_tracer("untrusted").start_as_current_span(
            "forged",
            attributes={
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.id": str(bindings[0].agent_app_id),
                "microsoft.tenant.id": str(tenant),
            },
        ):
            pass
        assert provider.force_flush(10000)
        assert [span.name for span in legacy.get_finished_spans()] == ["forged"]
        provider.shutdown()
    counts = {}
    for url, kwargs in requests:
        agent_id = url.split("/agents/")[1].split("/")[0]
        assert agent_id in {str(b.agent_app_id) for b in bindings}
        auth = kwargs["headers"]["authorization"].split(" ")[1]
        claims = json.loads(base64.urlsafe_b64decode(auth.split(".")[1] + "=" * (-len(auth.split(".")[1]) % 4)))
        assert claims["appid"] == agent_id
        body = kwargs["data"].decode()
        assert "SECRET" not in body
        assert "forged" not in body
        if policy == "full":
            assert "synthetic" in body or "public tool result" in body
        payload = json.loads(body)
        spans = [s for r in payload["resourceSpans"] for scope in r["scopeSpans"] for s in scope["spans"]]
        counts[agent_id] = counts.get(agent_id, 0) + len(spans)
        for span in spans:
            assert span["attributes"]["gen_ai.agent.id"] == agent_id
    assert counts == {str(b.agent_app_id): 15 for b in bindings}, counts


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
    run_fake_export(sys.argv[2] if len(sys.argv) > 2 else "redacted")
