"""Field type definitions, factories, and the extensible registry."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import ValidationError
from django.db import models
from django.template import engines
from pydantic import ConfigDict, Field

from bloomerp.field_types.construction import (
    FieldConstructionOption,
    construction_value_reference,
)
from bloomerp.field_types.display_options import FieldDisplayOption
from bloomerp.lookups.definition import Lookup
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition

if TYPE_CHECKING:
    from bloomerp.models import ApplicationField
else:
    # ApplicationField imports the field registry during Django model setup.
    ApplicationField = Any


@dataclass(frozen=True, kw_only=True)
class FieldContext:
    application_field: ApplicationField | None = None
    attrs: Mapping[str, Any] = field(default_factory=dict)
    layout_config: Mapping[str, Any] = field(default_factory=dict)
    form_field: forms.Field | None = None


WidgetFactory = Callable[[FieldContext], forms.Widget]

FormFactory = Callable[[FieldContext, forms.Field | None], forms.Field | None]

ValueRenderer = Callable[["ApplicationField", models.Model], Any]

BatchValueLoader = Callable[[Sequence[models.Model], Sequence["ApplicationField"]], None]


@dataclass(frozen=True, kw_only=True)
class FieldConstruction:
    """Configuration for constructing model fields and schema-backed inputs."""

    defaults: Mapping[str, Any] = field(default_factory=dict)
    options: tuple[FieldConstructionOption, ...] = ()

    def __post_init__(self) -> None:
        """Freeze constructor options in their declared order."""
        object.__setattr__(self, "options", tuple(self.options))

    def get_defaults(self) -> dict[str, Any]:
        """Combine per-option defaults with field-specific constructor defaults."""
        return {
            **{option.id: option.default_value for option in self.options if option.default_value is not None},
            **self.defaults,
        }

    def resolve_settings(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        """Validate saved settings and return only declared constructor arguments."""
        defaults = self.get_defaults()
        options = {option.id: option for option in self.options}
        resolved = dict(defaults)
        for key, value in settings.items():
            option = options.get(key)
            if option is None:
                if key not in self.defaults or value != construction_value_reference(defaults[key]):
                    raise ValidationError(f"Unknown or fixed setting: {key}.")
                continue
            default = defaults.get(key)
            if callable(default) and value == construction_value_reference(default):
                continue
            resolved[key] = option.resolve(value)

        for option in self.options:
            value = resolved.get(option.id)
            if option.required and value in (None, "", []):
                raise ValidationError(f"{option.label} is required.")
            if value and any(resolved.get(other) for other in option.mutually_exclusive_with):
                raise ValidationError(f"{option.label} conflicts with another setting.")
            if option.id not in settings and option.id in resolved and not callable(value):
                resolved[option.id] = option.resolve(value)
        return resolved

    def build_form_field(
        self, model_field_cls: type[models.Field] | None, settings: Mapping[str, Any],
    ) -> forms.Field | None:
        """Build Django's default form field from the validated constructor settings."""
        kwargs = self.resolve_settings(settings)
        if model_field_cls is None:
            return None
        return model_field_cls(**kwargs).formfield()


def _render_field_value(application_field: ApplicationField, instance: models.Model) -> Any:
    """Read the model field value for display without a custom renderer."""
    return getattr(instance, application_field.field, None)


