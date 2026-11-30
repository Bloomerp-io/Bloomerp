"""Open the import page or the export dialog for the dataview model."""

from django.http import QueryDict
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_noop

from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition
from bloomerp.permissions.definition import BloomerpPermission


def import_url(context: DataviewActionContext) -> str | None:
    """Return the configured import page when the requester may open it."""
    from bloomerp.permissions.manager import UserPolicyManager
    from bloomerp.utils.models import get_bulk_upload_view_url

    if not UserPolicyManager(context.request.user).has_global_permission(
        context.model, BloomerpPermission.IMPORT,
    ):
        return None
    try:
        return reverse(get_bulk_upload_view_url(context.model))
    except NoReverseMatch:
        return None


def export_button_attrs(context: DataviewActionContext) -> dict[str, str]:
    """Open the permission-checked export component with the active search and filters."""
    from bloomerp.dataviews.registry import DATAVIEW_REGISTRY

    query = QueryDict(context.querystring, mutable=True)
    renderer = DATAVIEW_REGISTRY.get(getattr(context.preference, "view_type", ""))
    reserved = renderer.renderer_cls.get_reserved_query_params() if renderer else set()
    for name in {"page", "_component_id"} | reserved:
        query.pop(name, None)
    url = reverse("components_export_objects", kwargs={"content_type_id": context.content_type.pk})
    return {
        "hx-get": f"{url}?{query.urlencode()}" if query else url,
        "hx-target": "#export-objects-modal-body",
        "hx-push-url": "false",
        "bloomerp-open-modal": "export-objects-modal",
    }


IMPORT_ACTION = DataviewActionDefinition(
    id="import",
    label=gettext_noop("Import"),
    description="Open the bulk import page for this dataview's model.",
    icon="fa-solid fa-upload",
    get_button_attrs=lambda context: {"href": import_url(context)},
)

EXPORT_ACTION = DataviewActionDefinition(
    id="export",
    label=gettext_noop("Export"),
    description="Choose fields and a file format for exporting records matching this dataview.",
    icon="fa-solid fa-download",
    shortcut="mod+4",
    get_button_attrs=export_button_attrs,
)
