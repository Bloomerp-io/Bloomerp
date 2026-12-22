import json
from typing import Any

from django.http import Http404, HttpRequest, HttpResponse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView
from pydantic import ValidationError

from bloomerp.forms.workspaces import DEFAULT_TILE_ICON, TileMetadataForm
from bloomerp.models.definition import LayoutItem
from bloomerp.router import router
from bloomerp.utils.requests import parse_bool_parameter
from bloomerp.views.mixins.wizard_mixin import BaseStateOrchestrator
from bloomerp.views.workspaces.create_tile import (
    CREATE_TILE_SESSION_KEY,
    TILE_DESCRIPTION_SESSION_KEY,
    TILE_ICON_SESSION_KEY,
    TILE_NAME_SESSION_KEY,
)
from bloomerp.workspaces.base import BaseTileConfig, TileTypeDefinition
from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY


@router.register(
    path="components/preview_workspace_tile/",
    name="preview_workspace_tile",
)
class PreviewWorkspaceTile(TemplateView):
    template_name = "components/workspaces/tiles/preview.html"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Render the preview and let the registered editor supply its own controls."""
        config = kwargs.get("new_config") or self.get_config()
        kwargs["new_config"] = config
        kwargs["include_builder_section"] = parse_bool_parameter(
            request.GET.get("include_builder_section", True), True,
        )
        if kwargs["include_builder_section"]:
            extra = config.get_builder_context(request, self.get_orchestrator().get_all_session_data())
            if isinstance(extra, HttpResponse):
                return extra
            kwargs["builder_context"] = extra
        response = super().get(request, *args, **kwargs)
        if request.headers.get("HX-Target") == "tile-preview-section":
            response["HX-Reswap"] = "outerHTML"
        if request.method == "POST":
            # The editor selects any additional fragments it needs with hx-select-oob.
            response["HX-Reselect"] = "#tile-preview-section"
        return response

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

    def get_tile_type(self) -> TileTypeDefinition:
        """Resolve the current editor or reject a preview after the wizard has closed."""
        key = self.get_orchestrator().get_session_data("tile_type")
        definition = TILE_TYPE_REGISTRY.get(key)
        if not definition or not definition.model or not definition.render_cls:
            raise Http404(_("Select a tile type before opening its editor."))
        return definition

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Build the tile preview and its editor context, escaping any rendering errors."""
        ctx = super().get_context_data(**kwargs)
        config = kwargs.get("new_config") or self.get_config()
        message = kwargs.get("message") or None
        message_type = kwargs.get("message_type")

        ctx["tile_builder_template_name"] = config.builder_template_name or "components/workspaces/tiles/builders/default.html"
        renderer = self.get_tile_type().render_cls
        try:
            ctx["tile_preview_html"] = renderer.render(config, self.request)
        except Exception as e:
            rendering_error = str(e)
            ctx["tile_preview_html"] = format_html("<div class='text-muted'>Rendering error: {}</div>", rendering_error)
            ctx["rendering_error"] = rendering_error
            render_message = _("Rendering error: %(error)s") % {"error": rendering_error}
            message = f"{message} {render_message}".strip() if message else render_message
            message_type = "error"

        include_builder = ctx.get("include_builder_section", True)
        ctx["initial_editor"] = include_builder and self.request.method == "GET"
        if include_builder:
            ctx.update(kwargs.get("builder_context", {}))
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
        if include_builder and "form" not in ctx:
            ctx["form"] = config.get_form(self.request)
        return ctx

    def get_config(self) -> BaseTileConfig:
        """Restore the validated draft, falling back to defaults for a new tile."""
        model = self.get_tile_type().model
        orchestrator = self.get_orchestrator()
        draft = orchestrator.get_session_data("config")
        if draft is not None:
            try:
                return model.model_validate(draft)
            except ValidationError:
                pass
        config = model.get_default()
        if draft is None:
            # The user can save the initial preview without editing any fields.
            orchestrator.set_session_data("config", config.model_dump(mode="json"))
        return config

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Save the edit and return the preview plus any requested editor controls."""
        values = request.POST.dict()
        operation = values.get("operation", "")
        config = self.get_config()
        kwargs["new_config"] = config

        if not operation and {"name", "description", "icon"} & values.keys():
            self.persist_tile_metadata(values)
            kwargs["saved_operation"] = "metadata"
            return self.get(request, *args, **kwargs)

        form = None
        try:
            if operation == "set_form":
                form = config.get_form(request, bound=True)
                if form is None:
                    raise ValueError(_("This tile does not accept form edits."))
                if not form.is_valid():
                    return self.get(
                        request, *args, **kwargs, form=form, message_type="error",
                        message=_("Please correct the highlighted fields."),
                    )
                updated = config.apply_form(form)
            else:
                payload = json.loads(values.get("data") or "{}")
                if not isinstance(payload, dict):
                    raise ValueError(_("Tile action data must be a JSON object."))
                updated = config.apply_action(operation, payload)
            self.get_orchestrator().set_session_data("config", updated.model_dump(mode="json"))
            kwargs.update(new_config=updated, saved_operation=operation)
        except ValidationError as error:
            issues = error.errors(include_input=False)
            if form is not None:
                for issue in issues:
                    field = issue["loc"][0] if issue["loc"] else None
                    form.add_error(field if field in form.fields else None, issue["msg"])
                kwargs["form"] = form
            kwargs.update(message=issues[0]["msg"], message_type="error")
        except ValueError as error:
            kwargs.update(message=str(error), message_type="error")
        return self.get(request, *args, **kwargs)
