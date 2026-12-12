from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import models
from django.db.models import Q, QuerySet
from django.db.models.fields.reverse_related import ManyToManyRel
from django.forms.models import ModelChoiceField, ModelMultipleChoiceField

from bloomerp.field_types.builtins.display import (
    BEHAVIORS_DISPLAY_OPTION,
    get_related_model_field_choices,
    standard_display_options,
)
from bloomerp.field_types.construction import (
    BLANK_FIELD_OPTION,
    COMMON_RELATION_FIELD_OPTIONS,
    DB_INDEX_FIELD_OPTION,
    HELP_TEXT_FIELD_OPTION,
    NULL_FIELD_OPTION,
    ON_DELETE_FIELD_OPTION,
    RELATED_NAME_FIELD_OPTION,
    TO_FIELD_OPTION,
    UNIQUE_FIELD_OPTION,
    VERBOSE_NAME_FIELD_OPTION,
)
from bloomerp.field_types.display_options import LABEL_OPTION, FieldDisplayOption
from bloomerp.field_types.lookups import ONE_TO_MANY_LOOKUPS
from bloomerp.field_types.registry import (
    FieldConstruction,
    FieldContext,
    FieldTypeDefinition,
    FieldTypeRegistry,
)
from bloomerp.field_types.utils.file_values import render_object_files_value
from bloomerp.field_types.utils.form_field_factories import form
from bloomerp.field_types.utils.render_value_functions import (
    render_foreign_key_dataview_value,
    render_m2m_dataview_value,
)
from bloomerp.field_types.utils.widget_factories import (
    inline_widget,
    relation_widget,
    widget,
)
from bloomerp.form_fields.files_relation_field import FilesRelationField
from bloomerp.form_fields.mapping_field import MappingField
from bloomerp.form_fields.one_to_many_field import OneToManyField
from bloomerp.form_fields.ordered_multiple_choice_field import (
    OrderedMultipleChoiceField,
)
from bloomerp.form_fields.structured_value import StructuredFormValue
from bloomerp.lookups import builtins as lookups
from bloomerp.lookups.builtins.not_in import not_in_q_factory
from bloomerp.lookups.builtins.utils import list_value
from bloomerp.lookups.definition import BoundLookup, CompiledLookup, FilterFieldContext
from bloomerp.model_fields.one_to_one_user_field import OneToOneUserField
from bloomerp.model_fields.user_field import UserField
from bloomerp.widgets.foreign_field_widget import ForeignFieldWidget
from bloomerp.widgets.object_files_widget import ObjectFilesWidget

if TYPE_CHECKING:
    from bloomerp.models import ApplicationField

REL_VALUES_IN_LOOKUP = BoundLookup(
    lookups.VALUES_IN,
    form_factory=lambda context: ModelMultipleChoiceField(
        queryset=context.application_field.related_model.model_class().objects.all(),
        widget=ForeignFieldWidget(
            model = context.application_field.related_model.model_class(),
            attrs={
                "is_m2m" : True
            }
        )
    )    
)


class RelationExclusionWidget(ForeignFieldWidget):
    """Reuse the relation picker while restoring only viewable selection labels."""

    def get_context(self, name: str, value: Any, attrs: dict[str, Any] | None) -> dict[str, Any]:
        """Keep hydrated selected objects inside the request's related-row permissions."""
        from bloomerp.middleware import current_request
        from bloomerp.permissions.definition import BloomerpPermission
        from bloomerp.permissions.manager import UserPolicyManager

        related = self.get_related_model_class()
        requested = () if value is None else list_value(value)
        visible = []
        manager = UserPolicyManager(getattr(current_request(), "user", None))
        if related is not None and requested and manager.has_global_permission(related, BloomerpPermission.VIEW):
            queryset = manager.get_queryset(related, BloomerpPermission.VIEW)
            pks = []
            for item in requested:
                try:
                    pks.append(related._meta.pk.to_python(self._normalize_related_pk(item)))
                except (TypeError, ValueError, ValidationError):
                    continue
            visible = list(queryset.filter(pk__in=pks))
        return super().get_context(name, visible, attrs)


class RelationExclusionField(ModelMultipleChoiceField):
    """Validate selected relation IDs and return their primary keys."""

    def clean(self, value: Any) -> tuple[Any, ...]:
        """Accept JSON IDs or CSV shorthand and keep an empty selection optional."""
        if isinstance(value, str):
            value = list_value(value)
        return tuple(sorted(obj.pk for obj in super().clean(value)))


def relation_exclusion_form(context: FilterFieldContext) -> RelationExclusionField:
    """Supply the multi-select ForeignFieldWidget for a relation's negative lookup."""
    related_model = context.application_field.get_related_model() if context.application_field else None
    if related_model is None:
        raise ValidationError("This lookup requires a related model.")
    return RelationExclusionField(
        queryset=related_model._default_manager.all(),
        required=False,
        widget=RelationExclusionWidget(
            model=related_model,
            attrs={"class": "input", "is_m2m": True, "selection_only": True},
        ),
    )


