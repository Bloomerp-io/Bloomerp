import json
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from bloomerp.forms.workspaces import DEFAULT_TILE_ICON, TileMetadataForm
from bloomerp.models.definition import LayoutItem
from bloomerp.router import router
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.widgets.foreign_field_widget import ForeignFieldWidget
from bloomerp.services.sql_services import DatabaseTable
from bloomerp.utils.requests import parse_bool_parameter
from bloomerp.views.mixins.wizard_mixin import BaseStateOrchestrator
from bloomerp.views.workspaces.create_tile import (
    CREATE_TILE_SESSION_KEY,
    TILE_DESCRIPTION_SESSION_KEY,
    TILE_ICON_SESSION_KEY,
    TILE_NAME_SESSION_KEY,
)
from bloomerp.widgets.icon_picker_widget import IconPickerWidget
from bloomerp.workspaces.analytics_tile.model import (
    AnalyticsTileConfig,
    AnalyticsTileType,
    get_field_options_form_factory,
    get_filters_from_query,
    is_field_definition_allowed,
    options_form_factory,
)
from bloomerp.workspaces.analytics_tile.utils import get_primitive_field_icon
from bloomerp.workspaces.base import BaseTileConfig, TileTypeDefinition
from bloomerp.workspaces.dataview_tile.model import DataViewTileConfig
from bloomerp.workspaces.links_tile.model import Link, LinkTileConfig
from bloomerp.workspaces.text_tile.model import TextTileConfig
from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY
from django.views.generic import TemplateView
from django import forms


class ChoiceSourceModelWidget(ForeignFieldWidget):
    """Show the model's display name in the compact analytics filter editor."""

    def get_context(self, name: str, value: Any, attrs: dict[str, Any] | None) -> dict[str, Any]:
        """Keep model search identifiers while shortening the selected model label."""
        context = super().get_context(name, value, attrs)
        if isinstance(value, ContentType):
            context["selected_labels_json"] = json.dumps([str(value.name)])
        return context


def _render_link_icon_picker(name: str, value: str = "") -> str:
    """Render the shared optional icon picker for a link-tile item."""
    return IconPickerWidget(attrs={"class": "input input-sm w-full"}).render(name, value)


def _build_link_builder_items(links: list[Link], parent_path: list[int] | None = None) -> list[dict[str, Any]]:
    """Build recursive template data with stable index paths for link operations."""
    parent_path = parent_path or []
    return [
        {
            "link": link,
            "path": [*parent_path, index],
            "icon_picker": _render_link_icon_picker(
                f"edit_link_icon_{'_'.join(map(str, [*parent_path, index]))}",
                link.icon,
            ),
            "children": _build_link_builder_items(link.children, [*parent_path, index]),
        }
        for index, link in enumerate(links)
    ]


def _build_link_folder_options(
    links: list[Link],
    parent_path: list[int] | None = None,
    depth: int = 0,
) -> list[dict[str, Any]]:
    """Flatten folders into choices while preserving their hierarchy labels."""
    parent_path = parent_path or []
    options: list[dict[str, Any]] = []
    for index, link in enumerate(links):
        if not link.is_folder:
            continue
        path = [*parent_path, index]
        options.append({"name": f"{'— ' * depth}{link.name}", "path": path})
        options.extend(_build_link_folder_options(link.children, path, depth + 1))
    return options