class FieldTypeDefinition(RegistryDefinition):
    """Connect a Django field class to its Bloomerp editors, renderers, and lookups.

    Use a stable definition ID in application field metadata. A symbolic
    lookup alias lets Python code retrieve the same registered definition.

    <!--START_BLOOMERP_EXAMPLE title="Register a field for warehouse codes" kind="extension"-->
    Create a distinct Django field subclass so Bloomerp can resolve the field
    type by class.

    ```python
    from django.db import models

    from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY, FieldTypeDefinition
    from bloomerp.lookups.builtins import EQUALS


    class WarehouseCodeField(models.CharField):
        '''Store a warehouse code as short text.'''


    warehouse_code = FieldTypeDefinition(
        id="ExampleWarehouseCode",
        label="Warehouse code",
        description="A short warehouse reference.",
        model_field_cls=WarehouseCodeField,
        lookups=(EQUALS,),
    )
    FIELD_TYPE_REGISTRY.register("EXAMPLE_WAREHOUSE_CODE", warehouse_code)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Expose constructor defaults in the model builder" kind="extension"-->
    The model builder can apply the field constructor arguments when it
    creates the field.

    ```python
    from django.db import models

    from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY, FieldConstruction, FieldTypeDefinition


    class AssetLabelField(models.CharField):
        '''Store an asset label as short text.'''


    asset_label = FieldTypeDefinition(
        id="ExampleAssetLabel",
        label="Asset label",
        model_field_cls=AssetLabelField,
        construction=FieldConstruction(defaults={"max_length": 40}),
    )
    FIELD_TYPE_REGISTRY.register("EXAMPLE_ASSET_LABEL", asset_label)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="Stable field type ID stored in application field metadata.")
    label: str = Field(description="Display name of the field type.")
    description: str | None = Field(default=None, description="Summary of the values this field type represents.")
    icon: str = Field(default="fa-solid fa-table-columns", description="Icon used in the field picker.")
    model_field_cls: type[models.Field] | None = Field(
        default=None, description="Django field class associated with this type."
    )
    construction: FieldConstruction | None = Field(
        default=None, description="Constructor defaults and options used by the model builder."
    )
    batch_value_loader: BatchValueLoader | None = Field(
        default=None, description="Callback that preloads field values for a group of records."
    )
    widget_factory: WidgetFactory | None = Field(default=None, description="Callback that builds the field's editor widget.")
    form_factory: FormFactory | None = Field(
        default=None, description="Callback that builds or updates the Django form field."
    )
    render_value: ValueRenderer = Field(default=_render_field_value, description="Callback that formats a value for display.")

    lookups: tuple[Lookup, ...] = Field(default=(), description="Filter operators enabled for this field type.")
    display_options: (
        Callable[["ApplicationField"], tuple[FieldDisplayOption, ...]] | None
    ) = Field(default=None, description="Callback that lists display options for an application field.")
    
    
    def resolved_render_value(
        self, application_field: ApplicationField, instance: models.Model,
    ) -> Any:
        """Return configured field markup or the registered renderer's fallback."""
        value, _ = self.resolved_render_value_with_source(application_field, instance)
        return value

    def resolved_render_value_with_source(
        self, application_field: ApplicationField, instance: models.Model,
    ) -> tuple[Any, bool]:
        """Return the value and whether a trusted advanced template rendered it.

        The source flag reflects successful rendering, including empty output,
        not merely configured template presence. Ordinary field values retain
        Django autoescaping; failed overrides use the legacy renderer. Templates
        receive the raw field value and the owning model instance as ``object``.
        """
        template_source = application_field.advanced_rendering
        if template_source and template_source.strip():
            try:
                value = engines["django"].from_string(template_source).render(
                    {
                        "value": getattr(instance, application_field.field, None),
                        "object": instance,
                    }
                )
                return value, True
            except Exception:  # noqa: BLE001 - presentation failures use the normal renderer.
                # Invalid legacy templates and data-dependent template failures
                # must not break an otherwise renderable field.
                pass
        return self.render_value(application_field, instance), False

    @property
    def allow_in_model(self) -> bool:
        """Whether this type supplies a Django field class for model declarations.

        True means ``model_field_cls`` can be used to declare a field on a
        Django model, given the required constructor arguments. False means
        this definition has no model field class, as with properties and
        reverse relations. Construction metadata is optional and does not
        determine this capability.

        This does not indicate whether a particular field is editable, belongs
        in ModelForm.Meta.fields, or is offered by the model builder. Those
        decisions depend on the actual model field and the consuming feature.
        A type without a model field class can still provide an editable
        virtual form field through its form_factory.
        """
        return self.model_field_cls is not None

    def get_display_options(
        self, application_field: "ApplicationField"
    ) -> tuple[FieldDisplayOption, ...]:
        """Resolve settings against the current application field metadata."""
        if self.display_options is None:
            return ()
        return tuple(self.display_options(application_field))

    def get_lookup_by_id(self, lookup_id: str) -> Lookup | None:
        """Return the field's lookup with the requested ID, if configured."""
        for lookup in self.lookups:
            if lookup.id == lookup_id:
                return lookup
        return None

    def __post_init__(self) -> None:
        """Freeze lookup sequences without evaluating field-dependent factories."""
        object.__setattr__(self, "lookups", tuple(self.lookups))


