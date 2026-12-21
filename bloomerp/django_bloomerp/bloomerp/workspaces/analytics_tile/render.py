import json
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _

from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.services.sql_services import DatabaseTable
from bloomerp.widgets.foreign_field_widget import ForeignFieldWidget
from bloomerp.workspaces.analytics_tile.model import (
    AnalyticsTileConfig,
    AnalyticsTileType,
    get_field_options_form_factory,
    get_filters_from_query,
    is_field_definition_allowed,
    options_form_factory,
)
from bloomerp.workspaces.analytics_tile.utils import get_primitive_field_icon
from bloomerp.workspaces.base import BaseTileRenderer


class AnalyticsTileRenderer(BaseTileRenderer):
    @classmethod
    def render(cls, config: AnalyticsTileConfig, request: HttpRequest) -> str:
        """Render the selected visualization once its field slots are configured."""
        analytics_tile_type = AnalyticsTileType.from_key(config.type)
        add_fields_message = "<p>Add fields to render</p>"

        if not config.fields:
            return add_fields_message
        
        return analytics_tile_type.render_cls.render(config, request)


class ChoiceSourceModelWidget(ForeignFieldWidget):
    """Show the model's display name in the compact analytics filter editor."""

    def get_context(self, name: str, value: Any, attrs: dict[str, Any] | None) -> dict[str, Any]:
        """Keep model search identifiers while shortening the selected model label."""
        context = super().get_context(name, value, attrs)
        if isinstance(value, ContentType):
            context["selected_labels_json"] = json.dumps([str(value.name)])
        return context


def _choice_fields(request: HttpRequest, content_type: ContentType | None) -> list[tuple[str, str]]:
    """List accessible text fields whose declared choices can label a SQL column."""
    model = content_type.model_class() if content_type else None
    if model is None:
        return []
    names = {
        field.name: field for field in model._meta.fields
        if isinstance(field, models.CharField) and field.choices
    }
    accessible = UserPolicyManager(request.user).get_accessible_fields(
        content_type, BloomerpPermission.VIEW,
    ).filter(field__in=names).order_by("field").values_list("field", flat=True)
    return [(f"{model._meta.label}.{name}", str(names[name].verbose_name)) for name in accessible]


def _choice_source_pickers(request: HttpRequest, config: AnalyticsTileConfig) -> dict[str, dict[str, Any]]:
    """Initialize each text column's model picker and restore its selected field."""
    text_filters = [item for item in config.filters or [] if item.type == "text"]
    if not text_filters:
        return {}
    allowed = UserPolicyManager(request.user).get_accessible_content_types(BloomerpPermission.VIEW)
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
        choices = _choice_fields(request, model)
        result[item.field] = {
            "model": picker.render(f"choice_model_{index}", model),
            "choices": choices,
            "selected": f"{model.model_class()._meta.label}.{source.field}" if model else None,
        }
    return result


def analytics_builder_context(
    config: AnalyticsTileConfig, request: HttpRequest, state: dict[str, Any],
) -> dict[str, Any] | HttpResponse:
    """Prepare analytics controls or refresh the dependent choice selector."""
    if "choice_model" in request.GET:
        pk = request.GET["choice_model"]
        allowed = UserPolicyManager(request.user).get_accessible_content_types(BloomerpPermission.VIEW)
        model = allowed.filter(pk=pk).first() if pk.isdecimal() and len(pk) <= 18 else None
        response = render(request, "components/workspaces/tiles/builders/choice_fields.html", {
            "choices": _choice_fields(request, model),
        })
        if model and model.model_class():
            response["X-Choice-Model-Label"] = json.dumps(str(model.name))
        return response

    extra_context: dict[str, Any] = {}
    tile_type_definition = AnalyticsTileType.from_key(config.type)

    output_table = DatabaseTable(**state["output_table"])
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
    extra_context["choice_source_pickers"] = _choice_source_pickers(request, config)
    extra_context["available_filters"] = get_filters_from_query(output_table, config.query)
    return extra_context