def relation_exclusion_predicate(
    application_field: "ApplicationField", field_path: str, expression: str, value: Any,
) -> CompiledLookup:
    """Negate one membership predicate so a match excludes the whole parent."""
    model_field = application_field._get_model_field()
    if isinstance(model_field, models.ForeignKey) and not model_field.target_field.primary_key:
        # The picker always emits primary keys, not a ForeignKey's alternate target value.
        return CompiledLookup(predicate=~Q(**{f"{field_path}__pk__in": list_value(value)}))
    return not_in_q_factory(application_field, field_path, expression, value)


def relation_excludes_selected(actual: Any, expected: Any) -> bool:
    """Match the ORM lookup for Python draft values and per-record policy checks."""
    selected = {str(item) for item in list_value(expected) if item is not None}
    if not selected or actual is None:
        return True
    if isinstance(actual, models.Manager):
        actual = actual.all()
    for item in list_value(actual):
        key = item.get("id") if isinstance(item, dict) else getattr(item, "pk", item)
        if key is not None and str(key) in selected:
            return False
    return True


REL_NOT_IN_LOOKUP = BoundLookup(
    lookups.NOT_IN.model_copy(update={"sql_factory": None}),
    form_factory=relation_exclusion_form,
    q_factory=relation_exclusion_predicate,
    python_evaluator=relation_excludes_selected,
)


class SingleRelationChoiceField(ModelChoiceField):
    """Accept scalar relation values and the legacy singleton-list shape."""

    def to_python(self, value: Any) -> models.Model | None:
        if isinstance(value, (list, tuple)):
            if len(value) != 1:
                raise ValidationError("Enter a single value.", code="invalid_list")
            value = value[0]
        return super().to_python(value)


@dataclass
class ReverseManyToManyValue(StructuredFormValue):
    """Persist selected objects through a reverse many-to-many manager."""

    application_field: "ApplicationField"
    objects: QuerySet

    def save(self, parent: models.Model, *, user: Any = None) -> None:
        """Replace the objects linked to the parent through the reverse relation."""
        relation = self.application_field._get_model_field()
        getattr(parent, relation.get_accessor_name()).set(self.objects)

    def serialize(self) -> list[str]:
        """Return the selected primary keys in a JSON-compatible form."""
        return [str(pk) for pk in self.objects.values_list("pk", flat=True)]


class ReverseManyToManyField(ModelMultipleChoiceField):
    """Clean a reverse many-to-many selection into a persistable value."""

    def __init__(self, *, application_field: "ApplicationField", **kwargs: Any) -> None:
        """Store the application field used to resolve the reverse accessor."""
        self.application_field = application_field
        super().__init__(**kwargs)

    def clean(self, value: Any) -> ReverseManyToManyValue:
        """Validate selected objects and wrap them for deferred persistence."""
        return ReverseManyToManyValue(
            application_field=self.application_field,
            objects=super().clean(value),
        )


def many_to_many_form(
    context: FieldContext,
    default: forms.Field | None,
) -> forms.Field | None:
    """Supply a form field only when Django cannot build a reverse M2M field."""
    application_field = context.application_field
    if application_field is None:
        return default
    relation = application_field._get_model_field()
    if default is not None or not isinstance(relation, ManyToManyRel):
        return default
    return ReverseManyToManyField(
        application_field=application_field,
        queryset=application_field.get_related_model()._default_manager.all(),
        required=False,
    )


def relation_single_value_form(
    context: FilterFieldContext,
) -> SingleRelationChoiceField:
    """Build a scalar relation editor for equals and not-equals lookups."""
    related_model = context.application_field.related_model.model_class()
    return SingleRelationChoiceField(
        queryset=related_model._default_manager.all(),
        widget=ForeignFieldWidget(model=related_model),
    )


REL_EQUALS_LOOKUP = BoundLookup(
    lookups.EQUALS,
    form_factory=relation_single_value_form,
)

REL_NOT_EQUALS_LOOKUP = BoundLookup(
    lookups.NOT_EQUALS,
    form_factory=relation_single_value_form,
)


