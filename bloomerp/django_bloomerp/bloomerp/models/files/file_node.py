"""Store immutable file content independently of its business-record references."""

from __future__ import annotations

import json
import mimetypes
from pathlib import PurePath
from typing import Any, ClassVar, Literal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import connections, models, router, transaction
from django.db.models import Model, QuerySet
from django.http import HttpResponse, HttpResponseNotAllowed, QueryDict
from django.urls import get_script_prefix, resolve, reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from pydantic import ValidationError as PydanticValidationError

from bloomerp.actions import OBJECT_ACTION_REGISTRY, ObjectActionDefinition
from bloomerp.actions.builtins import request_for_form_view
from bloomerp.actions.definition import ObjectActionContext
from bloomerp.actions.registry import DEFAULT_DATAVIEW_ACTION_LAYOUT
from bloomerp.dataviews.file_browser.config import FileBrowserDataview
from bloomerp.files.definition import FileNodeMetaData
from bloomerp.files.querysets import FileIntegrityQuerySet
from bloomerp.models import BloomerpModel
from bloomerp.models.application_field import ApplicationField
from bloomerp.models.definition import (
    BloomerpModelConfig,
    ModelViewSettings,
    SearchSettings,
)
from bloomerp.models.files.file_reference import FileReference
from bloomerp.modules.file_management import FileManagement


def _can_view_file_node(context: ObjectActionContext) -> bool:
    """Show the preview action only for readable file nodes with content."""
    from bloomerp.files.access import FileAccessManager

    return isinstance(context.object, FileNode) and FileAccessManager(
        context.request.user,
    ).can_read_file_node(context.object)


def _can_change_file_node(context: ObjectActionContext) -> bool:
    """Show node-wide rename and move actions only when every usage permits changes."""
    from bloomerp.files.access import FileAccessManager

    file = context.object
    return (
        isinstance(file, FileNode)
        and file.kind == "FILE"
        and FileAccessManager(context.request.user).can_mutate_file_node(file)
    )


def _can_delete_file_node(context: ObjectActionContext) -> bool:
    """Offer deletion only for unused files whose bytes the requester may remove."""
    from bloomerp.files.access import FileAccessManager
    from bloomerp.permissions.definition import BloomerpPermission

    file = context.object
    return (
        isinstance(file, FileNode)
        and file.kind == "FILE"
        and not file.references.exists()
        and not file.ai_artifacts.exists()
        and FileAccessManager(context.request.user).can_mutate_file_node(
            file, BloomerpPermission.DELETE
        )
    )


def _can_prepare_sign(context: ObjectActionContext) -> bool:
    """Offer the signing wizard for readable PDFs when request creation is allowed."""
    from bloomerp.document_signing.access import can_create_request
    from bloomerp.permissions.manager import UserPolicyManager

    file = context.object
    return (
        isinstance(file, FileNode)
        and file.kind == "FILE"
        and file.metadata.extension == "pdf"
        and _can_view_file_node(context)
        and can_create_request(UserPolicyManager(context.request.user))
    )


def _render_file_action_component(
    context: ObjectActionContext,
    url_name: str,
    *,
    query: QueryDict,
    route_kwargs: dict[str, str] | None = None,
) -> HttpResponse:
    """Open an existing component with its own route and the supplied action parameters."""
    if context.request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    urlconf = getattr(context.request, "urlconf", None)
    url = reverse(url_name, urlconf=urlconf, kwargs=route_kwargs)
    request = request_for_form_view(context.request, url, query)
    request.path_info = "/" + url.removeprefix(get_script_prefix()).lstrip("/")
    match = resolve(request.path_info, urlconf=urlconf)
    request.resolver_match = match
    return match.func(request, *match.args, **match.kwargs)


def _open_file_component(context: ObjectActionContext, url_name: str) -> HttpResponse:
    """Pass the selected file ID to a component that addresses the file in its route."""
    return _render_file_action_component(
        context, url_name, query=QueryDict(), route_kwargs={"file_id": str(context.object.pk)},
    )


