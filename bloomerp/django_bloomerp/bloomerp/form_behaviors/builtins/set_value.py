
from copy import deepcopy
from functools import partial
from typing import Any

from django import forms
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from bloomerp.form_behaviors.definition import (
    BehaviorActionDefinition,
    BehaviorContext,
    BehaviorResult,
    BehaviorUser,
    CleanedConfigData,
    FieldValueUpdate,
)
from bloomerp.form_fields.one_to_many_field import OneToManyField
from bloomerp.form_fields.structured_value import serialize_form_value
from bloomerp.models.application_field import ApplicationField


def _set_value_form_field(target: ApplicationField | None) -> forms.Field:
    """Build an optional native value field or reject a non-editable target."""
    if target is None:
        raise forms.ValidationError(_("Select a target field first."))

    value_field = target.get_form_field()
    if value_field is None:
        raise forms.ValidationError(_("The selected target field cannot accept a value."))
    if isinstance(value_field, OneToManyField):
        return forms.JSONField(
            required=False,
            label=value_field.label,
            help_text=_("Supply the complete collection row array."),
        )
    value_field.required = False

    return value_field


def _clean_set_value_form(form: forms.Form) -> dict[str, Any]:
    """Reject structured input for scalar text fields before it is stringified."""
    cleaned_data = forms.Form.clean(form) or {}
    field = form.fields["value"]
    raw_value = form.data.get(form.add_prefix("value"))
    if (
        isinstance(field, forms.CharField)
        and not isinstance(field, forms.JSONField)
        and isinstance(raw_value, (dict, list, tuple, set))
    ):
        raise forms.ValidationError(
            _("The selected target field requires a scalar value.")
        )
    return cleaned_data


def set_value(
    context: BehaviorContext,
    config: CleanedConfigData,
    user: BehaviorUser,
) -> BehaviorResult:
    """Replace the target draft value with a detached configured value."""
    return BehaviorResult(
        values=(
            FieldValueUpdate(
                field=context.target_field,
                value=deepcopy(serialize_form_value(config["value"])),
            ),
        )
    )


def set_value_config_form_factory(
    target: ApplicationField | None,
    listener: ApplicationField | None,
    request: HttpRequest | None = None,
    *,
    describe: bool = False,
) -> type[forms.Form]:
    """Build a configuration form using the selected target's value field."""
    value = (
        forms.Field(
            required=False,
            help_text=_(
                "The new draft value for the target field. Supply the field's expected type. "
                "For a collection, supply the complete array of rows. Omit to supply the field's empty value."
            ),
        )
        if describe else _set_value_form_field(target)
    )
    return type(
        "SetValueForm",
        (forms.Form,),
        {"value": value, "clean": _clean_set_value_form},
    )


SET_VALUE = BehaviorActionDefinition(
    id="set_value",
    label=_("Set value"),
    description=_("Replace the target field value, including with an empty value."),
    requires_target_field=True,
    execute=set_value,
    config_form_factory=set_value_config_form_factory,
    config_forms_for_docs={"": partial(set_value_config_form_factory, None, None, describe=True)},
    documentation="""
    <!--START_BLOOMERP_EXAMPLE title="Set a collection instruction for pickup" kind="usage"-->
    Listen to `shipping_method` and run the action in a rule that matches
    pickup. Use a text field for `shipping_note`.

    ```python
    from bloomerp.form_behaviors.definition import BehaviorAction

    action = BehaviorAction(
        action="set_value",
        target_field="shipping_note",
        config={"value": "Collect from the front desk"},
    )
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """,
)
