"""Extensible AI providers and typed execution-time credentials."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from os import PathLike
from typing import Any, BinaryIO, Protocol, runtime_checkable

from django.core.files import File
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from bloomerp.agents.definition import ModelModalities
from bloomerp.agents.runtime import (
    AgentRuntime,
    AgentRuntimeConfig,
    AgentRuntimeCredentials,
    AgentRuntimeRunRequest,
)
from bloomerp.utils.registry import RegistryDefinition


type InvocationFile = str | PathLike[str] | BinaryIO | File


class InvalidAgentOutput(ValueError):
    """Indicate that a provider could not produce the requested response schema."""


@runtime_checkable
class DirectInvocationProvider(Protocol):
    """Provider integration capable of answering a stateless prompt."""

    def invoke[OutputT: BaseModel](
        self,
        request: AgentRuntimeRunRequest,
        credentials: AgentRuntimeCredentials,
        input_text: str,
        files: Sequence[InvocationFile],
        output_schema: type[OutputT] | None,
    ) -> str | OutputT:
        """Return plain text or an instance of the requested response schema."""
        ...


class AIProviderCredentialsSchema(BaseModel):
    """Validate provider credentials without including them in public serialization."""

    model_config = ConfigDict(extra="forbid")


class DefaultAIProviderCredentialsSchema(AIProviderCredentialsSchema):
    """Require an explicit API key for the built-in remote providers."""

    api_key: SecretStr


class AIProviderDefinition(RegistryDefinition):
    """Bind a provider ID to its runtime, settings schema, and credential schema.

    The ID appears on saved provider configuration and selects the runtime.
    Keep credentials in the separate credential schema and validated
    provider options in the settings schema.

    <!--START_BLOOMERP_EXAMPLE title="Register a project provider using an existing runtime" kind="extension"-->
    Reuse the built-in provider’s runtime, credential schema and integration
    under a project-owned ID.

    ```python
    from bloomerp.agents.providers.definition import AIProviderDefinition
    from bloomerp.agents.providers.registry import AI_PROVIDER_REGISTRY

    original = AI_PROVIDER_REGISTRY.openai
    reviews = AIProviderDefinition(
        id="example_review_provider",
        name="Review provider",
        description="A provider entry for document review agents.",
        runtime=original.runtime,
        runtime_factory=original.runtime_factory,
        credentials_schema=original.credentials_schema,
        config_schema=original.config_schema,
        integration=original.integration,
    )
    AI_PROVIDER_REGISTRY.register(reviews.id, reviews)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Constrain provider settings for a short-answer agent" kind="extension"-->
    Pass the same settings schema to the definition and integration so both
    validate the response length cap.

    ```python
    from pydantic import Field

    from bloomerp.agents.providers.builtins.pydantic_ai_common import PydanticAIProvider, PydanticAISettings
    from bloomerp.agents.providers.builtins.pydantic_open_ai import create_openai_model
    from bloomerp.agents.providers.definition import AIProviderDefinition
    from bloomerp.agents.providers.registry import AI_PROVIDER_REGISTRY, pydantic_runtime


    class ShortAnswerSettings(PydanticAISettings):
        '''Apply a smaller output limit for short-answer agents.'''

        max_tokens: int = Field(default=256, gt=0, le=512, strict=True)


    short_answers = AIProviderDefinition(
        id="example_short_answers",
        name="Short-answer provider",
        runtime_factory=pydantic_runtime,
        config_schema=ShortAnswerSettings,
        integration=PydanticAIProvider(create_openai_model, ShortAnswerSettings),
    )
    AI_PROVIDER_REGISTRY.register(short_answers.id, short_answers)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")
    id: str = Field(min_length=1, description="Stable ID stored on the provider configuration.")
    name: str = Field(min_length=1, description="Provider name shown when setting up a connection.")
    description: str = Field(
        default="",
        description="User-facing explanation shown when choosing this provider.",
    )
    runtime: str = Field(default="pydantic_ai", description="Identifier of the runtime implementation.")
    runtime_factory: Callable[[AgentRuntimeConfig], AgentRuntime] = Field(
        description="Callback that constructs a runtime for validated configuration."
    )
    credentials_schema: type[AIProviderCredentialsSchema] = Field(
        default=DefaultAIProviderCredentialsSchema, description="Pydantic schema for provider credentials."
    )
    config_schema: type[BaseModel] = Field(description="Pydantic schema for provider runtime settings.")
    integration: Any = Field(default=None, description="Provider-specific integration. Implement DirectInvocationProvider to accept stateless prompts.")
    model_identifier_factory: (
        Callable[[AIProviderCredentialsSchema, str | None], list[tuple[str, str]]]
        | None
    ) = Field(default=None, description="Optional callback that discovers selectable model identifiers.")
    model_modalities_factory: (
        Callable[[str, AIProviderCredentialsSchema, str | None], ModelModalities | None]
        | None
    ) = Field(default=None, description="Optional callback that discovers the selected model's supported modalities.")


AIProviderDefintion = AIProviderDefinition
