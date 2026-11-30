"""Return a validated message without requiring a target field."""

from typing import Literal, cast

from django import forms
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from bloomerp.form_behaviors.definition import (
    BehaviorActionDefinition,
    BehaviorContext,
    BehaviorMessage,
    BehaviorResult,
    BehaviorUser,
    CleanedConfigData,
)
from bloomerp.models.application_field import ApplicationField


class MessageConfigForm(forms.Form):
    """Validate message text and the supported presentation tones."""

    type = forms.ChoiceField(
        label=_('Type'),
        help_text=_("Choose how the form presents the message. Use info for guidance, warning for a caution, danger for an error, or success for confirmation."),
        choices=[
            ("info", _("Info")), ("warning", _("Warning")), ("danger", _("Danger")), ("success", _("Success"))
        ],
        widget=forms.Select(
            attrs={
                "class" : "input"
            }
        )
    )
    message = forms.CharField(
        label=_('Message'),
        help_text=_("The text to show to the user when the rule runs."),
        widget=forms.TextInput(
            attrs={
                "class" : "input"
            }
        )
    )


def message_config_form(
    target: ApplicationField | None,
    listener: ApplicationField | None,
    request: HttpRequest | None = None,
) -> type[forms.Form]:
    """Return the message editor independently of the selected layout fields."""
    return MessageConfigForm


def show_message(
    context: BehaviorContext,
    config: CleanedConfigData,
    user: BehaviorUser,
) -> BehaviorResult:
    """Return one message in the common action-result collection contract."""
    return BehaviorResult(
        messages=(
            BehaviorMessage(
                type=cast(
                    Literal["info", "warning", "danger", "success"], config["type"]
                ),
                message=config["message"],
            ),
        )
    )


SHOW_MESSAGE = BehaviorActionDefinition(
    id="show_message",
    label=_("Show message"),
    description=_("Show a message to the form user."),
    requires_target_field=False,
    config_form_factory=message_config_form,
    execute=show_message,
    documentation="""
    <!--START_BLOOMERP_EXAMPLE title="Remind the user about a pickup requirement" kind="usage"-->
    Listen to `shipping_method` and match pickup in the rule conditions. The
    message appears in the form without a target field.

    ```python
    from bloomerp.form_behaviors.definition import BehaviorAction

    action = BehaviorAction(
        action="show_message",
        config={
            "type": "info",
            "message": "Bring your order confirmation when collecting.",
        },
    )
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """,
)