FOREIGN_KEY = FieldTypeDefinition(
    id="ForeignKey",
    description="Link a record to another model, such as an invoice to its customer.",
    icon="fa-solid fa-link",
    model_field_cls=models.ForeignKey,
    label="Foreign Key",
    lookups=(
        lookups.EQUALS,
        lookups.NOT_EQUALS,
        REL_VALUES_IN_LOOKUP,
        REL_NOT_IN_LOOKUP,
        lookups.FOREIGN_ADVANCED,
        lookups.IS_NULL,
    ),
    construction=FieldConstruction(
        defaults={"on_delete": models.CASCADE},
        options=(*COMMON_RELATION_FIELD_OPTIONS, ON_DELETE_FIELD_OPTION),
    ),
    widget_factory=relation_widget(),
    form_factory=form(forms.ModelChoiceField, virtual=False),
    render_value=render_foreign_key_dataview_value,
    display_options=standard_display_options,
)

ONE_TO_ONE_FIELD = FieldTypeDefinition(
    id="OneToOneField",
    description="Link a record to one unique record in another model.",
    icon="fa-solid fa-link",
    model_field_cls=models.OneToOneField,
    label="One To One Field",
    lookups=(lookups.IS_NULL, lookups.EQUALS, lookups.NOT_EQUALS, REL_VALUES_IN_LOOKUP, lookups.FOREIGN_ADVANCED),
    construction=FieldConstruction(
        defaults={"on_delete": models.CASCADE},
        options=(
            *COMMON_RELATION_FIELD_OPTIONS,
            ON_DELETE_FIELD_OPTION,
            UNIQUE_FIELD_OPTION,
        ),
    ),
    widget_factory=relation_widget(),
    render_value=render_foreign_key_dataview_value,
    display_options=standard_display_options,
)

MANY_TO_MANY_FIELD = FieldTypeDefinition(
    id="ManyToManyField",
    description="Link any number of records on either side, such as products with categories.",
    icon="fa-solid fa-share-nodes",
    model_field_cls=models.ManyToManyField,
    label="Many To Many Field",
    lookups=(
        REL_EQUALS_LOOKUP,
        REL_NOT_EQUALS_LOOKUP,
        lookups.IS_NULL,
        REL_VALUES_IN_LOOKUP,
        REL_NOT_IN_LOOKUP,
        lookups.FOREIGN_ADVANCED
    ),
    construction=FieldConstruction(
        defaults={},
        options=(
            TO_FIELD_OPTION,
            VERBOSE_NAME_FIELD_OPTION,
            BLANK_FIELD_OPTION,
            RELATED_NAME_FIELD_OPTION,
            HELP_TEXT_FIELD_OPTION,
        ),
    ),
    widget_factory=relation_widget(multiple=True),
    form_factory=many_to_many_form,
    render_value=render_m2m_dataview_value,
    display_options=standard_display_options,
)


def inline_fields_option(application_field: "ApplicationField") -> forms.Field:
    """Build the ordered editor from editable fields of the related model."""
    return OrderedMultipleChoiceField(**get_related_model_field_choices(application_field))


class InlineOrderingField(MappingField):
    """Preserve mapping priority through JSON storage as an ordered list of pairs."""

    def to_python(self, value: Any) -> list[list[str]]:
        """Validate the mapping while retaining order independently of JSON object keys."""
        return [[key, direction] for key, direction in super().to_python(value).items()]


def inline_ordering_option(application_field: "ApplicationField") -> forms.Field:
    """Offer viewable related columns without restricting saved ordering at render time."""
    from bloomerp.middleware import current_request
    from bloomerp.permissions.definition import BloomerpPermission
    from bloomerp.permissions.manager import UserPolicyManager

    related_model = application_field.get_related_model()
    request = current_request()
    choices = []
    if related_model is not None:
        fields = UserPolicyManager(getattr(request, "user", None)).get_accessible_fields(
            related_model, permissions=BloomerpPermission.VIEW
        )
        for field in fields.order_by("field"):
            try:
                model_field = field._get_model_field()
            except FieldDoesNotExist:
                continue
            if getattr(model_field, "concrete", False):
                choices.append((field.field, field.title))
    return InlineOrderingField(
        left=choices,
        right=[("ascending", "Ascending"), ("descending", "Descending")],
        allow_adding_groups=True,
    )


def totals_option(application_field: "ApplicationField") -> forms.Field:
    """Create a toggle for inline numeric totals."""
    return forms.BooleanField()


def page_size_option(application_field: "ApplicationField") -> forms.Field:
    """Limit inline pagination to a practical positive page size."""
    return forms.IntegerField(min_value=1, max_value=100)


def inline_display_options(
    application_field: "ApplicationField",
) -> tuple[FieldDisplayOption, ...]:
    """Offer relation-specific settings alongside label and behavior settings."""
    return (
        LABEL_OPTION,
        FieldDisplayOption(
            id="inline_fields",
            label="Inline fields",
            form_factory=inline_fields_option,
            help_text="Choose which related fields appear as editable columns.",
        ),
        FieldDisplayOption(
            id="ordering",
            label="Default sort order",
            form_factory=inline_ordering_option,
            help_text="Sort by these columns in order; move rows to change priority.",
        ),
        FieldDisplayOption(
            id="show_totals",
            label="Show totals",
            form_factory=totals_option,
            default=False,
            help_text="Show totals beneath numeric inline columns.",
        ),
        FieldDisplayOption(
            id="page_size",
            label="Page size",
            form_factory=page_size_option,
            default=10,
            help_text="Choose how many related rows appear on each page.",
        ),
        BEHAVIORS_DISPLAY_OPTION,
    )


