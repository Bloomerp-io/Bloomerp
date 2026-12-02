"""
<!---BLOOMERP_DOCS-->
Configuration settings for a Bloomerp project.


<!---BLOOMERP_DOCS-->
"""


import os
import sys
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec
from typing import Literal, Optional
from urllib.parse import urlsplit

from django.apps import AppConfig
from django.conf import settings
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class BloomerpAppConfig(AppConfig):
    """Discover Python models first, then export the consuming app's declared YAML models."""

    # Django also inspects imported AppConfig classes when selecting an app's config.
    default = False

    def __init_subclass__(cls) -> None:
        """Make concrete configs eligible for Django discovery unless they explicitly opt out."""
        super().__init_subclass__()
        if "default" not in cls.__dict__:
            cls.default = True

    def import_models(self) -> None:
        """Populate Django's registry and models module during the model-import phase."""
        super().import_models()
        from bloomerp.app_io.models import BloomerpModelIO

        module_name = f"{self.name}.models"
        if self.models_module is None:
            self.models_module = sys.modules.get(module_name)
        declared = BloomerpModelIO.load_app_models(self)
        if not declared:
            return

        if self.models_module is None:
            # A manifest can point to YAML outside models/ in an otherwise Python-free app.
            self.models_module = module_from_spec(ModuleSpec(module_name, loader=None))
            sys.modules[module_name] = self.models_module
            setattr(self.module, "models", self.models_module)

        namespace = vars(self.models_module)
        namespace.update(declared)
        namespace["_bloomerp_yaml_models"] = declared
        if "__all__" in namespace:
            namespace["__all__"] = list(dict.fromkeys([*namespace["__all__"], *declared]))


class SocialProviderSettings(BaseModel):
    provider: str
    enabled: bool = True
    client_id: str | None = None
    client_secret: str | None = None
    allow_login: bool = True
    allow_signup: bool = True
    scopes: list[str] = Field(default_factory=list)
    label: str | None = None


class InteractiveAuthSettings(BaseModel):
    enabled: bool = True
    login_identifier: Literal["username", "email"] = "username"
    signup_enabled: bool = False
    password_reset_enabled: bool = True
    email_verification: Literal["none", "optional", "required"] = "none"
    use_allauth: bool = False
    social_providers: list[SocialProviderSettings] = Field(default_factory=list)
    allow_non_staff_bloomerp_access: bool = False


class SessionAuthSettings(BaseModel):
    enabled: bool = True
    login_identifier: Literal["username", "email", "custom"] = "username"
    custom_identifier_field: str | None = None
    user_fields: list[str] = Field(
        default_factory=lambda: ["id", "username", "email", "first_name", "last_name"]
    )

    def get_identifier_field_name(self) -> str:
        if self.login_identifier == "custom":
            return str(self.custom_identifier_field or "identifier")
        return self.login_identifier


class BearerAuthSettings(BaseModel):
    enabled: bool = False


class ApiKeyAuthSettings(BaseModel):
    enabled: bool = False
    header_name: str = "X-API-Key"


class OAuthSettings(BaseModel):
    """Enable Bloomerp's optional OAuth authorization provider."""

    enabled: bool = False


class AuthorizationAuthSettings(BaseModel):
    enabled: bool = False


class CustomAuthSettings(BaseModel):
    enabled: bool = False
    name: str = "custom"


class BloomerpAuthSettings(BaseModel):
    interactive: InteractiveAuthSettings = Field(default_factory=InteractiveAuthSettings)
    session: SessionAuthSettings = Field(default_factory=SessionAuthSettings)
    bearer: BearerAuthSettings = Field(default_factory=BearerAuthSettings)
    api_key: ApiKeyAuthSettings = Field(default_factory=ApiKeyAuthSettings)
    oauth: OAuthSettings = Field(default_factory=OAuthSettings)
    authorization: AuthorizationAuthSettings = Field(default_factory=AuthorizationAuthSettings)
    custom: CustomAuthSettings = Field(default_factory=CustomAuthSettings)

    def enabled_strategy_types(self) -> list[str]:
        strategies: list[tuple[str, bool]] = [
            ("session", self.session.enabled),
            ("bearer", self.bearer.enabled),
            ("apiKey", self.api_key.enabled),
            ("authorization", self.authorization.enabled),
            ("custom", self.custom.enabled),
        ]
        return [strategy_type for strategy_type, enabled in strategies if enabled]

    def is_strategy_enabled(self, strategy_type: str) -> bool:
        return strategy_type in self.enabled_strategy_types()


