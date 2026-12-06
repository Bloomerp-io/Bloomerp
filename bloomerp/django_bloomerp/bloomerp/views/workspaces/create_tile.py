import json
from dataclasses import replace

from django.http import HttpRequest, HttpResponse
from django.views.generic import TemplateView
from django.utils.translation import gettext_lazy as _
from django_htmx.http import trigger_client_event

from bloomerp.forms.workspaces import DEFAULT_TILE_ICON, TileMetadataForm
from bloomerp.services.sql_services import SqlExecutor
from bloomerp.views.base import BaseBloomerpView
from bloomerp.views.mixins.conditional_staff_required_mixin import ConditionalStaffRequiredMixin
from bloomerp.views.mixins.wizard_mixin import BaseStateOrchestrator, WizardMixin, WizardStep
from bloomerp.workspaces.html_tile.model import HtmlTileConfig
from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY
from bloomerp.models.workspaces.tile import Tile
from bloomerp.router import router
from bloomerp.views.mixins.htmx_mixin import HtmxMixin
from bloomerp.views.mixins.wizard_mixin import WizardError
from bloomerp.workspaces.analytics_tile.model import AnalyticsTileConfig, AnalyticsTileType

CREATE_TILE_SESSION_KEY = "workspace_create_tile_wizard"
TILE_NAME_SESSION_KEY = "tile_name"
TILE_DESCRIPTION_SESSION_KEY = "tile_description"
TILE_ICON_SESSION_KEY = "tile_icon"


def _tile_metadata_context(orchestrator: BaseStateOrchestrator) -> dict[str, str]:
    form = TileMetadataForm(
        initial={
            "name": orchestrator.get_session_data(TILE_NAME_SESSION_KEY) or "",
            "description": orchestrator.get_session_data(TILE_DESCRIPTION_SESSION_KEY) or "",
            "icon": orchestrator.get_session_data(TILE_ICON_SESSION_KEY) or DEFAULT_TILE_ICON,
        }
    )
    return {
        "tile_metadata_form": form,
    }


def ctx_0(request, view, orchestrator: BaseStateOrchestrator):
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
        ]
    }


def pcs_0(request: HttpRequest, view, orchestrator: BaseStateOrchestrator):
    tile_type = request.POST.get("tile_type")
    if TILE_TYPE_REGISTRY.get(tile_type) is None:
        return WizardError(
            message=_("Please select a tile type to continue."),
            title=_("Selection required"),
            step=0,
        )

    orchestrator.set_session_data("tile_type", tile_type)
    

def ctx_analytics_query(request: HttpRequest, view: TemplateView, orchestrator: BaseStateOrchestrator) -> dict[str, str | bool]:
    """Restore the SQL draft and configure the editor for an optional query."""
    query = orchestrator.get_session_data("query") or ""
    return {
        "query": query,
        "optional_query": orchestrator.get_session_data("tile_type") == "HTML_TILE",
    }


def pcs_analytics_query(request: HttpRequest, view, orchestrator: BaseStateOrchestrator):
    query = (request.POST.get("query") or "").strip()
    
    if not query:
        return WizardError(
            message=_("Please provide a SQL query before continuing."),
            title=_("Query required"),
            step=1,
        )
    try:
        config_data = orchestrator.get_session_data("config")
        config_data["query"] = query
        
        config = AnalyticsTileConfig(**config_data)    
    except:
        config = AnalyticsTileConfig.get_default(
            query=query
        )

    # Get the database fields
    output_table = SqlExecutor(request.user).execute_query(query).output_fields.model_dump()
    
    # Save the fields
    orchestrator.set_session_data("output_table", output_table)
    orchestrator.set_session_data("query", query)
    orchestrator.set_session_data("config", config.model_dump())


def pcs_html_query(request: HttpRequest, view: TemplateView, orchestrator: BaseStateOrchestrator) -> WizardError | None:
    """Validate optional SQL and retain the HTML source when revisiting the query step."""
    query = request.POST.get("query", "").strip()
    orchestrator.set_session_data("query", query)
    if query:
        try:
            SqlExecutor(request.user).execute_query(query, page_size=1)
        except Exception as error:
            return WizardError(message=str(error), title=_("Query error"), step=1)

    config = HtmlTileConfig.model_validate(orchestrator.get_session_data("config") or {})
    config.query = query or None
    orchestrator.set_session_data("config", config.model_dump())
    return None


