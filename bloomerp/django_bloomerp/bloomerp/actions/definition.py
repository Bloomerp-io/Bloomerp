from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any, Literal

from django.contrib.contenttypes.models import ContentType
from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field
from pydantic.dataclasses import dataclass

from bloomerp.filters.definition import Filters
from bloomerp.utils.callables import ModelSelector, model_matches_selector
from bloomerp.utils.registry import RegistryDefinition


@dataclass(frozen=True, config=ConfigDict(arbitrary_types_allowed=True))
class DataviewActionContext:
    """Describe the accessible collection and selection for a dataview action."""

    request: HttpRequest
    model: type[Model]
    content_type: ContentType
    preference: Any
    queryset: QuerySet
    querystring: str = ""
    filters: Filters = Field(default_factory=list)
    selected_ids: list[str] = Field(default_factory=list)
    component_args: dict[str, str] = Field(default_factory=dict)
    render_id: str | None = None
    create_url: str | None = None


@dataclass(frozen=True, config=ConfigDict(arbitrary_types_allowed=True))
class ObjectActionContext:
    """Identify the action's record, surface, and optional originating dataview."""

    request: HttpRequest
    model: type[Model]
    content_type: ContentType
    object: Model
    dataview: DataviewActionContext | None = None

    def execution_url(self, action_id: str) -> str:
        """Route buttons and follow-up submissions through the same record access checks."""
        from bloomerp.services.action_services import with_dataview_context

        url = reverse("components_objects_actions", kwargs={
            "content_type_id": self.content_type.pk, "object_id": str(self.object.pk), "action_id": action_id,
        })
        return with_dataview_context(url, self.dataview, record_action=True) if self.dataview else url

    @property
    def surface(self) -> Literal["detail", "dataview_item"]:
        """Identify whether the action is displayed on a detail page or dataview row."""
        return "detail" if self.dataview is None else "dataview_item"

    @property
    def button_size(self) -> Literal["xs", "sm"]:
        """Return the standard button size for the record's view."""
        return "sm" if self.dataview is None else "xs"


ObjectActionId = Annotated[str, Field(min_length=1)]
type ActionQueryValue = str | int | float | bool
type ActionQueryParams = Mapping[str, ActionQueryValue | Sequence[ActionQueryValue]]
ActionMethod = Literal["GET", "POST"]


