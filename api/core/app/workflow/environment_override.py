"""Helpers for request-scoped environment variable overrides.

These helpers merge runtime context overrides into the in-memory environment
variable list used to bootstrap a ``VariablePool``. The merge is intentionally
ephemeral: it never mutates workflow DSL or persisted workflow records.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from dify_graph.variables import SecretVariable, VariableBase
from dify_graph.variables.variables import FloatVariable, IntegerVariable, StringVariable

logger = logging.getLogger(__name__)


def merge_environment_variables_with_runtime_overrides(
    *,
    environment_variables: Sequence[VariableBase],
    env_overrides: dict[str, object] | None,
) -> list[VariableBase]:
    """Apply runtime env overrides to workflow-defined environment variables.

    Only workflow-defined variables participate in the merge. Unknown override
    keys are ignored by design. Unsupported values fall back to the workflow's
    default value and emit a warning instead of aborting execution.
    """

    if not env_overrides:
        return list(environment_variables)

    merged_variables: list[VariableBase] = []
    for variable in environment_variables:
        override_value = env_overrides.get(variable.name)
        if override_value is None:
            merged_variables.append(variable)
            continue

        if isinstance(variable, SecretVariable):
            logger.warning("Dynamic runtime env override ignored for secret variable: name=%s", variable.name)
            merged_variables.append(variable)
            continue

        if isinstance(variable, StringVariable):
            merged_variables.append(variable.model_copy(update={"value": str(override_value)}))
            continue

        if isinstance(variable, IntegerVariable):
            coerced_value = _coerce_integer_override(variable.name, override_value)
            if coerced_value is None:
                merged_variables.append(variable)
            else:
                merged_variables.append(variable.model_copy(update={"value": coerced_value}))
            continue

        if isinstance(variable, FloatVariable):
            coerced_value = _coerce_float_override(variable.name, override_value)
            if coerced_value is None:
                merged_variables.append(variable)
            else:
                merged_variables.append(variable.model_copy(update={"value": coerced_value}))
            continue

        merged_variables.append(variable)

    return merged_variables


def _coerce_integer_override(name: str, value: object) -> int | None:
    if isinstance(value, bool):
        logger.warning(
            "Dynamic runtime env override ignored because integer coercion failed: name=%s value_type=%s",
            name,
            type(value).__name__,
        )
        return None

    try:
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError("float override is not an integer")
            return int(value)

        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                raise ValueError("empty string is not an integer")
            return int(normalized)

        return int(value)
    except (TypeError, ValueError):
        logger.warning(
            "Dynamic runtime env override ignored because integer coercion failed: name=%s value_type=%s",
            name,
            type(value).__name__,
        )
        return None


def _coerce_float_override(name: str, value: object) -> float | None:
    if isinstance(value, bool):
        logger.warning(
            "Dynamic runtime env override ignored because float coercion failed: name=%s value_type=%s",
            name,
            type(value).__name__,
        )
        return None

    try:
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                raise ValueError("empty string is not a float")
            return float(normalized)

        return float(value)
    except (TypeError, ValueError):
        logger.warning(
            "Dynamic runtime env override ignored because float coercion failed: name=%s value_type=%s",
            name,
            type(value).__name__,
        )
        return None