class FieldTypeRegistry(BaseRegistry[FieldTypeDefinition]):
    """Register field definitions and resolve them for model fields.

    The symbolic alias supports Python lookups. The definition ID is used in
    saved field metadata. Resolve a definition by ID or Django field class.
    """

    def _ensure_loaded(self) -> None:
        # Raw-module imports and public-package imports must behave identically.
        # Independently constructed registries remain empty until registered into.
        if self is globals().get("FIELD_TYPE_REGISTRY") and not _builtins_loading:
            load_builtin_field_types()

    def __getattr__(self, key: str) -> FieldTypeDefinition:
        self._ensure_loaded()
        return super().__getattr__(key)

    def get(self, key: str) -> FieldTypeDefinition | None:
        self._ensure_loaded()
        return super().get(key)

    def values(self) -> list[FieldTypeDefinition]:
        self._ensure_loaded()
        return super().values()

    def _register(self, key: str, obj: FieldTypeDefinition) -> None:
        """Reject duplicate stable IDs while retaining the supplied lookup alias."""
        if isinstance(obj, FieldTypeDefinition) and any(
            item.id == obj.id for item in self.values()
        ):
            raise ValueError(f"Field type ID {obj.id!r} is already registered")
        super()._register(key, obj)

    def from_id(self, field_id: str) -> FieldTypeDefinition:
        for definition in self.values():
            if definition.id == field_id:
                return definition
        raise ValueError(f"Unknown field type: {field_id}")

    def resolve(self, field_id: str, model_field=None) -> FieldTypeDefinition:
        """Preserve declared variants while recognizing specific Django subclasses."""
        try:
            declared = self.from_id(field_id)
        except ValueError:
            declared = None

        # Walk from the actual class toward its bases, matching legacy resolution.
        inferred = None
        if model_field is not None:
            for candidate in type(model_field).__mro__:
                inferred = next(
                    (
                        item
                        for item in self.values()
                        if item.model_field_cls is candidate
                    ),
                    None,
                )
                if inferred is not None:
                    break

            # A specific model class overrides a stale generic declaration.
            if (
                inferred is not None
                and inferred.model_field_cls is type(model_field)
                and (
                    declared is None
                    or declared.model_field_cls is not type(model_field)
                )
            ):
                return inferred

        # Preserve intentional variants sharing a Django class, such as ChoiceField.
        if declared is not None:
            return declared
        if inferred is not None:
            return inferred
        raise ValueError(f"Unknown field type: {field_id}")

    def get_from_model_field_cls(self, model_field_cls) -> FieldTypeDefinition | None:
        """Find the most specific registered class, or allow the caller to fall back."""
        for candidate in model_field_cls.__mro__:
            for definition in self.values():
                if definition.model_field_cls is candidate:
                    return definition
        return None

    def choices(self) -> list[tuple[str, str]]:
        return [(definition.id, definition.label) for definition in self.values()]

    def items(self) -> list[tuple[str, FieldTypeDefinition]]:
        """Return symbolic keys and definitions in registration order."""
        self._ensure_loaded()
        return super().items()

    def template_context(
        self, field_type: FieldTypeDefinition | str | None
    ) -> dict[str, bool]:
        """Preserve the template flags previously derived from enum member names."""
        field_id = (
            field_type.id if isinstance(field_type, FieldTypeDefinition) else field_type
        )
        return {
            key.lower(): definition.id == field_id for key, definition in self.items()
        }


FIELD_TYPE_REGISTRY = FieldTypeRegistry(FieldTypeDefinition)


_builtins_loaded = False
_builtins_loading = False


def load_builtin_field_types() -> FieldTypeRegistry:
    """Populate the global registry once; legacy enum consumers stay independent."""
    global _builtins_loaded, _builtins_loading
    if not _builtins_loaded and not _builtins_loading:
        from bloomerp.field_types.builtins import register_builtin_field_types

        _builtins_loading = True
        original = FIELD_TYPE_REGISTRY._registry.copy()
        try:
            register_builtin_field_types(FIELD_TYPE_REGISTRY)
            _builtins_loaded = True
        except Exception:
            # A failed import must not leave a partially registered catalog.
            FIELD_TYPE_REGISTRY._registry = original
            raise
        finally:
            _builtins_loading = False
    return FIELD_TYPE_REGISTRY


def field_type_choices() -> list[tuple[str, str]]:
    """Resolve choices lazily, after Django models and extension apps are loaded."""
    return load_builtin_field_types().choices()
