"""Draft action API: validated configuration in, field updates out.

Execution is independent of Django widgets and never saves model instances.
Authorization, rule matching and cascading belong to the future engine.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from django import forms
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from bloomerp.filters.definition import Filter
from bloomerp.models.application_field import ApplicationField
from bloomerp.utils.registry import RegistryDefinition

CleanedConfigData = Mapping[str, Any]
BehaviorUser = AbstractBaseUser | AnonymousUser


@dataclass(frozen=True, kw_only=True)
class BehaviorFieldReference:
    """Declare an action configuration field and its required access level."""

    field: ApplicationField
    permission: Literal["view", "change"] = "view"
    draft: bool = True


@dataclass(frozen=True, kw_only=True)
class BehaviorContext:
    """Current draft values, keyed by field name (including unsaved values).

    The caller supplies a snapshot and resolves/authorizes the target. Actions
    must not mutate values in this context. No widget or DOM identifiers occur.
    """

    values: Mapping[str, Any]
    listener_field: str  # Trigger field; action sources are configured separately.
    model: type[Model] | None = None
    target_field: str = ""  # Empty for actions without an explicit target.
    resolve_related_values: Callable[
        [ApplicationField, ApplicationField, tuple[Any, ...]], Mapping[str, Any]
    ] | None = None


    @property
    def listener_value(self) -> Any:
        """Return the triggering field's current draft value."""
        return self.values.get(self.listener_field)

    @property
    def target_value(self) -> Any:
        """Return the selected target's current draft value."""
        return self.values.get(self.target_field)


@dataclass(frozen=True, kw_only=True)
class FieldValueUpdate:
    field: str
    value: Any


@dataclass(frozen=True, kw_only=True)
class FieldStateUpdate:
    """Set target visibility and interaction state without changing its value."""

    field: str
    visible: bool | None = None
    disabled: bool | None = None


@dataclass(frozen=True, kw_only=True)
class BehaviorMessage:
    type: Literal["info", "warning", "danger", "success"]
    message: str


@dataclass(frozen=True, kw_only=True)
class BehaviorResult:
    """Whole field values and presentation state for a generic client adapter.

    Values use the target field's public value schema. Serialization is the
    endpoint's responsibility, using the field's existing value serializer.
    """

    values: tuple[FieldValueUpdate, ...] = ()
    states: tuple[FieldStateUpdate, ...] = ()
    messages: tuple[BehaviorMessage, ...] = ()


class EmptyConfigForm(forms.Form):
    pass


def empty_config_form_factory(
    target: ApplicationField | None,
    listener: ApplicationField | None,
    request: HttpRequest | None = None,
) -> type[forms.Form]:
    """Return a configuration form for actions without additional options."""
    return EmptyConfigForm


def all_listener_fields(
    fields: QuerySet[ApplicationField],
) -> QuerySet[ApplicationField]:
    """Accept any field in the caller's scoped listener queryset."""
    return fields


def all_target_fields(
    fields: QuerySet[ApplicationField], listener: ApplicationField | None
) -> QuerySet[ApplicationField]:
    """Accept any field in the caller's scoped target queryset."""
    return fields


DEFAULT_ACTION_GROUP = _("Default")


