
from collections.abc import Mapping
from datetime import date
from functools import partial
from typing import Any

from django import forms
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY
from bloomerp.form_behaviors.builtins.clear_value import public_empty_value
from bloomerp.form_behaviors.definition import (
    BehaviorActionDefinition,
    BehaviorContext,
    BehaviorResult,
    BehaviorUser,
    FieldValueUpdate,
)
from bloomerp.form_behaviors.shared.write_policy import WritePolicyField
from bloomerp.form_fields.week_field import normalize_week_value
from bloomerp.models.application_field import ApplicationField

from .set_o2m_value import collection_rows


def populate_week_dates_config_form_factory(
    target: ApplicationField | None,
    listener: ApplicationField | None,
    request: HttpRequest | None = None,
    *,
    describe: bool = False,
) -> type[forms.Form]:
    """Build source-week and related-date choices for the selected collection."""
    if describe:
        owner_fields = related_fields = ApplicationField.objects.none()
    elif target is None:
        raise forms.ValidationError(_("Select a collection target first."))
    else:
        owner_fields = ApplicationField.get_for_model(target.get_model())
        related_fields = ApplicationField.get_for_model(target.get_related_model())

    fields = {}

    fields["write_policy"] = WritePolicyField(
        label=_('Write policy'),
        allowed=("if_empty", "replace"),
        default="if_empty",
        help_text=_(
            "Use if_empty to generate dates only when the collection has no rows. "
            "Use replace to rewrite the date column in existing active rows and add rows for any remaining dates. "
            "It clears the date in surplus active rows and preserves their other columns."
        ),
    )

    fields["source"] = forms.ModelChoiceField(
        label=_('Source'),
        queryset=owner_fields.filter(field_type=FIELD_TYPE_REGISTRY.WEEK_FIELD.id),
        help_text=_("The layout's week field supplies the ISO week."),
    )

    fields["column"] = forms.ModelChoiceField(
        label=_('Column'),
        queryset=related_fields.filter(field_type=FIELD_TYPE_REGISTRY.DATE_FIELD.id),
        help_text=_("The date column to fill on each collection row."),
    )

    fields["days"] = forms.TypedChoiceField(
        label=_('Days'),
        choices=((5, _("Monday–Friday")), (7, _("Monday–Sunday"))),
        coerce=int,
        initial=5,
        help_text=_("Choose 5 to generate Monday through Friday or 7 to include Saturday and Sunday."),
    )

    return type("PopulateWeekDaysForm", (forms.Form,), fields)


def populate_week_dates(
    context: BehaviorContext,
    config: Mapping[str, Any],
    user: BehaviorUser,
) -> BehaviorResult:
    """Generate dated collection values from the configured source week."""
    if config["source"].field not in context.values:
        raise forms.ValidationError(_("The source week is missing from the draft."))
    week = normalize_week_value(context.values[config["source"].field])
    date_column = config["column"].field
    if not week:
        return BehaviorResult()
    if date_column in {"id", "DELETE"}:
        raise forms.ValidationError(
            _("Choose a date column, not row identity or deletion.")
        )
    current = collection_rows(context.target_value)
    if current and config["write_policy"] == "if_empty":
        return BehaviorResult()

    generated_dates = [
        date.fromisocalendar(week.year, week.week, day).isoformat()
        for day in range(1, config["days"] + 1)
    ]
    rows = current
    active_index = 0
    changed = False
    empty_date = public_empty_value(config["column"])
    for row in rows:
        if row.get("DELETE") in (True, "true", "True", "1", "on", "yes"):
            continue
        replacement = (
            generated_dates[active_index]
            if active_index < len(generated_dates)
            else empty_date
        )
        if row.get(date_column) != replacement:
            row[date_column] = replacement
            changed = True
        active_index += 1
    for replacement in generated_dates[active_index:]:
        rows.append({date_column: replacement})
        changed = True

    if not changed:
        return BehaviorResult()
    return BehaviorResult(
        values=(FieldValueUpdate(field=context.target_field, value=rows),)
    )


def get_week_date_targets(
    fields: QuerySet[ApplicationField],
    listener: ApplicationField | None,
) -> QuerySet[ApplicationField]:
    """Limit week population targets to one-to-many field values."""
    return fields.filter(field_type=FIELD_TYPE_REGISTRY.ONE_TO_MANY_FIELD.id)


POPULATE_WEEK_DATES = BehaviorActionDefinition(
    id="populate_week_dates",
    label=_("Populate dates from week"),
    description=_("Generate five or seven dated rows from the source ISO week."),
    requires_target_field=True,
    execute=populate_week_dates,
    config_form_factory=populate_week_dates_config_form_factory,
    config_forms_for_docs={"": partial(populate_week_dates_config_form_factory, None, None, describe=True)},
    get_target_fields=get_week_date_targets,
    documentation="""
    <!--START_BLOOMERP_EXAMPLE title="Plan the five working days of a week" kind="usage"-->
    Listen to the week field `delivery_week`. Choose the one-to-many field
    `lines` with a date column called `planned_date`. The rule only fills an
    empty collection.

    ```python
    from bloomerp.form_behaviors.definition import BehaviorAction

    action = BehaviorAction(
        action="populate_week_dates",
        target_field="lines",
        config={
            "source": "delivery_week",
            "column": "planned_date",
            "days": 5,
            "write_policy": "if_empty",
        },
    )
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """,
)
