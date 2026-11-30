"""Enable or disable interaction with a target field while preserving its value."""

from typing import Literal, cast

from django import forms
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from bloomerp.form_behaviors.definition import (
    BehaviorActionDefinition,
    BehaviorContext,
    BehaviorResult,
    BehaviorUser,
    CleanedConfigData,
    FieldStateUpdate,
)
from bloomerp.models.application_field import ApplicationField

Interaction = Literal["enabled", "disabled"]


class SetFieldInteractionForm(forms.Form):
    """Choose whether the target field accepts interaction."""

    interaction = forms.ChoiceField(
        label=_('Interaction'),
        choices=(("enabled", _("Enabled")), ("disabled", _("Disabled"))),
        help_text=_("Use enabled to allow input in the target field or disabled to prevent interaction while retaining its draft value."),
    )


def set_field_interaction_config_form_factory(
    target: ApplicationField | None,
    listener: ApplicationField | None,
    request: HttpRequest | None = None,
) -> type[forms.Form]:
    """Return the fixed interaction configuration form."""
    return SetFieldInteractionForm


def set_field_interaction(
    context: BehaviorContext,
    config: CleanedConfigData,
    user: BehaviorUser,
) -> BehaviorResult:
    """Set only the target's disabled state."""
    interaction = cast(Interaction, config["interaction"])
    return BehaviorResult(
        states=(
            FieldStateUpdate(
                field=context.target_field,
                disabled=interaction == "disabled",
            ),
        )
    )


SET_FIELD_INTERACTION = BehaviorActionDefinition(
    id="set_field_interaction",
    label=_("Set field interaction"),
    description=_("Enable or disable the target field without changing its value or visibility."),
    requires_target_field=True,
    execute=set_field_interaction,
    config_form_factory=set_field_interaction_config_form_factory,
    group=_("Field state"),
    documentation="""
    <!--START_BLOOMERP_EXAMPLE title="Disable the reference field on closed records" kind="usage"-->
    Listen to `status`. Add this action to a rule that matches the closed
    status to disable `reference` in the form.

    ```python
    from bloomerp.form_behaviors.definition import BehaviorAction

    action = BehaviorAction(
        action="set_field_interaction",
        target_field="reference",
        config={"interaction": "disabled"},
    )
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """,
)
