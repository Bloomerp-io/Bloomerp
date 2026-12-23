"""Portable declarations for Django app models and their ordered fields."""

from collections.abc import Iterator
from difflib import get_close_matches
from functools import cache
from graphlib import CycleError, TopologicalSorter
from inspect import Parameter, signature
from keyword import iskeyword
from pathlib import Path
from string import Formatter
from typing import Any, Self

from django.apps import AppConfig
from django.core.exceptions import ValidationError
from django.db.models import Field as DjangoField
from django.db.models import ForeignKey, Model
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ImportString,
    JsonValue,
    model_validator,
)

from bloomerp.field_types.construction import (
    ON_DELETE_FIELD_OPTION,
    construction_value_reference,
)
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
    """Declare a model by class name within the app that loads this declaration.

    Set `meta: {abstract: true}` on a shared base and `extends: BaseName` on
    each child. Django copies inherited fields without creating a parent table.
    Redefining a field replaces its full declaration. Each model supplies its
    own Meta options and BloomERP configuration.

    Use `mixins: [mixins.NormalizeCode, mixins.CheckCode]` to add Python
    behavior. Paths are relative to the owning app. Mixins precede the YAML
    base in declaration order. Use super() to continue the method chain.
    Mixin modules load before the app exports its generated model classes.
    """

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    name: str = Field(min_length=1, description="Django model class name.")
    extends: str | None = Field(
        default=None, min_length=1, description="Name of an abstract YAML model in the same app."
    )
    mixins: list[ImportString[type]] = Field(
        default_factory=list,
        description="Ordered app-relative paths to Python mixins or abstract Django models.",
    )
    string_representation: str | None = None
    fields: dict[str, BloomerpSerializedField]
    meta: dict[str, JsonValue] = Field(default_factory=dict, description="Django Meta options.")
    bloomerp_config: dict[str, JsonValue] | None = Field(
        default=None, description="Optional Bloomerp model configuration as portable data."
    )

    @model_validator(mode="after")
    def preflight(self) -> Self:
        """Check mixins, field names and constructor options before Django registers a model."""
        for index, mixin in enumerate(self.mixins):
            if mixin in self.mixins[:index]:
                raise ValueError(f"{self.name}: duplicate mixin {mixin.__name__}")
            if issubclass(mixin, Model) and (mixin is Model or not mixin._meta.abstract):
                raise ValueError(f"{self.name}: Django mixin {mixin.__name__} must be abstract")
        for name, field in self.fields.items():
            try:
                if not name.isidentifier() or iskeyword(name):
                    raise ValueError(f"Invalid field name {name!r}")
                field.constructor()
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{self.name}.{name}: {exc}") from exc
        return self

    def build_model(self, app: AppConfig, *, base: type[Model] | None = None) -> type[Model]:
        """Build a Django class, letting Django copy abstract fields and handle overrides."""
        from bloomerp.models import BloomerpModel
        from bloomerp.models.definition import BloomerpModelConfig

        if self.extends and (base is None or base.__name__ != self.extends or not base._meta.abstract):
            raise ValueError(f"{self.name} requires abstract base {self.extends!r}")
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
        return type(self.name, (*self.mixins, base or BloomerpModel), attrs)


class BloomerpModelIO(BaseAppIO[BloomerpSerializedModel]):
    """Load Django classes from validated declarations in the app's models directory."""

    directory_option = "models_dir"
    model = BloomerpSerializedModel

    @staticmethod
    def prepare_data(app: AppConfig, data: dict[str, Any]) -> dict[str, Any]:
        """Qualify local mixin references before schema validation imports their classes."""
        mixins = data.get("mixins")
        if not isinstance(mixins, list):
            return data
        paths = []
        for path in mixins:
            if not isinstance(path, str) or "." not in path or not all(
                part.isidentifier() for part in path.split(".")
            ):
                raise ValueError(f"Expected a dotted mixin path such as mixins.ExampleMixin, got {path!r}")
            paths.append(path if path.startswith(f"{app.name}.") else f"{app.name}.{path}")
        return {**data, "mixins": paths}

    @staticmethod
    def identity(declaration: BloomerpSerializedModel) -> str:
        """Match Django's case-insensitive model identity within an app."""
        return declaration.name.lower()

    @classmethod
    def iter_declarations(cls, app: AppConfig) -> Iterator[tuple[Path, BloomerpSerializedModel]]:
        """Validate all same-app inheritance links before yielding bases ahead of children."""
        declarations = {model.name: (path, model) for path, model in super().iter_declarations(app)}
        dependencies = TopologicalSorter[str]()
        for name, (path, model) in declarations.items():
            if model.extends is None:
                dependencies.add(name)
                continue
            parent = declarations.get(model.extends)
            if parent is None:
                raise ValueError(f"{path}: {name} extends unknown model {model.extends!r} in {app.label}")
            if parent[1].meta.get("abstract") is not True:
                raise ValueError(f"{path}: {name} requires meta.abstract: true on {model.extends} ({parent[0]})")
            dependencies.add(name, model.extends)
        try:
            for name in dependencies.static_order():
                yield declarations[name]
        except CycleError as exc:
            cycle = exc.args[1]
            raise ValueError(f"{declarations[cycle[0]][0]}: circular model inheritance: {' -> '.join(cycle)}") from exc

    @classmethod
    def load_app_models(cls, app: AppConfig) -> dict[str, type[Model]]:
        """Create the owning app's declared models for export from its models module."""
        declarations = list(cls.iter_declarations(app))
        namespace = vars(app.models_module) if app.models_module is not None else {}
        previous = namespace.get("_bloomerp_yaml_models", {})
        result = {}
        for path, model in declarations:
            existing = app.models.get(cls.identity(model))
            cached = previous.get(model.name)
            if cached is not None and (
                cached is existing
                or (existing is None and cached._meta.abstract and namespace.get(model.name) is cached)
            ):
                # Django retains imported models when rebuilding the installed-app registry.
                result[model.name] = cached
            elif existing is not None or model.name in namespace:
                raise ValueError(f"{path}: {app.label}.{model.name} conflicts with an existing Python model or export")

        for path, model in declarations:
            if model.name not in result:
                with cls.file_errors(path):
                    base = result[model.extends] if model.extends else None
                    result[model.name] = model.build_model(app, base=base)
        return result