class ActionGroup(BaseModel):
    """Configure a dropdown trigger for a group of actions."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, description="Stable identifier for the dropdown.")
    label: str | None = Field(default=None, description="Visible label for the dropdown trigger.")
    icon: str | None = Field(default=None, description="Font Awesome icon for the dropdown trigger.")
    shortcut: str | None = Field(default=None, description="Optional keyboard shortcut for the dropdown.")


class ObjectActionGroup(ActionGroup):
    """Place registered record actions and subgroups in a dropdown."""

    actions: "list[ObjectActionId | ObjectActionGroup]" = Field(
        description="Registered action IDs and subgroups in display order.",
    )


class DataviewActionGroup(ActionGroup):
    """Place registered toolbar actions in a dropdown."""

    actions: list[str] = Field(description="Registered toolbar action IDs in display order.")


class ObjectActionSettings(BaseModel):
    """Configure the record actions displayed by a model view."""

    actions: list[ObjectActionId | ObjectActionGroup] | None = Field(
        default=None,
        description=(
            "Registered object action IDs and dropdown groups in display order. "
            "Omit or set to None to include the built-in actions and registered actions matching this model. "
            "An explicit list controls membership and order. An empty list hides all record actions."
        ),
    )

    def get_action_layout(self) -> list[ObjectActionId | ObjectActionGroup]:
        """Return the configured layout or build it from the current registry."""
        if self.actions is not None:
            return self.actions

        from bloomerp.actions.registry import get_default_object_action_layout

        return get_default_object_action_layout()


class BaseActionDefinition[ActionContext](RegistryDefinition):
    """Describe how to display and optionally execute an action."""

    id: str = Field(min_length=1, description="Stable ID used in action configuration.")
    models: ModelSelector = Field(
        default="__all__",
        description=(
            "Model scope. Use a Django model class, a list of classes, '__all__', "
            "or a zero-argument callable returning one of those selectors. Use None or an empty list for no models."
        ),
    )
    methods: tuple[ActionMethod, ...] = Field(
        default=("GET", "POST"),
        min_length=1,
        description="Allowed HTTP methods. The first is used by the action button.",
    )
    method: ActionMethod | None = Field(
        default=None,
        description="Legacy single-method override for existing action definitions.",
    )
    description: str = Field(
        default="",
        description="The description of the action.",
    )
    label: str | None = Field(
        default=None,
        description="Optional label for the action.",
    )
    icon: str | None = Field(
        default=None,
        description="Optional Font Awesome icon for the action.",
    )
    shortcut: str | None = Field(
        default=None,
        description=(
            "Optional keyboard shortcut, such as 'alt+arrowright' (Alt + Right Arrow), "
            "or a sequence like 'k then p'."
        ),
    )
    get_button_attrs: Callable[[ActionContext], dict[str, Any]] = Field(
        default=lambda context: {},
        description="Return additional HTML attributes for the default action button.",
    )
    get_query_params: Callable[[ActionContext], ActionQueryParams] | None = Field(
        default=None,
        description=(
            "Return query parameters for the default action button's URL. A sequence gives repeated values. "
            "Object actions add no extra parameters by default. Dataview HTMX actions use live filters and "
            "selection by default. For a custom HTMX URL, supply a callback to use its own query parameters, "
            "or return an empty mapping to leave the URL as supplied. Registered action handlers still "
            "receive their source dataview context."
        ),
    )
    is_visible: Callable[[ActionContext], bool] = Field(
        default=lambda context: True,
        description="Determine whether to show the action in the current context.",
    )
    execute: Callable[[ActionContext], HttpResponse | StreamingHttpResponse | None] | None = Field(
        default=None,
        description="Handler for an action request. HTML-only controls can omit it.",
    )
    success_message: str | None = Field(
        default=None, description="Message shown when the handler returns no response.",
    )
    refresh_on_success: Literal["item", "dataview"] | None = Field(
        default=None, description="Refresh the originating record or dataview when the handler returns no response.",
    )
    render: Callable[[ActionContext, Mapping[str, Any]], str] | None = Field(
        default=None,
        description=(
            "Return an HTML fragment using the action context and surrounding template context. "
            "The template context includes the current definition under 'action'."
        ),
    )

    def applies_to_model(self, model: type[Model]) -> bool:
        """Check model applicability using the same selector as the router."""
        return model_matches_selector(model, self.models)

    def get_allowed_methods(self) -> tuple[ActionMethod, ...]:
        """Return the permitted methods in button request order."""
        return (self.method,) if self.method else self.methods


class ObjectActionDefinition(BaseActionDefinition[ObjectActionContext]):
    """Describe an action for a record on its detail page or in a dataview.

    Callbacks receive the request, model, content type, and accessible record
    in `ObjectActionContext`. For a row action, `context.dataview` also contains
    the originating dataview. Register the definition using its ID as the key.

    <!--START_BLOOMERP_EXAMPLE title="Show the record ID" kind="extension"-->
    Models with an unset action layout include matching registered actions automatically.

    ```python
    from django.http import HttpResponse

    from bloomerp.actions import OBJECT_ACTION_REGISTRY
    from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition
    from bloomerp.utils.requests import render_message


    def show_record_id(context: ObjectActionContext) -> HttpResponse:
        '''Show the primary key of the current record.'''
        return render_message(context.request, f"Record ID: {context.object.pk}", "info")


    show_id = ObjectActionDefinition(
        id="example-show-record-id",
        label="Show record ID",
        description="Display the primary key of the current record.",
        execute=show_record_id,
    )
    OBJECT_ACTION_REGISTRY.register(show_id.id, show_id)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Open a workspace in a new tab" kind="extension"-->
    Set `models` to the model that supplies the destination URL.

    ```python
    from bloomerp.actions import OBJECT_ACTION_REGISTRY
    from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition
    from bloomerp.models.workspaces import Workspace


    def workspace_link(context: ObjectActionContext) -> dict[str, str]:
        '''Return the attributes for an ordinary link to the workspace.'''
        return {"href": context.object.get_absolute_url(), "target": "_blank", "rel": "noopener"}


    open_workspace = ObjectActionDefinition(
        id="example-open-workspace-tab",
        label="Open in new tab",
        description="Open this workspace in a new browser tab.",
        models=Workspace,
        get_button_attrs=workspace_link,
    )
    OBJECT_ACTION_REGISTRY.register(open_workspace.id, open_workspace)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """


class DataviewActionDefinition(BaseActionDefinition[DataviewActionContext]):
    """Describe an action for a dataview and its current selection.

    `DataviewActionContext` includes the request, model, active preference,
    filtered queryset, and selected IDs. Execution receives a queryset scoped
    to the current view and a selection limited to accessible matching rows.
    Register the definition using its ID as the key.

    <!--START_BLOOMERP_EXAMPLE title="Count matching records" kind="extension"-->
    Add `example-count-records` to `ModelViewSettings.dataview_actions` to count
    the records in the active search and filters.

    ```python
    from django.http import HttpResponse

    from bloomerp.actions import DATAVIEW_ACTION_REGISTRY
    from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition
    from bloomerp.utils.requests import render_message


    def count_records(context: DataviewActionContext) -> HttpResponse:
        '''Report the number of accessible records matching the current view.'''
        count = context.queryset.count()
        return render_message(context.request, f"{count} matching records", "info")


    def count_button_attrs(context: DataviewActionContext) -> dict[str, str]:
        '''Display the count in the action response area.'''
        return {"hx-target": "#object-actions-target"}


    show_count = DataviewActionDefinition(
        id="example-count-records",
        label="Count records",
        description="Count records matching the active dataview.",
        execute=count_records,
        get_button_attrs=count_button_attrs,
    )
    DATAVIEW_ACTION_REGISTRY.register(show_count.id, show_count)
    ```
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Render a toolbar caption" kind="extension"-->
    Use `render` for a toolbar item that displays custom markup. This example
    scopes the caption to Todo dataviews.

    ```python
    from collections.abc import Mapping
    from typing import Any

    from django.utils.html import format_html

    from bloomerp.actions import DATAVIEW_ACTION_REGISTRY
    from bloomerp.actions.definition import DataviewActionContext, DataviewActionDefinition
    from bloomerp.models.project_management.todo import Todo


    def render_caption(context: DataviewActionContext, page_context: Mapping[str, Any]) -> str:
        '''Display the collection name as an escaped HTML fragment.'''
        return format_html("<span>Showing {}</span>", context.model._meta.verbose_name_plural)


    caption = DataviewActionDefinition(
        id="example-toolbar-caption",
        models=Todo,
        label="Collection name",
        description="Show the current model's plural name in the toolbar.",
        render=render_caption,
    )
    DATAVIEW_ACTION_REGISTRY.register(caption.id, caption)
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    requires_selection: bool = Field(
        default=False, description="Show this action with selection controls and require accessible selected records.",
    )
