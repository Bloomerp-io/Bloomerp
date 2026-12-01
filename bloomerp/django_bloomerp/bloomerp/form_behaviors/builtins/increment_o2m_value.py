"""Assign sequential values to blank cells in a collection column."""

from functools import partial

from django import forms
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY
from bloomerp.form_behaviors.builtins.set_o2m_value import collection_rows
from bloomerp.form_behaviors.definition import (
    BehaviorActionDefinition,
    BehaviorContext,
    BehaviorResult,
    BehaviorUser,
    CleanedConfigData,
    FieldValueUpdate,
)
from bloomerp.models.application_field import ApplicationField


def increment_o2m_value_config_form_factory(
    target: ApplicationField | None, listener: ApplicationField | None,
    request: HttpRequest | None = None,
    *,
    describe: bool = False,
) -> type[forms.Form]:
    """Build the integer-column selector for the chosen collection listener."""
    if describe:
        columns = ApplicationField.objects.none()
    elif listener is None or listener.get_related_model() is None:
        raise forms.ValidationError(_("Select a collection listener first."))
    else:
        columns = ApplicationField.get_for_model(listener.get_related_model())

    return type(
        "IncrementO2MValueForm",
        (forms.Form,),
        {
            "field": forms.ModelChoiceField(
                label=_('Field'),
                help_text=_(
                    "The integer column to number in the listener's collection. Fill blank cells in active rows, "
                    "starting after the highest existing integer or at 1 when no row is numbered."
                ),
                queryset=columns.filter(field_type__in=[
                    FIELD_TYPE_REGISTRY.INTEGER_FIELD.id,
                    FIELD_TYPE_REGISTRY.SMALL_INTEGER_FIELD.id,
                    FIELD_TYPE_REGISTRY.POSITIVE_INTEGER_FIELD.id,
                    FIELD_TYPE_REGISTRY.AUTO_FIELD.id,
                    FIELD_TYPE_REGISTRY.BIG_AUTO_FIELD.id,
                    FIELD_TYPE_REGISTRY.SMALL_AUTO_FIELD.id,
                    FIELD_TYPE_REGISTRY.POSITIVE_SMALL_INTEGER_FIELD.id,
                    FIELD_TYPE_REGISTRY.BIG_INTEGER_FIELD.id,

                ]
                )
            )
        },
    )


def increment_o2m_value(
    context: BehaviorContext,
    config: CleanedConfigData,
    user: BehaviorUser,
) -> BehaviorResult:
    """Fill blank active rows after the highest existing integer without mutating drafts."""
    rows = collection_rows(context.listener_value)
    if not rows:
        return BehaviorResult()

    column: ApplicationField = config["field"]
    active_rows = [
        row for row in rows
        if row.get("DELETE") not in (True, "true", "True", "1", "on", "yes")
    ]
    current_values = [
        value
        for row in active_rows
        if type(value := row.get(column.field)) is int
    ]
    next_value = max(current_values, default=0) + 1
    changed = False
    for row in active_rows:
        if row.get(column.field) in (None, ""):
            row[column.field] = next_value
            next_value += 1
            changed = True

    return (
        BehaviorResult(
            values=(FieldValueUpdate(field=context.listener_field, value=rows),)
        )
        if changed
        else BehaviorResult()
    )


def increment_o2m_listener_fields(
    fields: QuerySet[ApplicationField],
) -> QuerySet[ApplicationField]:
    """Limit this action to fields exposing one-to-many draft rows."""
    return fields.filter(field_type=FIELD_TYPE_REGISTRY.ONE_TO_MANY_FIELD.id)


INCREMENT_O2M_VALUE = BehaviorActionDefinition(
    id="increment_o2m_value",
    label=_("Increment o2m value"),
    description=_("Fill blank integer cells in a collection with sequential values."),
    config_form_factory=increment_o2m_value_config_form_factory,
    config_forms_for_docs={"": partial(increment_o2m_value_config_form_factory, None, None, describe=True)},
    get_listener_fields=increment_o2m_listener_fields,
    execute=increment_o2m_value,
    requires_target_field=False,
    documentation="""
    <!--START_BLOOMERP_EXAMPLE title="Number new invoice lines" kind="usage"-->
    Listen to the `lines` collection, which has an integer `position` column.
    The action fills blank positions after the highest existing one.

    ```python
    from bloomerp.form_behaviors.definition import BehaviorAction

    action = BehaviorAction(
        action="increment_o2m_value",
        config={"field": "position"},
    )
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """,
)