ONE_TO_MANY_FIELD = FieldTypeDefinition(
    id="OneToManyField",
    description="Access the collection of records that point back to this record through a foreign key.",
    icon="fa-solid fa-share-nodes",
    label="One To Many Field",
    lookups=(*ONE_TO_MANY_LOOKUPS, REL_NOT_IN_LOOKUP),
    widget_factory=inline_widget,
    form_factory=form(OneToManyField, virtual=True),
    display_options=inline_display_options,
)

USER_FIELD = FieldTypeDefinition(
    id="UserField",
    description="Link a record to a user, such as its owner or assignee.",
    icon="fa-solid fa-user",
    model_field_cls=UserField,
    label="User Field",
    lookups=(
        lookups.IS_NULL, 
        BoundLookup(
            lookup=lookups.EQUALS_USER,
            
        ), 
        lookups.EQUALS
    ),
    construction=FieldConstruction(
        defaults={},
        options=(
            VERBOSE_NAME_FIELD_OPTION,
            NULL_FIELD_OPTION,
            BLANK_FIELD_OPTION,
            DB_INDEX_FIELD_OPTION,
            RELATED_NAME_FIELD_OPTION,
            HELP_TEXT_FIELD_OPTION,
            ON_DELETE_FIELD_OPTION,
        ),
    ),
    widget_factory=relation_widget(),
    display_options=standard_display_options,
)

ONE_TO_ONE_USER_FIELD = FieldTypeDefinition(
    id="OneToOneUserField",
    description="Link a record uniquely to a user, such as a profile that each user can have once.",
    icon="fa-solid fa-user",
    model_field_cls=OneToOneUserField,
    label="One To One User Field",
    lookups=(lookups.IS_NULL, lookups.EQUALS_USER, lookups.EQUALS),
    construction=FieldConstruction(
        defaults={},
        options=(
            VERBOSE_NAME_FIELD_OPTION,
            NULL_FIELD_OPTION,
            BLANK_FIELD_OPTION,
            DB_INDEX_FIELD_OPTION,
            RELATED_NAME_FIELD_OPTION,
            HELP_TEXT_FIELD_OPTION,
            ON_DELETE_FIELD_OPTION,
        ),
    ),
    widget_factory=relation_widget(),
    display_options=standard_display_options,
)

GENERIC_RELATION = FieldTypeDefinition(
    id="GenericRelation",
    description="Expose records that point to this object through a generic foreign key.",
    icon="fa-solid fa-share-nodes",
    label="Generic Relation",
    lookups=(),
    render_value=render_m2m_dataview_value,
    display_options=standard_display_options,
)

GENERIC_FOREIGN_KEY = FieldTypeDefinition(
    id="GenericForeignKey",
    description="Expose a reference to a record whose model can vary.",
    icon="fa-solid fa-link",
    label="Generic Foreign Key",
    lookups=(),
    form_factory=form(forms.Field, virtual=True, disabled=True),
    render_value=render_foreign_key_dataview_value,
    display_options=standard_display_options,
)

FILES_RELATION_FIELD = FieldTypeDefinition(
    id="FilesRelationField",
    description="Show files attached to the current record through Bloomerp's file references.",
    icon="fa-solid fa-paperclip",
    label="Files",
    lookups=(),
    widget_factory=widget(ObjectFilesWidget, attrs={}),
    form_factory=form(FilesRelationField, virtual=True),
    render_value=render_object_files_value,
    display_options=standard_display_options,
)


def register(registry: FieldTypeRegistry) -> None:
    registry.register("FOREIGN_KEY", FOREIGN_KEY)
    registry.register("ONE_TO_ONE_FIELD", ONE_TO_ONE_FIELD)
    registry.register("MANY_TO_MANY_FIELD", MANY_TO_MANY_FIELD)
    registry.register("ONE_TO_MANY_FIELD", ONE_TO_MANY_FIELD)
    registry.register("USER_FIELD", USER_FIELD)
    registry.register("ONE_TO_ONE_USER_FIELD", ONE_TO_ONE_USER_FIELD)
    registry.register("GENERIC_RELATION", GENERIC_RELATION)
    registry.register("GENERIC_FOREIGN_KEY", GENERIC_FOREIGN_KEY)
    registry.register("FILES_RELATION_FIELD", FILES_RELATION_FIELD)