def _open_file_email(context: ObjectActionContext) -> HttpResponse:
    """Open the existing email composer with this file selected as an attachment."""
    query = QueryDict(mutable=True)
    query["object_references"] = json.dumps({
        "manual": [{"kind": "file", "target_id": str(context.object.pk)}],
        "fields": {},
    })
    return _render_file_action_component(context, "components_new_email", query=query)


def _file_modal_attrs(title: str, size: Literal["md", "full"] = "md") -> dict[str, str]:
    """Load the component into the shared modal with its configured title and size."""
    return {
        "hx-target": "#bloomerp-general-use-modal-body",
        "hx-push-url": "false",
        "bloomerp-open-modal": "bloomerp-general-use-modal",
        "bloomerp-set-modal-title-for": "bloomerp-general-use-modal",
        "bloomerp-set-modal-title-to": title,
        "bloomerp-set-modal-size-to": size,
    }


FILE_NODE_CONFIG = BloomerpModelConfig(
    module=FileManagement,
    description="Stored files and folders managed by Bloomerp.",
    model_view_settings=ModelViewSettings(
        default_dataviews=[FileBrowserDataview()],
        dataview_actions=[
            action_id for action_id in DEFAULT_DATAVIEW_ACTION_LAYOUT if action_id != "add"
        ],
    ),
    string_search_settings=SearchSettings(string_search_fields=["name"]),
)


def file_node_upload_to(instance: FileNode, filename: str) -> str:
    """Give new content a UUID-based key independent of names and folder moves."""
    return f"bloomerp/files/{instance.pk}{PurePath(filename).suffix.lower()}"