@router.register(
    path="components/preview_workspace_tile/",
    name="preview_workspace_tile",
)
class PreviewWorkspaceTile(TemplateView):
    template_name = "components/workspaces/tiles/preview.html"

    def choice_fields(self, content_type: ContentType | None) -> list[tuple[str, str]]:
        """List accessible text fields whose declared choices can label a SQL column."""
        model = content_type.model_class() if content_type else None
        if model is None:
            return []
        names = {
            field.name: field for field in model._meta.fields
            if isinstance(field, models.CharField) and field.choices
        }
        accessible = UserPolicyManager(self.request.user).get_accessible_fields(
            content_type, BloomerpPermission.VIEW,
        ).filter(field__in=names).order_by("field").values_list("field", flat=True)
        return [(f"{model._meta.label}.{name}", str(names[name].verbose_name)) for name in accessible]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Refresh dependent field options or render the ordinary tile preview."""
        if "choice_model" in request.GET:
            pk = request.GET["choice_model"]
            allowed = UserPolicyManager(request.user).get_accessible_content_types(BloomerpPermission.VIEW)
            model = allowed.filter(pk=pk).first() if pk.isdecimal() and len(pk) <= 18 else None
            response = render(request, "components/workspaces/tiles/builders/choice_fields.html", {
                "choices": self.choice_fields(model),
            })
            if model and model.model_class():
                response["X-Choice-Model-Label"] = json.dumps(str(model.name))
            return response
        response = super().get(request, *args, **kwargs)
        if request.headers.get("HX-Target") == "tile-preview-section":
            response["HX-Reswap"] = "outerHTML"
        if request.method == "POST":
            # The editor selects any additional fragments it needs with hx-select-oob.
            response["HX-Reselect"] = "#tile-preview-section"
        return response

    def choice_source_pickers(self, config: AnalyticsTileConfig) -> dict[str, dict[str, Any]]:
        """Initialize each text column's model picker and restore its selected field."""
        text_filters = [item for item in config.filters or [] if item.type == "text"]
        if not text_filters:
            return {}
        allowed = UserPolicyManager(self.request.user).get_accessible_content_types(BloomerpPermission.VIEW)
        ids = list(allowed.values_list("pk", flat=True))
        picker = ChoiceSourceModelWidget(model=ContentType, attrs={
            "selection_only": True, "aria_label": _("Choices from model"),
            "choices_filter": json.dumps([{"connector": "AND", "conditions": [
                {"field_path": "pk", "lookup_id": "values_in", "value": ids},
            ]}]),
        })
        result = {}
        for index, item in enumerate(text_filters):
            source = item.resolve_choice_source()
            model = source.content_type if source and source.content_type_id in ids else None
            choices = self.choice_fields(model)
            result[item.field] = {
                "model": picker.render(f"choice_model_{index}", model),
                "choices": choices,
                "selected": f"{model.model_class()._meta.label}.{source.field}" if model else None,
            }
        return result

    def get_tile_metadata(self) -> dict[str, str]:
        orchestrator = self.get_orchestrator()
        return {
            "tile_name": orchestrator.get_session_data(TILE_NAME_SESSION_KEY) or "",
            "tile_description": orchestrator.get_session_data(TILE_DESCRIPTION_SESSION_KEY) or "",
            "tile_icon": orchestrator.get_session_data(TILE_ICON_SESSION_KEY) or DEFAULT_TILE_ICON,
        }

    def get_tile_metadata_form(self, data: dict[str, str] | None = None) -> TileMetadataForm:
        metadata = self.get_tile_metadata()
        initial = {
            "name": metadata["tile_name"],
            "description": metadata["tile_description"],
            "icon": metadata["tile_icon"],
        }

        if data is None:
            return TileMetadataForm(initial=initial)

        merged_data = {
            **initial,
            **{key: value for key, value in data.items() if key in {"name", "description", "icon"}},
        }
        return TileMetadataForm(data=merged_data)

    def persist_tile_metadata(self, values: dict[str, str]) -> bool:
        form = self.get_tile_metadata_form()
        raw_icon = values.get("icon") or self.get_tile_metadata().get("tile_icon") or DEFAULT_TILE_ICON

        try:
            cleaned_icon = form.fields["icon"].clean(raw_icon)
        except Exception:
            cleaned_icon = DEFAULT_TILE_ICON

        orchestrator = self.get_orchestrator()
        orchestrator.set_session_data(TILE_NAME_SESSION_KEY, (values.get("name") or "").strip())
        orchestrator.set_session_data(
            TILE_DESCRIPTION_SESSION_KEY,
            (values.get("description") or "").strip(),
        )
        orchestrator.set_session_data(TILE_ICON_SESSION_KEY, cleaned_icon or DEFAULT_TILE_ICON)
        return True

    def get_orchestrator(self) -> BaseStateOrchestrator:
        """Returns the state orchestrator for the tile creation wizard."""
        return BaseStateOrchestrator(
            self.request,
            CREATE_TILE_SESSION_KEY
        )

    def get_tile_type_key(self) -> str | None:
        return self.get_orchestrator().get_session_data("tile_type")

    def get_tile_type(self) -> TileTypeDefinition | None:
        """Returns the tile type definition"""
        tile_type_key = self.get_tile_type_key()
        if not tile_type_key:
            return None

        return TILE_TYPE_REGISTRY.get(tile_type_key)

    def render_tile_preview(self, config:BaseTileConfig) -> str:
        """Renders the tile preview based on the current tile configuration in the session."""
        tile_type = self.get_tile_type()
        render_cls = tile_type.render_cls
        
        return render_cls.render(config, self.request)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Build the tile preview and its editor context, escaping any rendering errors."""
        ctx = super().get_context_data(**kwargs)
        config = kwargs.get("new_config") or self.get_config()
        message = kwargs.get("message") or None
        message_type = kwargs.get("message_type")

        ctx["tile_builder_template_name"] = self.get_tile_builder_template()
        try:
            ctx["tile_preview_html"] = self.render_tile_preview(config)
        except Exception as e:
            rendering_error = str(e)
            ctx["tile_preview_html"] = format_html("<div class='text-muted'>Rendering error: {}</div>", rendering_error)
            ctx["rendering_error"] = rendering_error
            render_message = _("Rendering error: %(error)s") % {"error": rendering_error}
            message = f"{message} {render_message}".strip() if message else render_message
            message_type = "error"

        include_builder = parse_bool_parameter(self.request.GET.get("include_builder_section", True), True)
        ctx["include_builder_section"] = include_builder
        ctx["initial_editor"] = include_builder and self.request.method == "GET"
        if include_builder:
            ctx.update(self.get_extra_context())
        if ctx["initial_editor"]:
            ctx["tile_metadata_form"] = self.get_tile_metadata_form()
        ctx.update(self.get_tile_metadata())
        ctx["saved_operation"] = kwargs.get("saved_operation", "")
        ctx["config"] = config
        ctx["message"] = message
        ctx["message_type"] = message_type
        ctx["tile_preview_title"] = ctx["tile_name"] or _("Untitled tile")
        ctx["tile_preview_description"] = ctx["tile_description"]
        ctx["tile_preview_icon"] = ctx["tile_icon"] or DEFAULT_TILE_ICON
        ctx["tile_preview_item"] = LayoutItem(
            id="preview",
            icon=ctx["tile_preview_icon"],
            label=str(ctx["tile_preview_title"]),
            content=ctx["tile_preview_html"],
            component_name="workspace-tile",
            border=True,
            search_keywords=ctx["tile_preview_description"],
        )
        if include_builder and self.get_tile_type().form_cls:
            form_kwargs = {"initial": config.model_dump()}
            if self.get_tile_type_key() == "DATAVIEW_TILE":
                form_kwargs["user"] = self.request.user
            ctx["form"] = self.get_tile_type().form_cls(**form_kwargs)
        
        return ctx
    
    def get_tile_builder_template(self) -> str:
        """Returns the appropriate tile builder template based on the tile type."""
        match self.get_tile_type_key():
            case "ANALYTICS_TILE":
                return "components/workspaces/tiles/builders/analytics.html"
            case "LINKS_TILE":
                return "components/workspaces/tiles/builders/links.html"
            case "HTML_TILE":
                return "components/workspaces/tiles/builders/html.html"
            case "TEXT_TILE":
                return "components/workspaces/tiles/builders/text.html"
            case "CANVAS_TILE":
                return "components/workspaces/tiles/builders/canvas.html"
            # case TileType.FORM_TILE:
            #     return "components/workspaces/tiles/builders/form.html"
            case _:
                return "components/workspaces/tiles/builders/default.html"

    def get_config(self) -> LinkTileConfig | TextTileConfig | DataViewTileConfig | AnalyticsTileConfig | Any:
        """
        Returns the tile config
        """
        ModelCls = self.get_tile_type().model
        config_dict = self.get_orchestrator().get_session_data("config")
        try:
            config = ModelCls(**config_dict)
        except:
            config = ModelCls.get_default()
        return config

    def get_extra_context(self) -> dict:
        """Returns any extra context needed for rendering the tile preview."""
        extra_context = {}
        config = self.get_config()
        orchestrator = self.get_orchestrator()

        match self.get_tile_type_key():
            # TODO: This needs to move out of this component and into the tile definition
            case "ANALYTICS_TILE":
                tile_type_definition = AnalyticsTileType.from_key(config.type)

                # Get the output table
                output_table = DatabaseTable(
                    **orchestrator.get_session_data("output_table")
                )
                for field in output_table.fields:
                    field.icon = get_primitive_field_icon(field.field_type)
                

                extra_context["types"] = [(i, i.value.key == config.type) for i in AnalyticsTileType.__members__.values()]
                extra_context["tile_type_definition"] = tile_type_definition
                extra_context["output_table"] = output_table
                extra_context["has_global_opts"] = (len(tile_type_definition.opts) > 0)

                global_field_type = None
                if config.type == AnalyticsTileType.TWO_DIM_CHART.value.key:
                    x_axis_field = next(iter(config.fields.get("x_axis") or []), None) if config.fields else None
                    output_field = next(
                        (field for field in output_table.fields if field.name == x_axis_field.name),
                        None,
                    ) if x_axis_field else None
                    global_field_type = output_field.field_type if output_field else None

                extra_context["global_opts_form"] = options_form_factory(tile_type_definition.opts, field_type=global_field_type)(
                    initial=config.opts or {},
                )
                available_output_fields = {}
                field_opts_forms = {}

                for draggable_field in tile_type_definition.fields:
                    available_output_fields[draggable_field.key] = [
                        field
                        for field in output_table.fields
                        if is_field_definition_allowed(draggable_field, field.field_type)
                    ]
                    field_opts_forms[draggable_field.key] = {}

                    for added_field in config.fields.get(draggable_field.key, []) if config.fields else []:
                        output_field = next(
                            (field for field in output_table.fields if field.name == added_field.name),
                            None,
                        )
                        field_opts_forms[draggable_field.key][added_field.name] = get_field_options_form_factory(
                            draggable_field,
                            output_field.field_type if output_field else None,
                        )(
                            initial=added_field.opts or {},
                        )

                extra_context["available_output_fields"] = available_output_fields
                extra_context["field_opts_forms"] = field_opts_forms
                
                # Filter variables
                extra_context["choice_source_pickers"] = self.choice_source_pickers(config)
                extra_context["available_filters"] = get_filters_from_query(output_table, config.query)
                
            case "LINKS_TILE":
                extra_context["link_builder_items"] = _build_link_builder_items(config.links)
                extra_context["link_folder_options"] = _build_link_folder_options(config.links)
                extra_context["link_route_suggestions"] = router.get_link_route_suggestions()
                extra_context["add_link_icon_picker"] = _render_link_icon_picker("add_link_icon")
                extra_context["add_folder_icon_picker"] = _render_link_icon_picker("add_folder_icon")
            
            case _:
                return {}
        
        return extra_context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Save the edit and return the preview plus any requested editor controls."""
        tile_type = self.get_tile_type()

        # Get the values
        values = request.POST.dict()
        operation = values.get("operation")
        data = json.loads(values.get("data") or "{}")
        config = self.get_config()

        # Save the meta data
        if not operation and ({"name", "description", "icon"} & set(values.keys())):
            self.persist_tile_metadata(values)
            kwargs["saved_operation"] = "metadata"
            kwargs["new_config"] = config
            return self.get(request, *args, **kwargs)
        
        try:
            operation_def = tile_type.model.get_operation(operation)
        except KeyError:
            kwargs["new_config"] = config
            kwargs["message"] = _("Operation does not exist")
            kwargs["message_type"] = "error"
            return self.get(request, *args, **kwargs)

        try:
            # Get the new configuration based on the handler
            
            if issubclass(operation_def.validation_model, forms.Form):
                form_kwargs = {"data": request.POST, "files": request.FILES}
                if self.get_tile_type_key() == "DATAVIEW_TILE":
                    form_kwargs["user"] = request.user
                data = operation_def.validation_model(**form_kwargs)
            else:
                data = operation_def.validation_model(**data)
            
            resp = operation_def.handler.handle(
                config,
                data,
            )
            
            # Persist config
            orchestrator = self.get_orchestrator()
            orchestrator.set_session_data("config", resp.config.model_dump())

            # Add them to kwargs
            kwargs["new_config"] = resp.config
            if resp.message_type in {"error", "warning"}:
                kwargs["message"] = resp.message
                kwargs["message_type"] = resp.message_type
            else:
                kwargs["saved_operation"] = operation

        except Exception as e:
            # Case
            kwargs["new_config"] = config
            kwargs["message"] = f"An error occured: {e}"
            kwargs["message_type"] = "error"
        
        return self.get(request, *args, **kwargs)
            