class BloomerpI18nLLMSettings(BaseModel):
    """Provider-agnostic machine translation settings.

    The implementation uses LangChain's ``init_chat_model`` entry point, so the
    configured provider integration can be installed by the consuming project.
    """

    model: str = "gpt-6-luna"
    provider: str | None = "openai"
    temperature: float | None = None
    batch_size: int = Field(default=30, ge=1, le=100)


class BloomerpAppI18nSettings(BaseModel):
    """Internationalization metadata owned by an installed Django app."""

    source_language: str


class BloomerpI18nSettings(BaseModel):
    """Extraction, translation and compilation settings for installed apps."""

    source_language: str = "en"
    languages: list[str] = Field(default_factory=list)
    app_source_languages: dict[str, str] = Field(default_factory=dict)
    apps: Literal["auto"] | list[str] = "auto"
    exclude_apps: list[str] = Field(default_factory=list)
    frontend_globs: list[str] = Field(
        default_factory=lambda: ["static_src/ts/**/*.ts", "static_src/ts/**/*.tsx"]
    )
    mark_machine_translations_fuzzy: bool = True
    llm: BloomerpI18nLLMSettings = Field(default_factory=BloomerpI18nLLMSettings)


class BloomerpAgentSettings(BaseModel):
    """Configure instance-wide execution operations; model records own provider settings."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mcp_origin: str = "http://localhost"
    lease_seconds: int = Field(default=60, ge=10)
    history_limit: int = Field(default=100, ge=1, le=1000)


class ConferencingSettings(BaseModel):
    """Configure the instance's LiveKit service independently of its host placement."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    enabled: bool = False
    api_url: str = ""
    public_url: str = ""
    api_key: str = Field(default="", repr=False, exclude=True)
    api_secret: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    max_participants: int = Field(default=32, ge=2, le=500)
    join_token_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    api_timeout_seconds: int = Field(default=10, ge=1, le=60)

    @model_validator(mode="after")
    def validate_connection(self) -> "ConferencingSettings":
        """Reject incomplete enabled configurations and invalid endpoint URLs."""
        for name, schemes in (
            ("api_url", {"http", "https"}),
            ("public_url", {"ws", "wss"}),
        ):
            value = getattr(self, name)
            if not value and not self.enabled:
                continue
            parsed = urlsplit(value)
            if (
                parsed.scheme not in schemes
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    f"{name} must be an absolute endpoint URL without credentials, "
                    "query or fragment."
                )
        if self.enabled and (
            not self.api_key.strip() or not self.api_secret.get_secret_value().strip()
        ):
            raise ValueError("Enabled conferencing requires a LiveKit API key and secret.")
        return self


class BloomerpConfig(BaseModel):
    """
    Configuration class to be set on the settings. This contains all the necessary configurable settings for bloomerp.

    Settings are:
    - **auto_generate_api_endpoints** : whether to automatically generate API endpoints for all models. If True, API endpoints will be generated for all models in the application. If False, no API endpoints will be generated. If None, API endpoints will be generated for all models that do not have a custom API endpoint defined. Note that this can be overridden on a per model basis by setting the `auto_generate_api_endpoint` attribute on the model's configuration.
    - **vite_dev_server_url**: the URL of the Vite development server. This is used for hot module replacement (HMR) during development. The default value is 'http://localhost:5173'. This setting is only used if BLOOMERP_VITE_DEV_SERVER_URL is not set in the settings.

    Usage (in settings.py)
    ```python
    from bloomerp.config.definition import BloomerpConfig

    bloomerp_config = BloomerpConfig(
        ...
    )
    ```
    """

    auto_generate_api_endpoints : bool = True
    
    require_staff_for_access: bool = True

    vite_dev_server_url : Optional[str] = 'http://localhost:5173'

    auth: BloomerpAuthSettings = Field(default_factory=BloomerpAuthSettings)

    i18n: BloomerpI18nSettings = Field(default_factory=BloomerpI18nSettings)

    conferencing: ConferencingSettings = Field(default_factory=ConferencingSettings)

    email_secret_key: Optional[str] = Field(
        default_factory=lambda: SecretStr(os.getenv("BLOOMERP_EMAIL_SECRET_KEY") if os.getenv("BLOOMERP_EMAIL_SECRET_KEY") else None),
        exclude=True,
        repr=False
    )
    
    bloomai_settings: BloomerpAgentSettings | None = Field(
        default_factory=BloomerpAgentSettings
    )


def get_bloomerp_config() -> BloomerpConfig:
    """Returns the bloomerp config

    Returns:
        BloomerpConfig: the bloomerp config
    """
    config = getattr(settings, "BLOOMERP_CONFIG", None)
    if isinstance(config, BloomerpConfig):
        return config
    return BloomerpConfig()
