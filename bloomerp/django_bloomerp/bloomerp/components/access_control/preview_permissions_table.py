from functools import reduce
from operator import attrgetter, or_
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.core.paginator import Page, Paginator
from django.db.models import Exists, Model, OuterRef, Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render

from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY
from bloomerp.models import ApplicationField
from bloomerp.models.users.user import AbstractBloomerpUser
from bloomerp.permissions.compilers.django_q_permission_compiler import DjangoQPermissionCompiler
from bloomerp.permissions.definition import BloomerpPermission, PolicyContent
from bloomerp.permissions.manager import PolicyManager, create_permission_str
from bloomerp.router import router

PREVIEW_PAGE_SIZE = 10

FieldMatches = dict[ApplicationField, dict[str, list[str]]]


def _build_preview_queryset(
    model: type[Model],
    content: PolicyContent,
    actor: AbstractBloomerpUser,
) -> tuple[QuerySet[Model], dict[str, str], FieldMatches]:
    """Compile row and field grants by action and annotate matches in one page query."""
    compiler = DjangoQPermissionCompiler(content.access_rules, user=actor, model=model)
    row_actions = {
        action for rule in content.access_rules for row in rule.row_permissions for action in row.permissions
    }
    alias_by_predicate: dict[Q, str] = {}
    aliases_by_action: dict[str, str] = {}
    field_matches: FieldMatches = {}
    row_filters: list[Q] = []

    for action in content.global_permissions:
        if action not in row_actions:
            continue
        compilation = compiler.compile(action)
        predicate = compilation.row_filter
        row_filters.append(predicate)
        aliases_by_action[action] = alias_by_predicate.setdefault(
            predicate, f"_preview_match_{len(alias_by_predicate)}",
        )
        for predicate, fields in compilation.field_filters.items():
            alias = alias_by_predicate.setdefault(
                predicate, f"_preview_match_{len(alias_by_predicate)}",
            )
            for field in fields:
                field_matches.setdefault(field, {}).setdefault(action, []).append(alias)

    queryset = model._default_manager.order_by("pk")
    if not row_filters:
        return queryset.none(), aliases_by_action, field_matches
    row_filter = reduce(or_, dict.fromkeys(row_filters))
    candidate = model._base_manager.filter(pk=OuterRef("pk"))
    annotations = {
        alias: Exists(candidate.filter(predicate))
        for predicate, alias in alias_by_predicate.items()
    }
    return queryset.filter(row_filter).distinct().annotate(**annotations), aliases_by_action, field_matches


def _format_permission_label(permission: str, model: type[Model]) -> str:
    """Format an action while preserving full names such as Bulk Change."""
    return permission.removesuffix(f"_{model._meta.model_name}").replace("_", " ").title()


def _build_preview_rows(
    page: Page,
    model: type[Model],
    row_matches: dict[str, str],
    field_matches: FieldMatches,
    columns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Render field values and actions using only the grants that apply to each row."""
    view = create_permission_str(model, BloomerpPermission.VIEW.value.codename)
    rows = []
    for obj in page.object_list:
        row_permissions = [
            _format_permission_label(action, model)
            for action, alias in row_matches.items()
            if getattr(obj, alias)
        ]
        cells = []
        for column in columns:
            field = column["field"]
            field_permissions = [
                action for action, aliases in field_matches[field].items()
                if any(getattr(obj, alias) for alias in aliases)
            ]
            can_view = view in field_permissions
            labels = [_format_permission_label(action, model) for action in field_permissions]
            cells.append({
                "can_view": can_view,
                "value": getattr(obj, field.field, None) if can_view else None,
                "is_field_type": column["is_field_type"],
                "tooltip_text": "Field actions: " + ", ".join(labels) if labels else "",
            })
        rows.append({"object": obj, "row_permissions": row_permissions, "cells": cells})
    return rows


@router.register(
    path="components/access-control/preview-permissions-table/<int:content_type_id>/",
    name="components_preview_permissions_table",
)
def preview_permissions_table(request: HttpRequest, content_type_id: int) -> HttpResponse:
    """Preview the combined grants of a model policy draft for its administrator."""
    if not request.user.is_superuser:
        raise PermissionDenied
    content_type = get_object_or_404(ContentType, id=content_type_id)
    model = content_type.model_class()
    if model is None:
        return HttpResponseBadRequest("Invalid content type.")

    payload = request.POST if request.method == "POST" else request.GET
    try:
        content = PolicyContent.model_validate_json(payload.get("policy_content_json", "{}"))
        content = PolicyManager.build_content(content_type, content.access_rules, content.global_permissions)
    except (TypeError, ValueError, OverflowError):
        return HttpResponseBadRequest("Invalid policy draft.")

    queryset, row_matches, field_matches = _build_preview_queryset(model, content, request.user)
    preview_columns = [
        {
            "field": field,
            "title": field.title,
            "is_field_type": FIELD_TYPE_REGISTRY.template_context(field.get_field_type()),
        }
        for field in sorted(field_matches, key=attrgetter("field"))
    ]
    paginator = Paginator(queryset, PREVIEW_PAGE_SIZE)
    page_obj = paginator.get_page(payload.get("page", "1"))
    preview_rows = _build_preview_rows(page_obj, model, row_matches, field_matches, preview_columns)

    return render(
        request,
        "components/access_control/preview_permissions_table.html",
        {
            "model_name": model._meta.verbose_name.title(),
            "page_obj": page_obj,
            "page_number": page_obj.number,
            "total_pages": paginator.num_pages,
            "total_count": paginator.count,
            "has_row_rules": bool(row_matches),
            "preview_columns": preview_columns,
            "preview_rows": preview_rows,
            "previous_page_number": page_obj.previous_page_number() if page_obj.has_previous() else None,
            "next_page_number": page_obj.next_page_number() if page_obj.has_next() else None,
        },
    )
