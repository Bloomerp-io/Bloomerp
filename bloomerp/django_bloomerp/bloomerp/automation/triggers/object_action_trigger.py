from collections.abc import Callable
from dataclasses import replace
from typing import Any, TYPE_CHECKING

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import Q, QuerySet
from django.utils.translation import gettext_lazy as _
from django.utils.functional import cached_property
from pydantic import TypeAdapter, ValidationError as SchemaValidationError

from bloomerp.automation.schema import (
    WorkflowInputRequirement,
    WorkflowIOSchema,
    WorkflowValueField,
)
from bloomerp.automation.triggers.base import BaseTrigger
from bloomerp.automation.utils import model_to_schema_field
from bloomerp.filters.definition import Filters
from bloomerp.filters.manager import ModelFilterManager
from bloomerp.filters.parser import deserialize_filters
from bloomerp.form_fields.policy_content import PolicyContentField
from bloomerp.forms.base_content_type_form import BaseContentTypeForm
from bloomerp.permissions.definition import BloomerpPermission, PolicyContent
from bloomerp.widgets.filter_widget import FilterWidget
from bloomerp.widgets.policy_content_widget import PolicyContentWidget

if TYPE_CHECKING:
    from bloomerp.permissions.manager import UserPolicyManager


_FILTERS_ADAPTER = TypeAdapter(Filters)


def _parse_filters(value: Any) -> Filters:
    """Validate the filter groups stored as JSON data or a serialized value."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return deserialize_filters(value)
    try:
        return _FILTERS_ADAPTER.validate_python(value, strict=True)
    except SchemaValidationError as error:
        raise ValidationError(_("Enter a valid list of filter groups.")) from error


class ObjectActionTriggerForm(BaseContentTypeForm):
    """Configure the label, model, eligible objects, and required access for an action."""

    refresh_on_input = True

    label = forms.CharField(
        label=_("Label"),
        help_text=_("Text to display on the object action button."),
        required=False,
        widget=forms.TextInput(attrs={"data-workflow-parameter-type": "string"}),
    )
    filters = forms.JSONField(
        label=_("Filters"),
        help_text=_("Limit the action to records that match these filters."),
        required=False,
        initial=list,
        widget=forms.HiddenInput(),
    )
    required_policy = PolicyContentField(
        label=_("Required policy"),
        required=False,
        initial=dict,
        widget=PolicyContentWidget(field_name="required_policy", content_type_field="content_type_id"),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Scope the filter editor to the model selected in the form."""
        super().__init__(*args, **kwargs)
        try:
            content_type_id = self.fields["content_type_id"].to_python(self["content_type_id"].value())
        except ValidationError:
            return
        if content_type_id:
            self.fields["filters"].widget = FilterWidget(
                content_type=ContentType(pk=content_type_id),
                attrs={
                    "data-allow-empty": "true",
                    "data-horizontal-padding": "false",
                    "data-remove-empty-groups": "true",
                    "data-show-clear": "true",
                    "data-track-form-value": "true",
                },
                include_controls=False,
            )

    def clean_filters(self) -> list[dict[str, Any]]:
        """Return validated groups in a JSON-compatible format for storage."""
        return _FILTERS_ADAPTER.dump_python(_parse_filters(self.cleaned_data["filters"]), mode="json")


class ObjectActionTrigger(BaseTrigger):
    config_form = ObjectActionTriggerForm
    input_requirement = WorkflowInputRequirement(
        value_type="none",
        label="No input",
        description="Triggers start workflows and do not receive upstream input.",
    )
    output_schema = WorkflowIOSchema(
        value_type="object",
        label="Changed object",
        description="The workflow event wraps the changed object in instance; object fields are not top-level input fields.",
        fields=[
            WorkflowValueField(
                path="instance",
                label="Instance",
                value_type="object",
                description="The changed model instance. Access its fields through input.instance.<field>; available fields depend on the selected model.",
            ),
            WorkflowValueField(
                path="fields",
                label="Fields",
                value_type="object",
                description="A snapshot of the model's concrete field values, accessed through input.fields.<field>.",
            ),
            WorkflowValueField(
                path="data",
                label="Trigger Data",
                value_type="object",
                description="Additional trigger data; its contents depend on the event source.",
            ),
        ],
    )

    @cached_property
    def filters(self) -> Filters:
        """Parse the configured trigger filters once for this executor."""
        return _parse_filters(self.config.get("filters"))

    @cached_property
    def required_policy(self) -> PolicyContent:
        """Validate the required policy for the selected content type."""
        from bloomerp.permissions.manager import PolicyManager

        raw_policy = self.config.get("required_policy")
        policy = PolicyContent.model_validate({} if raw_policy is None else raw_policy)
        if not policy.global_permissions and not policy.access_rules:
            return policy
        content_type = ContentType.objects.get_for_id(int(self.config["content_type_id"]))
        return PolicyManager.build_content(content_type, policy.access_rules, policy.global_permissions)

    def filter_queryset(self, queryset: QuerySet) -> QuerySet:
        """Limit the supplied queryset to records eligible for this trigger."""
        content_type_id = self.config.get("content_type_id")
        if not content_type_id or str(content_type_id) != str(
            ContentType.objects.get_for_model(queryset.model, for_concrete_model=False).pk
        ):
            return queryset.none()
        return ModelFilterManager(queryset.model).apply(self.filters, queryset)

    def eligible_queryset(
        self, queryset: QuerySet, manager: "UserPolicyManager", *,
        get_required_filter: Callable[[], Q] | None = None,
    ) -> QuerySet:
        """Apply the trigger and permission predicates to the caller's authorized row scope."""
        if not manager.has_global_permission(queryset.model, BloomerpPermission.VIEW):
            return queryset.none()
        if self.filters:
            manager.validate_filters(queryset.model, self.filters)
        queryset = self.filter_queryset(queryset)
        matches = (
            get_required_filter()
            if get_required_filter is not None
            else manager.minimum_policy_filter(queryset.model, self.required_policy)
        )
        return queryset.filter(matches) if matches else queryset

    def execute(self, trigger_data: dict[str, Any]) -> dict[str, Any]:
        """Wrap the changed instance, concrete field values and event data for downstream nodes."""
        instance = trigger_data.get("instance")
        fields = {}
        if instance is not None:
            fields = {
                field.name: getattr(instance, field.name)
                for field in instance._meta.fields
            }

        return {
            "event": trigger_data.get("event"),
            "instance": instance,
            "fields": fields,
            "data": trigger_data.get("data", {}),
        }

    @classmethod
    def get_output_schema(
        cls,
        config: dict[str, Any] | None = None,
        input_schema: WorkflowIOSchema | None = None,
        port_id: str = "default",
    ) -> WorkflowIOSchema:
        """Enrich the declared event wrapper with fields from the configured model."""
        content_type_id = (config or {}).get("content_type_id")
        if not content_type_id:
            return cls.output_schema

        try:
            content_type = ContentType.objects.get(id=content_type_id)
        except (ContentType.DoesNotExist, ValueError, TypeError):
            return cls.output_schema

        model = content_type.model_class()
        if model is None:
            return cls.output_schema

        instance_field = model_to_schema_field(model, path_prefix="instance")
        return replace(
            cls.output_schema,
            label=str(model._meta.verbose_name).title(),
            description=f"The {model._meta.verbose_name} is available inside input.instance; event, fields and data describe the triggering event.",
            fields=[
                replace(value_field, children=instance_field.children)
                if value_field.path == "instance"
                else value_field
                for value_field in cls.output_schema.fields
            ],
        )
