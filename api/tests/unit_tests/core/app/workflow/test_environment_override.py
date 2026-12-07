from __future__ import annotations

from unittest.mock import patch

from core.app.workflow.environment_override import merge_environment_variables_with_runtime_overrides
from factories import variable_factory


def _build_env_var(mapping: dict):
    return variable_factory.build_environment_variable_from_mapping(mapping)


def test_merge_environment_variables_with_runtime_overrides_applies_supported_types() -> None:
    env_vars = [
        _build_env_var({"id": "s", "name": "third_user", "value_type": "string", "value": "default-user"}),
        _build_env_var({"id": "i", "name": "retry_count", "value_type": "integer", "value": 3}),
        _build_env_var({"id": "f", "name": "threshold", "value_type": "float", "value": 1.5}),
    ]

    merged = merge_environment_variables_with_runtime_overrides(
        environment_variables=env_vars,
        env_overrides={
            "third_user": 123,
            "retry_count": "7",
            "threshold": "2.25",
            "unknown_key": "ignored",
        },
    )

    assert [var.value for var in merged] == ["123", 7, 2.25]
    assert [var.name for var in merged] == ["third_user", "retry_count", "threshold"]


def test_merge_environment_variables_with_runtime_overrides_ignores_secret_and_invalid_numbers() -> None:
    env_vars = [
        _build_env_var({"id": "secret", "name": "api_secret", "value_type": "secret", "value": "hidden"}),
        _build_env_var({"id": "count", "name": "retry_count", "value_type": "integer", "value": 5}),
        _build_env_var({"id": "score", "name": "score", "value_type": "float", "value": 1.2}),
    ]

    with patch("core.app.workflow.environment_override.logger") as logger_mock:
        merged = merge_environment_variables_with_runtime_overrides(
            environment_variables=env_vars,
            env_overrides={
                "api_secret": "override",
                "retry_count": "oops",
                "score": object(),
            },
        )

    assert [var.value for var in merged] == ["hidden", 5, 1.2]
    assert logger_mock.warning.call_count == 3


def test_merge_environment_variables_with_runtime_overrides_returns_original_values_without_overrides() -> None:
    env_vars = [
        _build_env_var({"id": "s", "name": "third_user", "value_type": "string", "value": "default-user"}),
    ]

    merged = merge_environment_variables_with_runtime_overrides(environment_variables=env_vars, env_overrides=None)

    assert merged[0].value == "default-user"
    assert merged[0] is env_vars[0]