class BehaviorActionDefinition(RegistryDefinition):
    """Register an action that a form rule can run against a draft.

    A layout stores a BehaviorAction declaration that refers to this
    definition by ID. The caller checks field access and eligibility,
    validates the options, and calls the executor. The result can update
    draft values and presentation state or show messages.

    <!--START_BLOOMERP_EXAMPLE title="Add an action that trims a draft value" kind="extension"-->
    Use the selected listener’s string value to update a text target. The
    layout supplies the listener and target fields.

    ```python
    from bloomerp.form_behaviors.definition import (
        BehaviorActionDefinition,
        BehaviorContext,
        BehaviorResult,
        BehaviorUser,
        CleanedConfigData,
        FieldValueUpdate,
    )
    from bloomerp.form_behaviors.registry import ACTION_REGISTRY


    def trim_text(
        context: BehaviorContext,
        config: CleanedConfigData,
        user: BehaviorUser,
    ) -> BehaviorResult:
        '''Copy the trimmed listener value to the target field.'''
        value = context.listener_value
        if not isinstance(value, str):
            return BehaviorResult()
        return BehaviorResult(
            values=(FieldValueUpdate(field=context.target_field, value=value.strip()),)
        )


    trim_action = BehaviorActionDefinition(
        id="example_trim_draft_text",
        label="Trim draft text",
        description="Copy text to another field and trim surrounding whitespace.",
        requires_target_field=True,
        execute=trim_text,
    )
    ACTION_REGISTRY.register(trim_action.id, trim_action)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Add an action that only shows a message" kind="extension"-->
    A message action can run when a rule matches without a separate target
    field.

    ```python
    from bloomerp.form_behaviors.definition import (
        BehaviorActionDefinition,
        BehaviorContext,
        BehaviorMessage,
        BehaviorResult,
        BehaviorUser,
        CleanedConfigData,
    )
    from bloomerp.form_behaviors.registry import ACTION_REGISTRY


    def show_review_note(
        context: BehaviorContext,
        config: CleanedConfigData,
        user: BehaviorUser,
    ) -> BehaviorResult:
        '''Return a reminder for the user reviewing the draft.'''
        return BehaviorResult(
            messages=(BehaviorMessage(type="info", message="Review the details before saving."),)
        )


    review_note = BehaviorActionDefinition(
        id="example_review_note",
        label="Show review note",
        description="Show a review reminder on the form.",
        requires_target_field=False,
        execute=show_review_note,
    )
    ACTION_REGISTRY.register(review_note.id, review_note)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="Stable ID stored in the layout's action declaration.")
    label: str | Promise = Field(description="Name shown when choosing the action in the form editor.")
    description: str | Promise = Field(description="Short explanation of what the action does.")
    requires_target_field: bool = Field(
        description="Whether the rule author must select a target field."
    )
    execute: Callable[[BehaviorContext, CleanedConfigData, BehaviorUser], BehaviorResult] = Field(
        description="Callback that receives the draft, validated options, and user, and returns form updates."
    )
    config_form_factory: Callable[
        [ApplicationField | None, ApplicationField | None, HttpRequest | None], type[forms.Form]
    ] = Field(
        default=empty_config_form_factory,
        description="Builds the Django options form for the selected target, listener, and optional request.",
    )
    config_forms_for_docs: Mapping[str, Callable[[], type[forms.Form] | forms.Form]] = Field(
        default_factory=dict,
        description=(
            "Named ways to build the options form without live model fields for documentation. "
            "Use an empty name for a single configuration. Omit when the normal factory can run without context."
        ),
    )
    get_listener_fields: Callable[
        [QuerySet[ApplicationField]], QuerySet[ApplicationField]
    ] = Field(
        default=all_listener_fields,
        description="Narrows the caller's queryset to fields that can trigger this action.",
    )
    get_target_fields: Callable[
        [QuerySet[ApplicationField], ApplicationField | None],
        QuerySet[ApplicationField],
    ] = Field(
        default=all_target_fields,
        description="Narrows the caller's queryset to suitable targets for the selected listener.",
    )
    group: str | Promise = Field(
        default=DEFAULT_ACTION_GROUP,
        description="Category used to group the action in the form editor.",
    )

    def run(
        self,
        context: BehaviorContext,
        config: Mapping[str, Any] | None = None,
        *,
        target: ApplicationField | None = None,
        listener: ApplicationField | None = None,
        user: BehaviorUser,
        request: HttpRequest | None = None,
    ) -> BehaviorResult:
        """Validate configuration with the same form used by the editor.

        Field eligibility and permissions must also be checked by the caller;
        get_listener_fields and get_target_fields describe eligibility;
        they do not grant authorization.
        """
        if self.requires_target_field and not context.target_field:
            raise forms.ValidationError(_("Select a target field for this action."))
        from bloomerp.form_behaviors.utils import clean_action_config

        return self.execute(
            context,
            clean_action_config(
                self, listener, target, config or {}, request=request
            ),
            user,
        )


# Persisted declarations contain data only, never executable definitions.


class BehaviorAction(BaseModel):
    """Declare which action runs and the options it receives."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1, description="Registered action ID.")
    target_field: str | None = Field(
        default=None, min_length=1, description="Model field changed by actions that select a target."
    )
    config: dict[str, JsonValue] = Field(
        default_factory=dict, description="Options validated by the selected action's configuration form."
    )

    @field_validator("action", mode="before")
    @classmethod
    def normalize_action(cls, value: Any) -> Any:
        """Store definition references as stable action IDs."""
        return value.id if isinstance(value, BehaviorActionDefinition) else value


class FormBehavior(BaseModel):
    """Run a sequence of actions on selected form events and conditions."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, description="Unique rule identifier within the listener field.")
    name: str = Field(default="", description="Display name for the rule in the form editor.")
    enabled: bool = Field(default=True, description="Whether the rule can run.")
    events: list[Literal["initial", "change"]] = Field(
        default=["change"],
        min_length=1,
        description="Evaluate when the form initializes, when the listener changes, or both.",
    )
    conditions: list[Filter] = Field(
        default_factory=list,
        description="Filter groups evaluated against current draft values. All groups must match.",
    )
    actions: list[BehaviorAction] = Field(
        min_length=1, description="Actions to execute in order when the rule matches."
    )


class BehaviorConfig(BaseModel):
    """Store the rules configured on one listener field."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = Field(default=1, description="Storage format version.")
    behaviors: list[FormBehavior] = Field(default_factory=list, description="Rules for this listener field.")

    @model_validator(mode="after")
    def unique_behavior_ids(self) -> BehaviorConfig:
        """Reject duplicate identifiers within one listener configuration."""
        ids = [behavior.id for behavior in self.behaviors]
        if len(ids) != len(set(ids)):
            raise ValueError(_("Behavior IDs must be unique within a field."))
        return self

    def to_storage(self) -> dict[str, Any]:
        """Serialize declarations into JSON-compatible preference data."""
        return self.model_dump(mode="json")
