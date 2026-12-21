from typing import Any

from django import forms
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django.views import View

from bloomerp.forms.layouts import BloomerpModelformHelper
from bloomerp.models.workspaces.tile import Tile
from bloomerp.services.sql_services import SqlExecutor
from bloomerp.views.mixins.wizard_mixin import BaseStateOrchestrator, WizardError, WizardStep
from bloomerp.workspaces.base import BaseTileConfig
from bloomerp.widgets.icon_picker_widget import DEFAULT_ICON_CHOICES, get_icon_values


MODEL_DEFAULT_TILE_ICON = Tile._meta.get_field("icon").default
VALID_TILE_ICONS = get_icon_values(DEFAULT_ICON_CHOICES)
DEFAULT_TILE_ICON = (
    MODEL_DEFAULT_TILE_ICON
    if MODEL_DEFAULT_TILE_ICON in VALID_TILE_ICONS
    else "fa-solid fa-chart-bar"
)


class TileMetadataForm(forms.ModelForm):
    class Meta:
        model = Tile
        fields = ["name", "description", "icon"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.helper = BloomerpModelformHelper([])

        self.fields["name"].required = False
        self.fields["name"].label = ""
        self.fields["name"].help_text = ""
        self.fields["name"].widget.attrs.update({
            "class": "input h-11",
            "placeholder": "Name",
        })
        self.fields["description"].required = False
        self.fields["description"].label = ""
        self.fields["description"].help_text = ""
        self.fields["description"].widget.attrs.update({
            "class": "input h-11 min-h-11 resize-none",
            "rows": 1,
            "placeholder": "Description",
        })
        self.fields["icon"].required = False
        self.fields["icon"].label = ""
        self.fields["icon"].help_text = ""
        self.fields["icon"].widget.attrs.update({
            "class": "input h-11 w-full",
        })

        if not self.is_bound and not self.initial.get("icon"):
            self.initial["icon"] = DEFAULT_TILE_ICON

    def clean_icon(self) -> str:
        """Use the default tile icon when the picker is empty."""
        return self.cleaned_data.get("icon") or DEFAULT_TILE_ICON


def sql_query_step(model: type[BaseTileConfig], *, required: bool, description: str) -> WizardStep:
    """Collect a read-only query and make its output columns available to the tile editor."""
    def query_context(request: HttpRequest, view: View, state: BaseStateOrchestrator) -> dict[str, Any]:
        """Restore the saved SQL or keep the attempted query after a validation error."""
        draft = state.get_session_data("config") or {}
        return {"query": request.POST.get("query", draft.get("query") or ""), "optional_query": not required}

    def save_query(request: HttpRequest, view: View, state: BaseStateOrchestrator) -> WizardError | None:
        """Check the query as the current user before replacing any part of the draft."""
        query = request.POST.get("query", "").strip()
        if required and not query:
            return WizardError(message=_("Please provide a SQL query before continuing."), title=_("Query required"))
        output_table = None
        if query:
            try:
                result = SqlExecutor(request.user).execute_query(query, page_size=25 if required else 1)
            except Exception as error:
                return WizardError(message=str(error), title=_("Query error"))
            output_table = result.output_fields.model_dump(mode="json")

        draft = state.get_session_data("config") or model.get_default().model_dump()
        config = model.model_validate({**draft, "query": query or None})
        state.set_session_data("config", config.model_dump(mode="json"))
        state.set_session_data("output_table", output_table)
        return None

    return WizardStep(
        name=_("Select query"),
        template_name="views/workspaces/create_tile_wizard/create_tile_select_query.html",
        description=description,
        context_func=query_context,
        process_func=save_query,
        include_padding=False,
    )
