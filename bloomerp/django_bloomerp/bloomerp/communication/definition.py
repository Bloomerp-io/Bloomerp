"""Extensible inbox folder, item, action and grouping contracts."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Literal, Optional, Type

from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue, SkipValidation

from bloomerp.communication.inbox_sources import (
    InboxEventSource,
    InboxJobSource,
    InboxSignalSource,
)
from bloomerp.filters.definition import Filters
from bloomerp.utils.registry import RegistryDefinition

if TYPE_CHECKING:
    from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
    from bloomerp.models.communication.inbox.inbox_item import InboxItem
    from bloomerp.models.users.user import AbstractBloomerpUser
else:
    # Inbox models import these definitions during model setup.
    AbstractBloomerpUser = InboxFolder = InboxItem = Any

INBOX_ITEMS_TARGET = "inbox-items"
INBOX_ITEM_RENDER_TARGET = "inbox-item-render-target"
INBOX_MESSAGE_TARGET = "inbox-message-target"


def default_query(
    filters: dict[str, str] | None, folder: "InboxFolder", deep: bool
) -> QuerySet["InboxItem"]:
    """Defer the common query implementation to avoid definition import cycles."""
    from bloomerp.communication.common.queries import on_query_default

    return on_query_default(filters, folder, deep)


def default_action(
    request: HttpRequest, target: "InboxItem | InboxFolder"
) -> HttpResponse:
    """Render the existing default informational action response."""
    from bloomerp.utils.requests import render_message

    return render_message(request, "Action executed successfully", "info")


def default_delete(item: "InboxItem", request: HttpRequest) -> None:
    """Delete a local inbox item."""
    item.delete()


def default_mark_as_read(item: "InboxItem", request: HttpRequest) -> None:
    """Persist the local read flag."""
    item.is_read = True
    item.save(update_fields=["is_read"])


class EmptyInboxActionInput(BaseModel):
    """Validate the arguments object for an action with no extra inputs."""

    model_config = ConfigDict(extra="forbid")


@dataclass
class InboxActionDefinition:
    key: str
    name: str
    icon: Optional[str] = None
    is_primary_action: bool = True
    execution_func: Callable[[HttpRequest, "InboxItem | InboxFolder"], HttpResponse] = (
        default_action
    )
    http_method: Literal["get", "post"] = "get"
    target: Literal["modal", "items", "message", "render-item"] = "message"
    availability_func: Optional[Callable[["InboxItem | InboxFolder"], bool]] = None

    # The handler receives an instance of the action's declared Pydantic model.
    structured_execution_func: (
        Callable[["InboxItem | InboxFolder", "AbstractBloomerpUser", Any], JsonValue]
        | None
    ) = None
    structured_input_model: type[BaseModel] = EmptyInboxActionInput
    structured_availability_func: (
        Callable[["InboxItem | InboxFolder", "AbstractBloomerpUser"], bool] | None
    ) = None

    def is_available_for(self, target: "InboxItem | InboxFolder") -> bool:
        """Return whether this action can be used for the selected target."""
        return self.availability_func(target) if self.availability_func else True

    def is_structured_available_for(
        self, target: "InboxItem | InboxFolder", actor: "AbstractBloomerpUser"
    ) -> bool:
        """Check opt-in and action restrictions on an already visible target."""
        return (
            self.structured_execution_func is not None
            and self.is_available_for(target)
            and (
                self.structured_availability_func is None
                or self.structured_availability_func(target, actor)
            )
        )


@dataclass
class InboxItemTypeDefinition:
    # Unique identifier for the inbox item type
    key: str

    # Human-readable name for the inbox item type
    name: str

    # Human-readable plural name
    name_plural: Optional[str] = None

    # Optional icon name for the inbox item type, used in the UI
    icon: Optional[str] = None

    # Optional source model associated with the inbox item type
    source_model: Optional[str] = None

    # Optional callable that takes an InboxItem and returns a string representation. This can be used to customize how the inbox item is displayed.
    on_render: Optional[Callable[["InboxItem", HttpRequest], str]] = None

    # Optional callable that takes an InboxItem and executes a delete action
    on_delete: Optional[Callable[["InboxItem", HttpRequest], None]] = default_delete

    # Optional callable that takes an InboxItem and executes a mark as read action
    on_mark_as_read: Optional[Callable[["InboxItem", HttpRequest], None]] = (
        default_mark_as_read
    )

    # Optional list of actions that can be performed on the inbox item type
    actions: Optional[list[InboxActionDefinition]] = None

    # Optional reader for JSON-compatible details. Readers must preserve read state.
    on_structured_read: (
        Callable[["InboxItem", "AbstractBloomerpUser"], dict[str, JsonValue]] | None
    ) = None

    # Render the supplied content directly beneath the item toolbar.
    renders_own_body: Callable[["InboxItem"], bool] | None = None


@dataclass
class InboxFolderTypeFilterDefinition:
    """An inbox preset combining shared conditions with explicit provider query controls."""

    key: str

    # Human-readable name for the filter
    name: str

    # Shared predicate groups applied to the folder queryset.
    filters: Filters = field(default_factory=list)

    # Provider/query controls, such as the mailbox used for deep search.
    query_params: dict[str, str] = field(default_factory=dict)

    is_subfolder: bool = False
    
    color: str = ""


@dataclass
class InboxItemGroup:
    """One list representative and its related items, without provider body fetching."""

    item: "InboxItem"
    related_items: list["InboxItem"]
    key: str


class InboxFolderTypeDefinition(RegistryDefinition):
    """Describe how a folder type obtains, groups, and displays inbox items.

    Define its item type and optional filters, actions, or sources. The
    persisted folder ID identifies the folder type and is also used when
    registering a source for it.

    <!--START_BLOOMERP_EXAMPLE title="Register a folder for review requests" kind="extension"-->
    Declare the folder and the item type its source will create.

    ```python
    from bloomerp.communication.definition import InboxFolderTypeDefinition, InboxItemTypeDefinition
    from bloomerp.communication.registry import INBOX_FOLDER_REGISTRY

    reviews = InboxFolderTypeDefinition(
        id="example_reviews",
        name="Reviews",
        description="Review requests generated by the project.",
        icon="fa-solid fa-clipboard-check",
        item_type=InboxItemTypeDefinition(key="example_review", name="Review request"),
    )
    INBOX_FOLDER_REGISTRY.register("EXAMPLE_REVIEWS", reviews)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Add an unread preset for a folder" kind="extension"-->
    Use a filter on the inbox item’s read state. The preset appears among the
    folder’s filters.

    ```python
    from bloomerp.communication.definition import InboxFolderTypeDefinition, InboxFolderTypeFilterDefinition
    from bloomerp.communication.registry import INBOX_FOLDER_REGISTRY
    from bloomerp.filters.definition import Filter, FilterCondition

    announcements = InboxFolderTypeDefinition(
        id="example_announcements",
        name="Announcements",
        filters=[
            InboxFolderTypeFilterDefinition(
                key="unread",
                name="Unread",
                filters=[
                    Filter(
                        connector="AND",
                        conditions=[FilterCondition(field_path="is_read", lookup_id="equals", value=False)],
                    ),
                ],
            ),
        ],
    )
    INBOX_FOLDER_REGISTRY.register("EXAMPLE_ANNOUNCEMENTS", announcements)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    _positional_fields = (
        "id",
        "name",
        "description",
        "item_type",
        "icon",
        "filters",
        "source_model",
        "actions",
        "on_query",
        "is_aggregate",
        "aggregate_func",
        "is_default",
        "default_sources",
        "on_group",
    )

    id: str = Field(description="Stable ID identifying this folder type.")

    name: str = Field(description="Folder type name shown to users.")

    description: Optional[str] = Field(default=None, description="Summary of the folder type's purpose.")

    item_type: Optional[InboxItemTypeDefinition] = Field(
        default=None,
        description="Definition used to render and act on items in the folder.",
    )

    icon: Optional[str] = Field(default=None, description="Icon shown for the folder type.")

    filters: Optional[
        list[InboxFolderTypeFilterDefinition]
        | Callable[["InboxFolder"], list[InboxFolderTypeFilterDefinition]]
    ] = Field(
        default=None,
        description="Declared or computed inbox filter presets.",
    )

    source_model: Optional[str] = Field(
        default=None,
        description="Django model label for the original records, when applicable.",
    )

    actions: Optional[list[InboxActionDefinition]] = Field(
        default=None,
        description="Actions available at the folder level.",
    )

    on_query: Callable[[dict[str, str], "InboxFolder", bool], QuerySet["InboxItem"]] = Field(
        default=default_query,
        description="Callback used to query the folder's items.",
    )

    is_aggregate: bool = Field(
        default=False,
        description="Whether this folder combines items from other folders.",
    )

    aggregate_func: Optional[Callable[["InboxFolder"], QuerySet["InboxFolder"]]] = Field(
        default=None,
        description="Callback that builds the aggregate item queryset.",
    )

    is_default: bool = Field(
        default=False,
        description="Whether Bloomerp offers this type for default folder creation.",
    )

    default_sources: Optional[
        SkipValidation[list[InboxSignalSource | InboxJobSource | InboxEventSource]]
    ] = Field(
        default=None,
        description="Jobs, events, or signals that contribute to folders of this type.",
    )

    # The related queryset is already access-scoped by the caller.
    on_group: Optional[
        Callable[[list["InboxItem"], QuerySet["InboxItem"]], list[InboxItemGroup]]
    ] = Field(
        default=None,
        description="Optional callback that groups related items in a folder's list.",
    )

    def resolve_filters(
        self, folder: "InboxFolder"
    ) -> list[InboxFolderTypeFilterDefinition]:
        """Resolve static or folder-specific filters."""
        if not self.filters:
            return []
        if callable(self.filters):
            return self.filters(folder) or []
        return self.filters

    def get_source_model_class(self) -> Optional[Type[Model]]:
        """
        Retrieves the source model class associated with the inbox type.

        Returns:
            Type[Model]: The source model class if defined, otherwise None.
        """
        if self.source_model:
            from django.apps import apps

            return apps.get_model(self.source_model)
        return None

    def get_item_type(self) -> Optional[InboxItemTypeDefinition]:
        """
        Retrieves the InboxItemTypeDefinition associated with this inbox type.

        Returns:
            InboxItemTypeDefinition: The definition of the inbox item type if defined, otherwise None.
        """
        return self.item_type
