from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

from core.app.entities.app_invoke_entities import ModelConfigWithCredentialsEntity
from core.errors.error import ProviderTokenNotInitError
from core.model_manager import ModelInstance, ModelManager
from core.provider_manager import ProviderManager
from dify_graph.model_runtime.entities.model_entities import ModelType
from dify_graph.nodes.llm.entities import ModelConfig
from dify_graph.nodes.llm.exc import LLMModeRequiredError, ModelNotExistError
from dify_graph.nodes.llm.protocols import CredentialsProvider, ModelFactory
from services.dynamic_runtime_context_service import DynamicRuntimeContextService

logger = logging.getLogger(__name__)


@contextmanager
def _with_dynamic_execution_context(run_context: Mapping[str, Any] | None):
    if not run_context:
        yield
        return

    binding_id = run_context.get("binding_id")
    task_id = run_context.get("task_id")
    conversation_id = run_context.get("conversation_id")
    if not any([binding_id, task_id, conversation_id]):
        yield
        return

    DynamicRuntimeContextService.set_current_execution_context(
        binding_id=str(binding_id) if binding_id else None,
        task_id=str(task_id) if task_id else None,
        conversation_id=str(conversation_id) if conversation_id else None,
    )
    logger.debug(
        "Dynamic api key runtime context applied: binding_id=%s task_id=%s conversation_id=%s",
        binding_id,
        task_id,
        conversation_id,
    )
    try:
        yield
    finally:
        logger.debug(
            "Dynamic api key runtime context released: binding_id=%s task_id=%s conversation_id=%s",
            binding_id,
            task_id,
            conversation_id,
        )
        DynamicRuntimeContextService.clear_current_execution_context()


class DifyCredentialsProvider:
    tenant_id: str
    provider_manager: ProviderManager

    def __init__(
        self,
        tenant_id: str,
        provider_manager: ProviderManager | None = None,
        run_context: Mapping[str, Any] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.provider_manager = provider_manager or ProviderManager()
        self.run_context = run_context

    def fetch(self, provider_name: str, model_name: str) -> dict[str, Any]:
        with _with_dynamic_execution_context(self.run_context):
            dynamic_context_active = any(DynamicRuntimeContextService.get_current_execution_context())
            logger.debug(
                "Dynamic api key credential fetch started: tenant_id=%s provider=%s model=%s dynamic_context_active=%s",
                self.tenant_id,
                provider_name,
                model_name,
                dynamic_context_active,
            )
            provider_configurations = self.provider_manager.get_configurations(self.tenant_id)
            provider_configuration = provider_configurations.get(provider_name)
            if not provider_configuration:
                raise ValueError(f"Provider {provider_name} does not exist.")

            provider_model = provider_configuration.get_provider_model(model_type=ModelType.LLM, model=model_name)
            if provider_model is None:
                raise ModelNotExistError(f"Model {model_name} not exist.")
            provider_model.raise_for_status()

            credentials = provider_configuration.get_current_credentials(model_type=ModelType.LLM, model=model_name)
            if credentials is None:
                raise ProviderTokenNotInitError(f"Model {model_name} credentials is not initialized.")

            return credentials


class DifyModelFactory:
    tenant_id: str
    model_manager: ModelManager

    def __init__(
        self,
        tenant_id: str,
        model_manager: ModelManager | None = None,
        run_context: Mapping[str, Any] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.model_manager = model_manager or ModelManager()
        self.run_context = run_context

    def init_model_instance(self, provider_name: str, model_name: str) -> ModelInstance:
        with _with_dynamic_execution_context(self.run_context):
            dynamic_context_active = any(DynamicRuntimeContextService.get_current_execution_context())
            logger.debug(
                "Dynamic api key model instance init started: "
                "tenant_id=%s provider=%s model=%s dynamic_context_active=%s",
                self.tenant_id,
                provider_name,
                model_name,
                dynamic_context_active,
            )
            return self.model_manager.get_model_instance(
                tenant_id=self.tenant_id,
                provider=provider_name,
                model_type=ModelType.LLM,
                model=model_name,
            )


def build_dify_model_access(
    tenant_id: str,
    run_context: Mapping[str, Any] | None = None,
) -> tuple[CredentialsProvider, ModelFactory]:
    return (
        DifyCredentialsProvider(tenant_id=tenant_id, run_context=run_context),
        DifyModelFactory(tenant_id=tenant_id, run_context=run_context),
    )


def fetch_model_config(
    *,
    node_data_model: ModelConfig,
    credentials_provider: CredentialsProvider,
    model_factory: ModelFactory,
) -> tuple[ModelInstance, ModelConfigWithCredentialsEntity]:
    if not node_data_model.mode:
        raise LLMModeRequiredError("LLM mode is required.")

    credentials = credentials_provider.fetch(node_data_model.provider, node_data_model.name)
    model_instance = model_factory.init_model_instance(node_data_model.provider, node_data_model.name)
    provider_model_bundle = model_instance.provider_model_bundle

    provider_model = provider_model_bundle.configuration.get_provider_model(
        model=node_data_model.name,
        model_type=ModelType.LLM,
    )
    if provider_model is None:
        raise ModelNotExistError(f"Model {node_data_model.name} not exist.")
    provider_model.raise_for_status()

    completion_params = dict(node_data_model.completion_params)
    stop = completion_params.pop("stop", [])
    if not isinstance(stop, list):
        stop = []

    model_schema = model_instance.model_type_instance.get_model_schema(node_data_model.name, credentials)
    if not model_schema:
        raise ModelNotExistError(f"Model {node_data_model.name} not exist.")

    model_instance.provider = node_data_model.provider
    model_instance.model_name = node_data_model.name
    model_instance.credentials = credentials
    model_instance.parameters = completion_params
    model_instance.stop = tuple(stop)

    return model_instance, ModelConfigWithCredentialsEntity(
        provider=node_data_model.provider,
        model=node_data_model.name,
        model_schema=model_schema,
        mode=node_data_model.mode,
        provider_model_bundle=provider_model_bundle,
        credentials=credentials,
        parameters=completion_params,
        stop=stop,
    )
