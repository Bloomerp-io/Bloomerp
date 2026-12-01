"""Built-in actions declared using the shared action definitions."""

from copy import copy
from typing import Literal
from urllib.parse import urlencode

from django.db.models import Model
from django.http import HttpRequest, QueryDict

from bloomerp.filters.definition import Filters
from bloomerp.permissions.definition import BloomerpPermission


def can_add_model(request: HttpRequest, model: type[Model]) -> bool:
    """Reuse a model's add permission across actions rendered in one request."""
    from bloomerp.permissions.manager import UserPolicyManager

    cache = getattr(request, "_bloomerp_action_add_permissions", None)
    if cache is None:
        cache = {}
        request._bloomerp_action_add_permissions = cache
    if model not in cache:
        cache[model] = UserPolicyManager(request.user).has_global_permission(
            model, BloomerpPermission.ADD,
        )
    return cache[model]


def request_for_form_view(request: HttpRequest, path: str, query: QueryDict) -> HttpRequest:
    """Keep the form's submission URL pointed at the view that handles its POST."""
    form_request = copy(request)
    form_request.path = path
    form_request.path_info = path
    form_request.GET = query
    form_request.META = {**request.META, "QUERY_STRING": query.urlencode()}
    return form_request


def modal_action_attrs(url: str, title: str, size: str = "md") -> dict[str, str]:
    """Load an existing view into the shared action modal."""
    return {
        "hx-get": url,
        "hx-target": "#bloomerp-general-use-modal-body",
        "hx-push-url": "false",
        "bloomerp-open-modal": "bloomerp-general-use-modal",
        "bloomerp-set-modal-title-for": "bloomerp-general-use-modal",
        "bloomerp-set-modal-title-to": title,
        "bloomerp-set-modal-size-to": size,
    }


def dataview_action_url(
    model: type[Model], filters: Filters | None = None, *, standalone: bool = False,
) -> str:
    """Address an embedded dataview with its initial filters."""
    from django.contrib.contenttypes.models import ContentType
    from django.urls import reverse

    from bloomerp.dataviews.definition import DATAVIEW_PAGE_PARAM
    from bloomerp.filters.parser import serialize_filter_query_params

    content_type = ContentType.objects.get_for_model(model)
    url = reverse("components_dataview", kwargs={"content_type_id": content_type.pk})
    query = serialize_filter_query_params(filters, shorthand=True)
    if standalone:
        query[DATAVIEW_PAGE_PARAM] = "true"
    return f"{url}?{urlencode(query)}" if query else url



def navigation_action_attrs(url: str, target: Literal["main", "modal", "drawer"], title: str, size: str) -> dict[str, str]:
    """Open an existing route in the main content or shared overlay."""
    if target == "main":
        return {"hx-get": url, "hx-target": "#main-content", "hx-push-url": "true"}
    if target == "modal":
        return modal_action_attrs(url, title, size)
    if target == "drawer":
        return {
            "hx-get": url, "hx-target": "#bloomerp-general-use-drawer-body", "hx-push-url": "false",
            "bloomerp-open-drawer": "bloomerp-general-use-drawer",
            "bloomerp-set-drawer-title-for": "bloomerp-general-use-drawer",
            "bloomerp-set-drawer-title-to": title, "bloomerp-set-drawer-size-to": size,
        }
    raise ValueError(f"Invalid action target: {target!r}")
