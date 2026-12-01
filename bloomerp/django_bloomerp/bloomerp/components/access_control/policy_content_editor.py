"""Render a model-scoped policy editor for the regular model form."""

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET

from bloomerp.models.application_field import ApplicationField
from bloomerp.permissions.definition import (
    ROW_POLICY_DISALLOWED_FIELD_TYPE_IDS,
    BloomerpPermission,
    PermissionScope,
)
from bloomerp.router import router
from bloomerp.widgets.filter_widget import FilterWidget

@router.register(
    path="components/access-control/policy-content-editor/",
    url_name="components_policy_content_editor",
)
@require_GET
def policy_content_editor(request: HttpRequest) -> HttpResponse:
    """Load the permission choices and filter editor for the selected model."""
    if not request.user.is_superuser:
        raise PermissionDenied
    content_type_id = request.GET.get("content_type", "")
    if not content_type_id.isascii() or not content_type_id.isdecimal():
        return HttpResponseBadRequest("Choose a valid content type.")
    content_type = get_object_or_404(ContentType, pk=content_type_id)
    model = content_type.model_class()
    if model is None:
        return HttpResponseBadRequest("This content type has no installed model.")
    application_fields = list(ApplicationField.get_for_model(model).order_by("field"))
    for field in application_fields:
        field.is_row_policy_allowed = field.field_type not in ROW_POLICY_DISALLOWED_FIELD_TYPE_IDS
    permissions_by_scope: dict[PermissionScope, list[Permission]] = {scope: [] for scope in PermissionScope}
    for permission in Permission.objects.filter(content_type=content_type).order_by("name"):
        for scope in BloomerpPermission.scopes_for_model_codename(permission.codename, model._meta.model_name):
            permissions_by_scope[scope].append(permission)
    return render(
        request,
        "components/access_control/policy_content_editor.html",
        {
            "content_type_id": content_type.pk,
            "global_permissions": permissions_by_scope[PermissionScope.GLOBAL],
            "row_permissions": permissions_by_scope[PermissionScope.ROW],
            "field_permissions": permissions_by_scope[PermissionScope.FIELD],
            "application_fields": application_fields,
            "row_policy_filter_widget": FilterWidget(
                content_type=content_type,
                include_controls=False,
                attrs={"data-max-groups": "1", "data-group-padding": "false"},
            ).render("row_policy_filter", []),
        },
    )
