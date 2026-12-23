"""Filter object label membership through content-type-scoped existence queries."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
import re

from django import forms
from django.db.models import CharField, Exists, OuterRef, Q, UUIDField
from django.db.models.functions import Cast
from django.utils.html import format_html_join

from bloomerp.field_types.builtins.display import standard_display_options
from bloomerp.field_types.builtins.other import CanonicalUUIDText
from bloomerp.field_types.registry import FieldTypeDefinition, FieldTypeRegistry
from bloomerp.lookups import builtins as lookups
from bloomerp.lookups.builtins.utils import is_truthy, list_value
from bloomerp.lookups.definition import BoundLookup, CompiledLookup, FilterFieldContext
from bloomerp.model_fields.labels_field import BloomerpLabelsField

if TYPE_CHECKING:
    from django.db.models import Model

    from bloomerp.models.application_field import ApplicationField


def label_ids(value: Any) -> set[str]:
    """Normalize labels and serialized identifiers for membership comparisons."""
    return {str(getattr(item, "pk", item)) for item in list_value(value)}


def labels_q_factory(
    application_field: ApplicationField, field_path: str, expression: str, value: Any
) -> CompiledLookup:
    """Use EXISTS so label filters never multiply parent rows or cross model boundaries."""
    from bloomerp.models.communication.object_label import ObjectLabel

    prefix, _, _ = field_path.rpartition("__")
    owner = OuterRef(f"{prefix}__pk" if prefix else "pk")
    owner = (
        CanonicalUUIDText(owner)
        if isinstance(application_field.get_model()._meta.pk, UUIDField)
        else Cast(owner, CharField())
    )
    assignments = ObjectLabel.objects.filter(
        content_type_id=application_field.content_type_id, object_id=owner
    )
    if expression in {"is_null", "isnull"}:
        return CompiledLookup(
            predicate=Q(
                ~Exists(assignments) if is_truthy(value) else Exists(assignments)
            )
        )
    assignments = assignments.filter(label_id__in=label_ids(value))
    exists = Exists(assignments)
    return CompiledLookup(
        predicate=Q(~exists if expression in {"not_equals", "ne"} else exists)
    )


def single_label_form(context: FilterFieldContext) -> forms.ModelChoiceField:
    """Offer the shared label catalogue as a single filter selection."""
    from bloomerp.models.communication.label import Label

    return forms.ModelChoiceField(queryset=Label.objects.order_by("name", "pk"))


def multiple_labels_form(context: FilterFieldContext) -> forms.ModelMultipleChoiceField:
    """Offer multiple labels with any-of membership semantics."""
    from bloomerp.models.communication.label import Label

    return forms.ModelMultipleChoiceField(
        queryset=Label.objects.order_by("name", "pk"), required=False
    )


def has_labels(actual: Any, expected: Any) -> bool:
    """Match a record containing at least one selected label."""
    return bool(label_ids(actual) & label_ids(expected))


def lacks_label(actual: Any, expected: Any) -> bool:
    """Include unlabeled objects when excluding a selected label."""
    return not has_labels(actual, expected)


def labels_are_empty(actual: Any, expected: Any) -> bool:
    """Keep empty-label checks consistent between Python and database evaluation."""
    return (not label_ids(actual)) == is_truthy(expected)


def load_label_values(objects: Sequence[Model], fields: Sequence[ApplicationField]) -> None:
    """Load readable assignments once per database and content type, including empty lists."""
    from django.contrib.contenttypes.models import ContentType

    from bloomerp.models.communication.object_label import ObjectLabel
    from bloomerp.permissions.manager import field_access_annotation_name

    for field in fields:
        model = field.get_model()
        parents: dict[str, list[Model]] = defaultdict(list)
        for obj in objects:
            if not isinstance(obj, model) or obj._state.adding:
                continue
            obj.__dict__.setdefault("_prefetched_objects_cache", {})[field.field] = []
            if getattr(obj, field_access_annotation_name(field), True):
                parents[obj._state.db or "default"].append(obj)
        for database, instances in parents.items():
            assignments = ObjectLabel.objects.using(database).filter(
                content_type=ContentType.objects.db_manager(database).get_for_model(model),
                object_id__in={str(obj.pk) for obj in instances},
            ).select_related("label").order_by("label__name", "label_id")
            labels: dict[str, list[Model]] = defaultdict(list)
            for assignment in assignments:
                labels[assignment.object_id].append(assignment.label)
            for obj in instances:
                obj._prefetched_objects_cache[field.field] = labels[str(obj.pk)]


def render_labels(application_field: ApplicationField, instance: Model) -> str:
    """Render escaped label names in outlined badges with saved colors as dots."""
    rows: list[tuple[str, str]] = []
    for label in getattr(instance, application_field.field):
        color = label.color if re.fullmatch(r"#[0-9a-fA-F]{6}", label.color) else "#64748b"
        rows.append((color, label.name))
    return format_html_join(
        " ",
        '<span class="badge badge-secondary bg-transparent gap-1.5">'
        '<span class="size-2 shrink-0 rounded-full" style="background-color: {}" aria-hidden="true"></span>'
        '{}</span>',
        rows,
    )


LABELS_FIELD = FieldTypeDefinition(
    id="BloomerpLabelsField",
    description="Assign multiple labels to a record and filter records by label membership.",
    label="Labels",
    icon="fa-solid fa-tags",
    model_field_cls=BloomerpLabelsField,
    lookups=(
        BoundLookup(
            lookups.EQUALS,
            q_factory=labels_q_factory,
            form_factory=single_label_form,
            python_evaluator=has_labels,
        ),
        BoundLookup(
            lookups.NOT_EQUALS,
            q_factory=labels_q_factory,
            form_factory=single_label_form,
            python_evaluator=lacks_label,
        ),
        BoundLookup(
            lookups.VALUES_IN,
            q_factory=labels_q_factory,
            form_factory=multiple_labels_form,
            python_evaluator=has_labels,
        ),
        BoundLookup(
            lookups.IS_NULL,
            q_factory=labels_q_factory,
            python_evaluator=labels_are_empty,
        ),
    ),
    render_value=render_labels,
    batch_value_loader=load_label_values,
    display_options=standard_display_options,
)


def register(registry: FieldTypeRegistry) -> None:
    """Expose label membership operators to application-field discovery."""
    registry.register("LABELS_FIELD", LABELS_FIELD)
