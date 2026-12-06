import json
from typing import Any

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.utils.translation import gettext_lazy as _

from bloomerp.filters.parser import deserialize_filters, serialize_filter_query_params
from bloomerp.services.action_services import get_dataview_actions
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.models.users.user import AbstractBloomerpUser
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.widgets.filter_widget import FilterWidget
from bloomerp.widgets.foreign_field_widget import ForeignFieldWidget

EXCLUDED_DATAVIEW_TILE_ACTION_IDS = {
    "display-options",
    "select-preference",
}


class DataViewTileForm(forms.Form):
    content_type_id = forms.ModelChoiceField(
        label=_("Model"),
        queryset=ContentType.objects.none(),
        required=True,
        widget=ForeignFieldWidget(
            model=ContentType,
            attrs={"class": "input w-full"},
        ),
    )
    list_view_preference_id = forms.ModelChoiceField(
        label=_("List view preference"),
        queryset=UserListViewPreference.objects.none(),
        required=False,
        empty_label=_("Use current preference"),
        widget=forms.Select(attrs={"class": "select w-full"}),
    )
    actions = forms.MultipleChoiceField(
        label=_("Actions"),
        help_text=_("Choose which actions will be rendered in the toolbar."),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    initial_query_params = forms.JSONField(
        required=False,
        widget=forms.HiddenInput(),
    )
    filters = forms.JSONField(
        label=_("Filters"),
        help_text=_("Show records that match these conditions when the tile opens."),
        required=False,
        widget=forms.HiddenInput(),
    )

    def clean(self) -> dict[str, Any]:
        """Merge the embedded filter editor's groups into the tile's query parameters."""
        cleaned = super().clean()
        if "filters" in self.data and "filters" in cleaned and "initial_query_params" in cleaned:
            params = dict(cleaned["initial_query_params"])
            params.pop("filter", None)
            groups = deserialize_filters(json.dumps(cleaned["filters"] or []))
            params.update(serialize_filter_query_params(groups))
            cleaned["initial_query_params"] = params
        return cleaned

    def clean_initial_query_params(self) -> dict:
        """Require query parameters to be represented by a JSON object."""
        initial_query_params = self.cleaned_data.get("initial_query_params") or {}
        if not isinstance(initial_query_params, dict):
            raise forms.ValidationError(
                _("Initial query parameters must be a JSON object.")
            )
        return initial_query_params

    def __init__(self, *args: Any, user: AbstractBloomerpUser, **kwargs: Any) -> None:
        """Build content-type and saved-preference choices available to the user."""
        super().__init__(*args, **kwargs)
        self.fields["content_type_id"].queryset = UserPolicyManager(
            user
        ).get_accessible_content_types(
            BloomerpPermission.VIEW
        )

        content_type_id = self.data.get("content_type_id") if self.is_bound else None
        if not content_type_id:
            content_type_id = self.initial.get("content_type_id")

        try:
            content_type_is_accessible = bool(content_type_id) and self.fields[
                "content_type_id"
            ].queryset.filter(pk=content_type_id).exists()
        except (TypeError, ValueError):
            content_type_is_accessible = False

        if content_type_is_accessible:
            self.fields["list_view_preference_id"].queryset = PreferenceManager(
                user
            ).get_available(
                UserListViewPreference,
                {"content_type_id": content_type_id},
            )

            content_type = self.fields["content_type_id"].queryset.get(
                pk=content_type_id
            )
            model = content_type.model_class()
            actions = [
                action
                for action in (get_dataview_actions(model) if model is not None else [])
                if action.id not in EXCLUDED_DATAVIEW_TILE_ACTION_IDS
            ]
            self.fields["actions"].choices = [
                (
                    action.id,
                    getattr(action, "label", None)
                    or action.id.replace("-", " ").title(),
                )
                for action in actions
            ]
            if self.initial.get("actions") is None:
                self.initial["actions"] = [action.id for action in actions]

            params = self.initial.get("initial_query_params") or {}
            stored = params.get("filter", [])
            values = stored if isinstance(stored, list) else [stored]
            self.initial["filters"] = [
                group.model_dump(mode="json")
                for value in values
                for group in deserialize_filters(value)
            ]
            self.fields["filters"].widget = FilterWidget(
                content_type=content_type,
                attrs={
                    "data-allow-empty": "true",
                    "data-horizontal-padding": "false",
                    "data-remove-empty-groups": "true",
                    "data-show-clear": "true",
                    "data-track-form-value": "true",
                },
                include_controls=False,
            )
