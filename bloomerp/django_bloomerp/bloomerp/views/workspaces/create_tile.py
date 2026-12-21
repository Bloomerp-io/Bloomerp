from typing import Any

from django.http import HttpRequest, HttpResponse
from django.views import View
from django.views.generic import TemplateView
from django.utils.translation import gettext_lazy as _
from django_htmx.http import trigger_client_event

from bloomerp.forms.workspaces import DEFAULT_TILE_ICON
from bloomerp.views.base import BaseBloomerpView
from bloomerp.views.mixins.wizard_mixin import BaseStateOrchestrator, WizardError, WizardMixin, WizardStep
from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY
from bloomerp.models.workspaces.tile import Tile
from bloomerp.router import router

CREATE_TILE_SESSION_KEY = "workspace_create_tile_wizard"
TILE_NAME_SESSION_KEY = "tile_name"
TILE_DESCRIPTION_SESSION_KEY = "tile_description"
TILE_ICON_SESSION_KEY = "tile_icon"


def ctx_0(request: HttpRequest, view: View, orchestrator: BaseStateOrchestrator) -> dict[str, Any]:
    """List the registered tile types and highlight the current selection."""
    selected_tile_type = orchestrator.get_session_data("tile_type")
    return {
        "selected_tile_type": selected_tile_type or "",
        "tiles": [
            {
                "key": key,
                "name": tile_type.name,
                "description": tile_type.description,
                "icon": tile_type.icon,
                "selected": selected_tile_type == key,
            }
            for key, tile_type in TILE_TYPE_REGISTRY.items()
            if tile_type.model and tile_type.render_cls
        ]
    }


def pcs_0(request: HttpRequest, view: TemplateView, orchestrator: BaseStateOrchestrator) -> WizardError | None:
    """Keep the draft only when the user returns to the same tile type."""
    tile_type = request.POST.get("tile_type")
    definition = TILE_TYPE_REGISTRY.get(tile_type)
    if not definition or not definition.model or not definition.render_cls:
        return WizardError(
            message=_("Please select a tile type to continue."),
            title=_("Selection required"),
            step=0,
        )

    previous = orchestrator.get_session_data("tile_type")
    if previous and previous != tile_type:
        keys = (TILE_NAME_SESSION_KEY, TILE_DESCRIPTION_SESSION_KEY, TILE_ICON_SESSION_KEY)
        metadata = {key: orchestrator.get_session_data(key) for key in keys}
        orchestrator.clear_state()
        for key, value in metadata.items():
            orchestrator.set_session_data(key, value)
    orchestrator.set_session_data("tile_type", tile_type)
    return None


def save_builder(request: HttpRequest, view: View, state: BaseStateOrchestrator) -> WizardError | None:
    """Validate the final settings even when Save precedes a debounced preview."""
    definition = TILE_TYPE_REGISTRY.get(state.get_session_data("tile_type"))
    draft = state.get_session_data("config")
    model = definition.model
    try:
        config = model.get_default() if draft is None else model.model_validate(draft)
        form = config.get_form(request, bound=True)
        if form is not None and ("_tile_form" in request.POST or any(name in request.POST for name in form.fields)):
            if not form.is_valid():
                return WizardError(message=form.errors.as_text(), title=_("Invalid tile settings"))
            config = config.apply_form(form)
    except ValueError as error:
        return WizardError(message=str(error), title=_("Invalid tile settings"))

    state.set_session_data("config", config.model_dump(mode="json"))
    return None


BUILDER_STEP = WizardStep(
    name=_("Build tile"),
    description=_("Configure the details of your tile and preview what it looks like."),
    template_name="views/workspaces/create_tile_wizard/create_tile_builder.html",
    process_func=save_builder,
)


@router.register(
    path="create-tile",
    name="Create Tile",
    description="Create a new tile for the workspace",
)
class CreateTileView(WizardMixin, BaseBloomerpView, TemplateView):
    template_name = "views/base_wizard.html"
    session_key = CREATE_TILE_SESSION_KEY
    
    def get_step(self, step: int) -> WizardStep | None:
        """Insert the selected configuration's steps between the picker and editor."""
        tile_type_key = self.orchestrator.get_session_data("tile_type")
        tile_type = TILE_TYPE_REGISTRY.get(tile_type_key)

        if step == 0:
            return WizardStep(
                name=_("Select type"),
                template_name="views/workspaces/create_tile_wizard/create_tile_select_type.html",
                description=_("Select the type of tile you want to create"),
                context_func=ctx_0,
                process_func=pcs_0,
            )

        if tile_type is None or tile_type.model is None:
            return None

        steps = [*tile_type.model.get_builder_steps(), BUILDER_STEP]
        return steps[step - 1] if 1 <= step <= len(steps) else None

    def done(self) -> HttpResponse | None:
        """Save the tile and notify the workspace that opened the builder."""
        payload = self.orchestrator.get_all_session_data()
        
        # Create the tile
        tile = Tile.objects.create(
            created_by=self.request.user,
            updated_by=self.request.user,
            name=payload.get(TILE_NAME_SESSION_KEY) or str(_("Untitled tile")),
            description=payload.get(TILE_DESCRIPTION_SESSION_KEY),
            schema=payload.get("config"),
            type=payload.get("tile_type"),
            icon=payload.get(TILE_ICON_SESSION_KEY) or DEFAULT_TILE_ICON,
            auto_generated=False
        )

        self.add_message(
            text=f"Tile '{tile.name}' created successfully",
            type="success"
        )
        
        self.orchestrator.clear_state()
        
        if self.request.headers.get("X-Workspace-Tile-Builder") == "1":
            return trigger_client_event(
                HttpResponse(status=204), "bloomerp:workspace-tile-created", {"tileId": str(tile.pk)}
            )
        return None
