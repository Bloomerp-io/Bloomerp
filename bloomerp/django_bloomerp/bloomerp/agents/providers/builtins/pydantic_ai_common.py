"""Validated model controls shared by built-in PydanticAI providers."""

import asyncio
import mimetypes
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from os import PathLike
from typing import Literal, cast

import httpx
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import BinaryContent
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits
from pydantic_ai.models import Model

from bloomerp.agents.definition import ModelModalities
from bloomerp.agents.providers.definition import InvalidAgentOutput, InvocationFile
from bloomerp.agents.runtime import (
    AgentRuntimeCredentials,
    AgentRuntimePayload,
    AgentRuntimeRunRequest,
)


class PydanticAISettings(AgentRuntimePayload):
    """Allow documented model controls without bypassing the tool/secret boundary.

    ``max_tokens`` is a per-response output cap, separate from the run's token
    budget. Provider-specific settings can be added deliberately as needed.
    Arbitrary headers, request bodies, and provider-hosted tools are not accepted.
    """

    max_tokens: int | None = Field(
        default=None,
        gt=0,
        strict=True,
        description="Output token limit per response. Leave blank for the provider default.",
    )
    temperature: float | None = Field(
        default=None,
        ge=0,
        le=2,
        description="Sampling temperature from 0 to 2. Leave blank for the model default; reasoning models may not support this control.",
    )
    top_p: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Nucleus sampling probability from 0 to 1. Leave blank for the model default.",
    )
    parallel_tool_calls: bool | None = Field(
        default=None,
        strict=True,
        description="Allow multiple tool calls in one response, or use the provider default.",
    )
    seed: int | None = Field(
        default=None,
        strict=True,
        description="Optional deterministic sampling seed, where supported by the model.",
    )
    stop_sequences: list[str] | None = Field(
        default=None,
        description="Stop generation when one of these strings is reached. Enter one string per line.",
    )
    openai_reasoning_effort: (
        Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None
    ) = Field(
        default=None,
        description="Reasoning effort for compatible OpenAI agents. Leave blank for the model default.",
    )


type ModelFactory = Callable[
    [AgentRuntimeRunRequest, AgentRuntimeCredentials, httpx.AsyncClient], Model
]


@dataclass(frozen=True)
class PydanticAIProvider:
    """Register a model factory and its typed settings for one provider identifier.

    Factories receive the request, explicit credentials, and an attempt-owned HTTP
    client. They must return a PydanticAI Agent, avoid global credential defaults,
    and use the supplied client or manage their own resources. Settings subclasses
    can add validated provider-specific options without modifying the runtime.
    """

    factory: ModelFactory
    settings_schema: type[PydanticAISettings] = PydanticAISettings

    def invoke[OutputT: BaseModel](
        self,
        request: AgentRuntimeRunRequest,
        credentials: AgentRuntimeCredentials,
        input_text: str,
        files: Sequence[InvocationFile],
        output_schema: type[OutputT] | None,
    ) -> str | OutputT:
        """Invoke this provider's model with the configured budgets and response schema."""
        from bloomerp.agents.runtimes.pydantic_ai import create_model, supports_attachment

        config = request.config

        def build_file_prompt(model: Model) -> list[str | BinaryContent]:
            """Read bounded, supported files while preserving each stream's position."""
            modalities = config.modalities or ModelModalities()
            remaining = getattr(
                settings, "BLOOMERP_AGENT_UPLOAD_MAX_BYTES", 20 * 1024 * 1024
            )
            prompt: list[str | BinaryContent] = [input_text] if input_text else []
            for file in files:
                path = file if isinstance(file, (str, PathLike)) else None
                name = path if path is not None else getattr(file, "name", None)
                media_type = (
                    (getattr(file, "content_type", None) or "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if not media_type or media_type == "application/octet-stream":
                    media_type = (
                        mimetypes.guess_type(name)[0]
                        if isinstance(name, (str, PathLike))
                        else None
                    )
                if (
                    not media_type
                    or not modalities.accepts_attachment(media_type)
                    or not supports_attachment(model, media_type)
                ):
                    raise ValidationError(
                        _("This AI agent cannot accept %(type)s files.")
                        % {
                            "type": media_type or _("unknown"),
                        }
                    )
                if isinstance(file, (str, PathLike)):
                    with open(file, "rb") as source:
                        data = source.read(remaining + 1)
                else:
                    position = file.tell()
                    try:
                        file.seek(0)
                        data = file.read(remaining + 1)
                    finally:
                        file.seek(position)
                if not isinstance(data, bytes) or not data:
                    raise ValidationError(_("Pass a non-empty binary file."))
                if len(data) > remaining:
                    raise ValidationError(
                        _("The files exceed the agent attachment size limit.")
                    )
                prompt.append(BinaryContent(data=data, media_type=media_type))
                remaining -= len(data)
            return prompt

        async def run_prompt() -> str | OutputT:
            """Run the prompt with a scoped HTTP client and the configured budgets."""
            timeout = config.request_timeout_seconds
            async with (
                asyncio.timeout(request.budgets.max_duration_seconds),
                httpx.AsyncClient(timeout=timeout) as client,
            ):
                model = create_model(request, credentials, client)
                prompt = (
                    await sync_to_async(build_file_prompt)(model)
                    if files
                    else input_text
                )
                agent: Agent[None, str | OutputT] = Agent(
                    model,
                    instructions=config.instructions,
                    output_type=str if output_schema is None else output_schema,
                    model_settings=cast(
                        ModelSettings, {**config.parameters, "timeout": timeout}
                    ),
                    instrument=False,
                )
                result = await agent.run(
                    prompt,
                    usage_limits=UsageLimits(
                        total_tokens_limit=request.budgets.max_tokens,
                    ),
                )
                return result.output

        try:
            return async_to_sync(run_prompt)()
        except UnexpectedModelBehavior as error:
            if output_schema is None:
                raise
            raise InvalidAgentOutput(str(error)) from error