class FileNode(BloomerpModel):
    """Represent one folder or one immutable stored file.

    A file node owns the stored bytes. A folder node organizes other nodes.
    Use a FileReference when an application record needs to link to a file.

    <!--START_BLOOMERP_EXAMPLE title="Store a file" kind="usage"-->
    Use Django's `ContentFile` when the content is already in memory.

    ```python
    from django.core.files.base import ContentFile

    from bloomerp.models.files.file_node import FileNode

    file = FileNode.objects.create(
        name="launch-checklist.txt",
        kind=FileNode.FileNodeKind.FILE,
        content=ContentFile(b"Reserve the venue", name="launch-checklist.txt"),
    )
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Move a file into a nested folder" kind="usage"-->
    Use the saved `file` from the previous example. Create the parent folders
    first, then update the file's parent. The file keeps its storage key and
    existing record attachments when it moves.

    ```python
    from bloomerp.models.files.file_node import FileNode

    projects = FileNode.objects.create(name="Projects", kind=FileNode.FileNodeKind.FOLDER)
    launch = FileNode.objects.create(
        name="Launch",
        kind=FileNode.FileNodeKind.FOLDER,
        parent=projects,
    )

    file.parent = launch
    file.save(update_fields=["parent"])
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Read a file's cached metadata" kind="usage"-->
    Use `file.metadata` to display file details without opening the stored
    content. The original upload name remains available if the display name
    changes. The size is in bytes and can be unknown for older files.

    ```python
    metadata = file.metadata
    print(metadata.original_filename, metadata.mime_type, metadata.size)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    class Meta(BloomerpModel.Meta):
        db_table = "bloomerp_file_node"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(
                    models.Q(kind="FILE", content__isnull=False) & ~models.Q(content="")
                    | models.Q(kind="FOLDER")
                    & (models.Q(content__isnull=True) | models.Q(content=""))
                ),
                name="file_node_kind_content_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(parent=models.F("pk")),
                name="file_node_not_own_parent",
            ),
        ]

    class FileNodeKind(models.TextChoices):
        FILE = "FILE", _("File")
        FOLDER = "FOLDER", _("Folder")

    bloomerp_config = FILE_NODE_CONFIG
    integrity_fields: ClassVar[frozenset[str]] = frozenset(
        {"id", "pk", "kind", "content", "parent", "parent_id"}
    )
    objects = FileIntegrityQuerySet.as_manager()
    avatar = None
    name = models.CharField(max_length=255)
    kind = models.CharField(choices=FileNodeKind.choices, max_length=9)
    content = models.FileField(
        null=True, blank=True, upload_to=file_node_upload_to, max_length=255
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
    )
    meta = models.JSONField(default=dict, blank=True)

    def clean(self) -> None:
        """Validate node shape, immutable content, and an acyclic folder-only ancestry."""
        super().clean()
        database = self._state.db or router.db_for_write(type(self), instance=self)
        nodes = type(self)._base_manager.using(database)
        if self.kind == self.FileNodeKind.FILE and not self.content:
            raise ValidationError({"content": _("A file node requires content.")})
        if self.kind == self.FileNodeKind.FOLDER and self.content:
            raise ValidationError(
                {"content": _("A folder cannot contain file content.")}
            )
        previous = nodes.filter(pk=self.pk).values("kind", "content").first()
        if previous is not None:
            if previous["kind"] != self.kind:
                raise ValidationError({"kind": _("A node's kind cannot be changed.")})
            if (previous["content"] or "") != (self.content.name or "") or (
                self.content and not self.content._committed
            ):
                raise ValidationError(
                    {"content": _("File content is immutable; create a new file node.")}
                )
        seen = {self.pk}
        parent_id = self.parent_id
        while parent_id is not None:
            if parent_id in seen:
                raise ValidationError({"parent": _("Folder cycles are not allowed.")})
            seen.add(parent_id)
            parent = nodes.filter(pk=parent_id).values("kind", "parent_id").first()
            if parent is None or parent["kind"] != self.FileNodeKind.FOLDER:
                raise ValidationError(
                    {"parent": _("The parent must be an existing folder.")}
                )
            parent_id = parent["parent_id"]

    @property
    def metadata(self) -> FileNodeMetaData:
        """Read the typed metadata snapshot without consulting file storage."""
        return FileNodeMetaData.model_validate(self.meta)

    def populate_metadata(self) -> None:
        """Capture upload facts once and reuse cached facts for immutable content."""
        try:
            metadata = self.metadata
            if self.kind == self.FileNodeKind.FOLDER:
                self.meta = FileNodeMetaData(**(metadata.model_extra or {})).model_dump(
                    mode="json", exclude_none=True
                )
                return
            fresh_upload = not self.content._committed
            filename = (
                PurePath(self.content.name).name
                if fresh_upload or not metadata.original_filename
                else metadata.original_filename
            )
            size = metadata.size
            if fresh_upload or size is None:
                try:
                    # Unsaved uploads supply their own size; legacy keys need one stat.
                    size = self.content.size
                except FileNotFoundError:
                    # Preserve missing legacy keys without misreporting zero-byte files.
                    size = None
            mime_type, encoding = mimetypes.guess_type(filename)
            self.meta = FileNodeMetaData.model_validate(
                {
                    **metadata.model_dump(),
                    "size": size,
                    "original_filename": filename,
                    "extension": PurePath(filename).suffix.lstrip(".").lower(),
                    "mime_type": mime_type or "application/octet-stream",
                    "content_encoding": encoding,
                }
            ).model_dump(mode="json", exclude_none=True)
        except PydanticValidationError as error:
            raise ValidationError({"meta": str(error)}) from error

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Validate node writes and persist cached content facts alongside the node."""
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if not update_fields:
                return
            kwargs["update_fields"] = update_fields | {"meta"}
        database = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        self._state.db = database
        with transaction.atomic(using=database):
            if (
                self.kind == self.FileNodeKind.FOLDER
                and connections[database].vendor == "postgresql"
            ):
                # One transaction lock prevents concurrent opposing moves forming a cycle.
                with connections[database].cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [18420, 1])
            if not self.name and self.content:
                self.name = PurePath(self.content.name).name
            self.full_clean()
            self.populate_metadata()
            super().save(*args, **kwargs)

    def __str__(self) -> str:
        """Display the user-facing file or folder name."""
        return self.name

    def get_references(self, models: list[type[Model]] | None = None) -> QuerySet[FileReference]:
        """Return file usages, optionally limited to model types; callers enforce target access."""
        references = self.references.all()
        if models is not None:
            content_types = ContentType.objects.get_for_models(*models)
            references = references.filter(
                content_type_id__in=[item.pk for item in content_types.values()]
            )
        return references

    def create_reference(
        self, object: Model, field: ApplicationField | None = None
    ) -> FileReference:
        """Link a saved record or attachment field, reusing an existing reference.

        Callers authorize the target; FileReference validates the association.
        """
        if (
            self._state.adding
            or self.pk is None
            or object._state.adding
            or object.pk is None
        ):
            raise ValidationError(_("Save the file and referenced record first."))
        database = self._state.db or router.db_for_write(FileReference, instance=self)
        if object._state.db != database or (
            field is not None and field._state.db != database
        ):
            raise ValidationError(_("File references must use the same database."))
        reference, _created = FileReference.objects.using(database).get_or_create(
            file=self,
            content_type=ContentType.objects.db_manager(database).get_for_model(object),
            object_id=str(object.pk),
            application_field=field,
            occurrence_id=None,
        )
        return reference


