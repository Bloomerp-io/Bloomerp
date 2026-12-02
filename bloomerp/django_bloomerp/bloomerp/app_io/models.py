"""Portable declarations for Django app models and their ordered fields."""

from difflib import get_close_matches
from functools import cache
from inspect import Parameter, signature
from keyword import iskeyword
from string import Formatter
from typing import Any, Self

from django.apps import AppConfig
from django.core.exceptions import ValidationError
from django.db.models import Field as DjangoField, ForeignKey, Model
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from bloomerp.field_types.construction import ON_DELETE_FIELD_OPTION, construction_value_reference
from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY

from .base import BaseAppIO

CallableStr = str


class BloomerpSerializedField(BaseModel):
    """Declare a field by its symbolic registry key and flat Django constructor kwargs."""

    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False)
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)
    type: str

    def constructor(self) -> tuple[type[DjangoField], dict[str, Any]]:
        """Validate portable options and return the constructor without instantiating it."""
        definition = FIELD_TYPE_REGISTRY.get(self.type)
        if definition is None or self.type != self.type.upper():
            raise ValueError(f"Unknown symbolic field type {self.type!r}")
        field_class = definition.model_field_cls
        if field_class is None:
            raise ValueError(f"{self.type} cannot declare a Django model field")

        construction = definition.construction
        options = dict(construction.defaults) if construction else {}
        metadata = {item.id: item for item in construction.options} if construction else {}
        accepted = constructor_keywords(field_class) | options.keys() | metadata.keys()
        for key, value in self.__pydantic_extra__.items():
            if key not in accepted:
                matches = get_close_matches(key, accepted, n=1)
                hint = f"; did you mean {matches[0]!r}?" if matches else ""
                raise ValueError(f"Unknown {self.type} option {key!r}{hint}")
            option = metadata.get(key)
            if key == "on_delete" and option is None and issubclass(field_class, ForeignKey):
                option = ON_DELETE_FIELD_OPTION
            if key == "name":
                raise ValueError("The fields mapping supplies the Django field name")
            default = options.get(key)
            if callable(default) and value == construction_value_reference(default):
                continue
            if option and option.primitive_input_type == "model":
                if not isinstance(value, str) or not value:
                    raise ValueError(f"{key} requires a model name or app.Model label")
            elif option and not (key == "help_text" and value is None):
                try:
                    value = option.resolve(value)
                except ValidationError as exc:
                    raise ValueError(f"Invalid {key}: {', '.join(exc.messages)}") from exc
            options[key] = value

        for key, option in metadata.items():
            value = options.get(key)
            if option.required and value in (None, "", []):
                raise ValueError(f"Missing required {self.type} option {key!r}")
            if value and any(options.get(other) for other in option.mutually_exclusive_with):
                raise ValueError(f"{key} conflicts with {option.mutually_exclusive_with}")
        # Bind the actual entry-point signature. Ancestors may receive arguments
        # supplied internally by the subclass (e.g. UserField supplies 'to').
        signature(field_class).bind(**options)
        return field_class, options


@cache
def constructor_keywords(field_class: type[DjangoField]) -> frozenset[str]:
    """Collect named kwargs down the MRO while each constructor accepts forwarding."""
    names: set[str] = set()
    for base in field_class.__mro__:
        initializer = base.__dict__.get("__init__")
        if initializer is None:
            continue
        parameters = list(signature(initializer).parameters.values())[1:]
        names.update(p.name for p in parameters if p.kind in (
            Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY
        ))
        if not any(p.kind == Parameter.VAR_KEYWORD for p in parameters):
            break
    return frozenset(names)


class BloomerpSerializedModel(BaseModel):
    """Declare a model by class name within the app that loads this declaration."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    name: str = Field(min_length=1, description="Django model class name.")
    string_representation: str | None = None
    fields: dict[str, BloomerpSerializedField]
    meta: dict[str, JsonValue] = Field(default_factory=dict, description="Django Meta options.")
    bloomerp_config: dict[str, JsonValue] | None = Field(
        default=None, description="Optional Bloomerp model configuration as portable data."
    )

    @model_validator(mode="after")
    def preflight(self) -> Self:
        """Check field names and constructor options before Django registers a model."""
        for name, field in self.fields.items():
            try:
                if not name.isidentifier() or iskeyword(name):
                    raise ValueError(f"Invalid field name {name!r}")
                field.constructor()
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{self.name}.{name}: {exc}") from exc
        return self

    def build_model(self, app: AppConfig) -> type[Model]:
        """Build a concrete Bloomerp model, leaving string relation targets for Django."""
        from bloomerp.models import BloomerpModel
        from bloomerp.models.definition import BloomerpModelConfig

        meta = dict(self.meta)
        if "app_label" in meta:
            raise ValueError("The owning app supplies Meta.app_label")
        attrs: dict[str, Any] = {
            "__module__": f"{app.name}.models",
            "Meta": type("Meta", (), {**meta, "app_label": app.label}),
            "bloomerp_config": BloomerpModelConfig.model_validate(self.bloomerp_config or {}),
        }
        for name, field in self.fields.items():
            try:
                constructor, options = field.constructor()
                attrs[name] = constructor(**options)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{self.name}.{name}: {exc}") from exc

        template = self.string_representation
        if template:
            names = {name for _, name, _, _ in Formatter().parse(template) if name is not None}

            def __str__(self: Model) -> str:
                """Format only the model attributes used by the declaration."""
                return template.format(**{name: getattr(self, name) for name in names})

            attrs["__str__"] = __str__
        return type(self.name, (BloomerpModel,), attrs)


class BloomerpModelIO(BaseAppIO[BloomerpSerializedModel]):
    """Load Django classes from validated declarations in the app's models directory."""

    directory_option = "models_dir"
    model = BloomerpSerializedModel

    @staticmethod
    def identity(declaration: BloomerpSerializedModel) -> str:
        """Match Django's case-insensitive model identity within an app."""
        return declaration.name.lower()

    @classmethod
    def load_app_models(cls, app: AppConfig) -> dict[str, type[Model]]:
        """Create the owning app's declared models for export from its models module."""
        declarations = list(cls.iter_declarations(app))
        namespace = vars(app.models_module) if app.models_module is not None else {}
        previous = namespace.get("_bloomerp_yaml_models", {})
        result = {}
        for path, model in declarations:
            existing = app.models.get(cls.identity(model))
            if existing is not None and previous.get(model.name) is existing:
                # Django retains imported models when rebuilding the installed-app registry.
                result[model.name] = existing
            elif existing is not None or model.name in namespace:
                raise ValueError(f"{path}: {app.label}.{model.name} conflicts with an existing Python model or export")

        for path, model in declarations:
            if model.name not in result:
                with cls.file_errors(path):
                    result[model.name] = model.build_model(app)
        return result