def pcs_html_builder(request: HttpRequest, view: TemplateView, orchestrator: BaseStateOrchestrator) -> None:
    """Capture the current editor value even when Save precedes a debounced preview."""
    if "html" in request.POST:
        config = HtmlTileConfig.model_validate(orchestrator.get_session_data("config") or {})
        config.html = request.POST["html"]
        orchestrator.set_session_data("config", config.model_dump())


def ctx_analytics_builder(request, view, orchestrator: BaseStateOrchestrator):
    return {
        "types" : [
            i for i in AnalyticsTileType.__members__.values()
        ],
        **_tile_metadata_context(orchestrator),
    }


def pcs_analytics_builder(request: HttpRequest, view, orchestrator: BaseStateOrchestrator):
    visualization_type = request.POST.get("visualization_type", "table")
    raw_builder_config_json = request.POST.get("builder_config_json", "")

    builder_config = {}
    if raw_builder_config_json:
        try:
            builder_config = json.loads(raw_builder_config_json)
        except json.JSONDecodeError:
            builder_config = {"raw": raw_builder_config_json}

    orchestrator.set_session_data(
        "analytics_builder",
        {
            "visualization_type": visualization_type,
            "config": builder_config,
        },
    )


def ctx_type_config(request, view, orchestrator: BaseStateOrchestrator):
    tile_type = TILE_TYPE_REGISTRY.get(orchestrator.get_session_data("tile_type"))

    if tile_type.form_cls:
        form = tile_type.form_cls()
    
    return {
        "form" : form if tile_type.form_cls else None,
        **_tile_metadata_context(orchestrator),
    }


def pcs_type_config(request: HttpRequest, view, orchestrator: BaseStateOrchestrator):
    config_title = (request.POST.get("config_title") or "").strip()
    raw_config_json = request.POST.get("config_json", "")

    config_json = {}
    if raw_config_json:
        try:
            config_json = json.loads(raw_config_json)
        except json.JSONDecodeError:
            config_json = {"raw": raw_config_json}

    orchestrator.set_session_data(
        "tile_config",
        {
            "title": config_title,
            "config": config_json,
        },
    )


BUILDER_STEP = WizardStep(
    name=_("Build tile"),
    description=_("Configure the details of your tile and preview what it looks like."),
    template_name="views/workspaces/create_tile_wizard/create_tile_analytics_builder.html",
    context_func=ctx_analytics_builder,
    process_func=pcs_analytics_builder,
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
        """Select the SQL and builder steps for the chosen tile type."""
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

        if tile_type is None:
            return None

        if step == 1:
            if tile_type_key in {"ANALYTICS_TILE", "HTML_TILE"}:
                html_tile = tile_type_key == "HTML_TILE"
                return WizardStep(
                    name=_("Select query"),
                    template_name="views/workspaces/create_tile_wizard/create_tile_select_query.html",
                    description=_("Leave the query blank for static HTML.") if html_tile else _("Select or enter a query for your analytics tile"),
                    context_func=ctx_analytics_query,
                    process_func=pcs_html_query if html_tile else pcs_analytics_query,
                    include_padding=False
                )

            return BUILDER_STEP

        if step == 2:
            if tile_type_key == "HTML_TILE":
                return replace(BUILDER_STEP, process_func=pcs_html_builder)
            if tile_type_key == "ANALYTICS_TILE":
                return BUILDER_STEP
        
        return None

    def done(self) -> HttpResponse | None:
        """Save the tile and notify the workspace that opened the builder."""
        payload = self.orchestrator.get_all_session_data()
        
        # Create the tile
        tile = Tile.objects.create(
            created_by=self.request.user,
            updated_by=self.request.user,
            name=payload.get(TILE_NAME_SESSION_KEY),
            description=payload.get(TILE_DESCRIPTION_SESSION_KEY),
            schema=payload.get("config"),
            type=payload.get("tile_type"),
            icon=payload.get(TILE_ICON_SESSION_KEY),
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