for file_action in (
    ObjectActionDefinition(
        models=FileNode,
        id="view_file",
        methods=("GET",),
        label=gettext_noop("View"),
        description="Preview the file in the shared drawer.",
        is_visible=_can_view_file_node,
        execute=lambda context: _open_file_component(context, "components_preview_file"),
        get_button_attrs=lambda context: {
            "hx-target": "#bloomerp-general-use-drawer-body",
            "hx-push-url": "false",
            "bloomerp-open-drawer": "bloomerp-general-use-drawer",
            "bloomerp-set-drawer-title-for": "bloomerp-general-use-drawer",
            "bloomerp-set-drawer-title-to": gettext("File preview"),
            "bloomerp-set-drawer-size-to": "xl",
        },
    ),
    ObjectActionDefinition(
        models=FileNode,
        id="email",
        methods=("GET",),
        label=gettext_noop("Email"),
        description="Open the email composer with the file attached.",
        is_visible=_can_view_file_node,
        execute=_open_file_email,
        get_button_attrs=lambda context: _file_modal_attrs(gettext("New email"), size="full"),
    ),
    ObjectActionDefinition(
        models=FileNode,
        id="rename_file",
        methods=("GET",),
        label=gettext_noop("Rename"),
        description="Open the form for changing the file's display name.",
        is_visible=_can_change_file_node,
        execute=lambda context: _open_file_component(context, "components_files_rename"),
        get_button_attrs=lambda context: _file_modal_attrs(gettext("Rename file")),
    ),
    ObjectActionDefinition(
        models=FileNode,
        id="move_file",
        methods=("GET",),
        label=gettext_noop("Move"),
        description="Open the form for moving the file to another folder.",
        is_visible=_can_change_file_node,
        execute=lambda context: _open_file_component(context, "components_files_move"),
        get_button_attrs=lambda context: _file_modal_attrs(gettext("Move file")),
    ),
    ObjectActionDefinition(
        models=FileNode,
        id="delete_file",
        methods=("GET",),
        label=gettext_noop("Delete"),
        description="Open the confirmation for deleting an unused file.",
        is_visible=_can_delete_file_node,
        execute=lambda context: _open_file_component(context, "components_files_delete"),
        get_button_attrs=lambda context: _file_modal_attrs(gettext("Delete file")),
    ),
    ObjectActionDefinition(
        models=FileNode,
        id="sign_file",
        methods=("GET",),
        label=gettext_noop("Sign"),
        description="Open the signing wizard for this PDF.",
        is_visible=_can_prepare_sign,
        execute=lambda context: _open_file_component(context, "components_document_signing_wizard"),
        get_button_attrs=lambda context: _file_modal_attrs(gettext("Sign document"), size="full"),
    ),
):
    OBJECT_ACTION_REGISTRY.register(file_action.id, file_action)
