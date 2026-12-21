from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from enum import Enum
from inspect import getattr_static, isfunction
from types import UnionType
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Literal, Self, Type, Union, get_args, get_origin

from django import forms
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string
from pydantic import BaseModel, ConfigDict, Field, validate_call
from pydantic.fields import FieldInfo
from pydantic.json_schema import SkipJsonSchema

from bloomerp.filters.definition import FilterField
from bloomerp.utils.registry import RegistryDefinition

if TYPE_CHECKING:
    from bloomerp.views.mixins.wizard_mixin import WizardStep


def tile_action[**P](method: Callable[P, None]) -> Callable[P, None]:
    """Expose one configuration method to the builder and validate its arguments."""
    action = validate_call(method)
    setattr(action, "_tile_action", True)
    return action


def _editor_field(field: FieldInfo) -> forms.Field | None:
    """Map a scalar setting to an editor control, leaving final validation to Pydantic."""
    kind = field.annotation
    nullable = False
    if get_origin(kind) in (Union, UnionType):
        args = get_args(kind)
        if len(args) != 2 or type(None) not in args:
            return None
        kind = next(arg for arg in args if arg is not type(None))
        nullable = True

    options: dict[str, Any] = {
        "label": field.title,
        "help_text": field.description or "",
        "required": not nullable,
    }
    if kind is bool:
        options["required"] = False
        return (forms.NullBooleanField if nullable else forms.BooleanField)(**options)
    if kind is str:
        for constraint in field.metadata:
            for name in ("min_length", "max_length"):
                if hasattr(constraint, name):
                    options[name] = getattr(constraint, name)
        options["required"] = not nullable and (field.is_required() or bool(options.get("min_length")))
        return forms.CharField(**options, empty_value=None if nullable else "")
    if kind is date:
        return forms.DateField(**options, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    if kind in (float, int):
        for constraint in field.metadata:
            if hasattr(constraint, "ge"):
                options["min_value"] = constraint.ge
            if hasattr(constraint, "le"):
                options["max_value"] = constraint.le
        return (forms.IntegerField if kind is int else forms.FloatField)(**options)

    if get_origin(kind) is Literal:
        values = get_args(kind)
    elif isinstance(kind, type) and issubclass(kind, Enum):
        values = [member.value for member in kind]
    else:
        return None
    choices = {str(value): value for value in values}
    labels = [(key, key) for key in choices]
    if nullable:
        labels.insert(0, ("", "---------"))
    return forms.TypedChoiceField(**options, choices=labels, coerce=choices.__getitem__, empty_value=None)


class BaseTileConfig(BaseModel):
    """Shared metadata and behavior for declarative tile configurations."""

    builder_template_name: ClassVar[str | None] = None

    id: SkipJsonSchema[str | None] = None
    name: SkipJsonSchema[str | None] = None
    description: SkipJsonSchema[str | None] = None
    icon: SkipJsonSchema[str | None] = None
    filter_shared_keys: dict[str, str | None] = Field(
        default_factory=dict,
        description="Workspace filter aliases by field name. Omitted fields share by name; null keeps a field tile-specific.",
    )

    def get_filter_shared_key(self, name: str) -> str | None:
        """Resolve the alias used to share this field across tiles."""
        return self.filter_shared_keys.get(name, name)

    @classmethod
    def get_default(cls, **kwargs: Any) -> Self:
        """Initialize a new tile from its declared field defaults."""
        return cls(**kwargs)

    def apply_action(self, name: str, data: dict[str, Any]) -> Self:
        """Run an explicitly exposed action on a copy and validate the resulting draft."""
        action = getattr_static(type(self), name, None)
        if not isfunction(action) or not getattr(action, "_tile_action", False):
            raise ValueError("Unknown tile action.")
        draft = self.model_copy(deep=True)
        action(draft, **data)
        return type(self).model_validate(draft.model_dump())

    @classmethod
    def get_builder_steps(cls) -> list[WizardStep]:
        """Return any wizard steps that must run before the editor opens."""
        return []

    def get_builder_context(self, request: HttpRequest, state: dict[str, Any]) -> dict[str, Any] | HttpResponse:
        """Supply additional template variables or a response for a dependent control."""
        return {}

    def get_form_fields(self, request: HttpRequest) -> dict[str, forms.Field]:
        """Generate controls for simple settings unless the tile supplies its own editor."""
        if self.builder_template_name:
            return {}
        fields = {}
        for name, setting in type(self).model_fields.items():
            if name in BaseTileConfig.model_fields or setting.exclude or setting.frozen:
                continue
            field = _editor_field(setting)
            if field is not None:
                fields[name] = field
        return fields

    def get_form(self, request: HttpRequest, *, bound: bool = False) -> forms.Form | None:
        """Create a fresh settings form for display or bind it to a submitted edit."""
        fields = self.get_form_fields(request)
        if not fields:
            return None
        form = forms.Form(
            data=request.POST if bound else None,
            files=request.FILES if bound else None,
            initial=self.model_dump(mode="json"),
        )
        form.fields.update(fields)
        return form

    def apply_form(self, form: forms.Form) -> Self:
        """Validate cleaned settings together with the unedited parts of the draft."""
        changes = {
            name: value for name, value in form.cleaned_data.items()
            if name in form.fields and name in type(self).model_fields and name not in BaseTileConfig.model_fields
        }
        return type(self).model_validate({**self.model_dump(), **changes})


class BaseTileRenderer(ABC):
    template_name: str = ""

    @classmethod
    @abstractmethod
    def render(
        cls, 
        config: BaseModel, 
        request:HttpRequest,
        *args, 
        **kwargs
        ) -> str:
        raise NotImplementedError("Subclasses must implement the render method.")

    @classmethod
    def render_to_string(cls, context: dict) -> str:
        return render_to_string(cls.template_name, context)
    

class TileTypeDefinition(RegistryDefinition):
    """A `TileTypeDefinition` registers a tile type in `TILE_TYPE_REGISTRY`.
    The definition supplies the picker label, icon and description. Its ID
    identifies the type. The [Data View](#data-view) entry uses `DATAVIEW_TILE`.

    - `model` (`DataViewTileConfig`) validates the settings for one tile
      and defines how to edit them. A Data View stores the chosen model's
      content type ID in `content_type_id`.
    - `render_cls` (`DataViewTileRenderer`) uses the validated configuration
      and the current request to generate the preview and workspace HTML.

    The default editor builds a Django form from the model's scalar fields.
    Data View overrides `get_form()` to offer a permission-aware model picker
    and load saved views for the selected model. See the [editor hooks](create-a-custom-tile-type.md#customize-the-form)
    for the other ways a configuration can customize the builder.

    A module or model can configure several tiles of the same type. The
    `Todo` model defines both **Number of todos** and **Open todos** as
    analytics tiles. A workspace layout selects one by its configuration ID,
    for example `LayoutItem(id="todos:number_of_todos")`.

    <!--START_BLOOMERP_EXAMPLE title="Define the settings" kind="extension"-->
    A notice tile displays one message. Give the setting a default so the
    builder can render a preview as soon as the editor opens.

    ```python
    from pydantic import Field

    from bloomerp.workspaces.base import BaseTileConfig


    class NoticeTileConfig(BaseTileConfig):
        '''Store the message displayed in the workspace.'''

        message: str = Field(
            default="Dispatch is open.",
            title="Notice text",
            min_length=1,
            max_length=200,
        )
    ```

    BloomERP generates a text input with the label **Notice text** and
    validates its length. Integers and floats use number inputs, booleans
    use checkboxes, dates use date inputs, and `Literal` and `Enum` fields
    use selects. Nullable fields allow an empty value.

    The automatic form skips metadata inherited from `BaseTileConfig`,
    frozen and excluded fields, and unsupported types such as lists and
    nested models. Provide defaults for required settings or override
    `get_default()` to return a valid starting configuration.
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Render and register the tile" kind="extension"-->
    Register the type once when your app starts. The renderer receives the
    current draft during preview and the saved configuration on a workspace.

    ```python
    from django.http import HttpRequest
    from django.utils.html import format_html

    from bloomerp.workspaces.base import BaseTileRenderer, TileTypeDefinition
    from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY


    class NoticeTileRenderer(BaseTileRenderer):
        '''Render the notice as an escaped paragraph.'''

        @classmethod
        def render(cls, config: NoticeTileConfig, request: HttpRequest) -> str:
            '''Return the configured message inside a paragraph.'''
            return format_html("<p>{}</p>", config.message)


    TILE_TYPE_REGISTRY.register(
        TileTypeDefinition(
            id="EXAMPLE_NOTICE_TILE",
            name="Notice",
            description="Show a short notice on a workspace.",
            model=NoticeTileConfig,
            render_cls=NoticeTileRenderer,
        ),
    )
    ```

    This completes the notice tile. Each edit updates the session draft
    only after both Django and Pydantic validate it. Invalid edits keep
    the last valid preview. Saving writes the configuration to `Tile.schema`.

    To place a notice in a module's default layout, see
    [Add a module workspace](../add-a-module-workspace.md).
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Customize the form" kind="extension"-->
    Override `get_form_fields(request)` to adjust the generated controls
    or return an explicit set of editable fields. For example, use the
    following configuration in place of `NoticeTileConfig` in the registration
    to display a multiline input.

    ```python
    from django import forms


    class MultilineNoticeConfig(NoticeTileConfig):
        '''Edit longer messages with the same renderer and validation.'''

        def get_form_fields(self, request: HttpRequest) -> dict[str, forms.Field]:
            '''Keep the generated field and replace its widget.'''
            fields = super().get_form_fields(request)
            fields["message"].widget = forms.Textarea(attrs={"rows": 4})
            return fields
    ```

    | Hook on `BaseTileConfig` | When to override it |
    |---|---|
    | `get_form_fields(request)` | Choose editable settings, widgets or request-specific choices. |
    | `get_form(request, *, bound=False)` | Supply a complete Django form with its own validation. Pass the current configuration as `initial` and bind `request.POST` and `request.FILES` only when `bound` is true. |
    | `apply_form(form)` | Convert cleaned values and return a validated configuration. For example, the Form tile stores a selected object's UUID as a string. |

    By default, `apply_form` merges cleaned fields with matching names into
    the draft. Settings omitted from the form retain their values. If an
    existing extension registered `form_cls`, move form construction into
    `get_form` or use the generated fields.
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Use a custom editor template" kind="extension"-->
    Set `builder_template_name` on the configuration to replace the settings
    panel. This disables automatic field generation. Return the fields you
    want in `get_form_fields` if the template uses a form.

    ```python
    class CustomNoticeConfig(NoticeTileConfig):
        '''Use a custom editor while keeping the notice renderer.'''

        builder_template_name = "dispatch/notice_editor.html"

        def get_form_fields(self, request: HttpRequest) -> dict[str, forms.Field]:
            '''Expose only the message in the settings panel.'''
            return {"message": forms.CharField(max_length=200)}
    ```

    Save this template as `templates/dispatch/notice_editor.html` in your
    app. `config` holds the last valid draft. `form` holds the current
    controls, including any validation errors. The `set_form` request uses
    the same validation as the default editor.

    ```html
    <div hx-post="{% url 'preview_workspace_tile' %}"
         hx-trigger="change" hx-target="#tile-preview-section"
         hx-vals='{"operation": "set_form"}'>
        {% csrf_token %}
        <p>Current notice: {{ config.message }}</p>
        {{ form.message.as_field_group }}
    </div>
    ```

    Override `get_builder_context(request, state)` to supply additional
    template variables. The Links editor builds its folder choices here.
    The hook can also return an `HttpResponse` for a partial update, as
    the Analytics editor does for dependent dropdowns.
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Add a wizard step" kind="extension"-->
    `get_builder_steps()` returns a list of `WizardStep` objects that run
    between type selection and the settings editor. Editing a saved tile
    starts at the first of these steps. The default list is empty.

    The HTML tile uses `sql_query_step` for an optional query. The simplified
    example below uses the default editor for the HTML source. Keeping
    `query` out of the form prevents a settings edit from changing the SQL.

    ```python
    from django import forms
    from django.http import HttpRequest

    from bloomerp.forms.workspaces import sql_query_step
    from bloomerp.views.mixins.wizard_mixin import WizardStep
    from bloomerp.workspaces.base import BaseTileConfig


    class ReportConfig(BaseTileConfig):
        '''Store an HTML template and an optional query for its rows.'''

        html: str = ""
        query: str | None = None

        @classmethod
        def get_builder_steps(cls) -> list[WizardStep]:
            '''Ask for a query before editing the report.'''
            return [sql_query_step(cls, required=False, description="Leave blank for static HTML.")]

        def get_form_fields(self, request: HttpRequest) -> dict[str, forms.Field]:
            '''Edit the HTML while preserving the validated query.'''
            return {"html": forms.CharField(widget=forms.Textarea, required=False, strip=False)}
    ```

    The SQL step runs the query with the current user's permissions and
    stores its column metadata in `state["output_table"]` for the editor.
    Analytics sets `required=True` because chart fields depend on those
    columns. For other workflows, return your own `WizardStep` with a
    template, a `context_func` and a `process_func`. Return a `WizardError`
    from the processing callback to keep the wizard on the current step.
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Add a custom editor action" kind="extension"-->
    For buttons or drag-and-drop controls, expose a method on the
    configuration with `@tile_action`.
    For example, the Canvas tile changes its height independently of its
    drawing.

    ```python
    from pydantic import Field

    from bloomerp.workspaces.base import BaseTileConfig, tile_action


    class CanvasSettings(BaseTileConfig):
        '''Keep the canvas height within the supported range.'''

        builder_template_name = "dispatch/canvas_editor.html"
        height: int = Field(default=384, ge=256, le=1600)

        @tile_action
        def set_height(self, height: int) -> None:
            '''Resize the canvas when the editor changes the height.'''
            self.height = height
    ```

    A custom control posts the method name in `operation` and its arguments
    as JSON in `data`. In `templates/dispatch/canvas_editor.html`, this
    button sets the height to 512 pixels.

    ```html
    <button type="button"
            hx-post="{% url 'preview_workspace_tile' %}"
            hx-target="#tile-preview-section"
            hx-vals='{"csrfmiddlewaretoken": "{{ csrf_token }}", "operation": "set_height", "data": {"height": 512}}'>
        Set height to 512 px
    </button>
    ```

    BloomERP validates the arguments, runs the decorated method on a copy
    and checks the updated configuration before saving the draft. Raise
    `ValueError` to reject an edit with a message. When migrating a tile,
    replace each operation handler with a decorated method and move its
    payload fields into the method signature.
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(extra="ignore")

    name: str = Field(description="Name shown in the tile picker.")
    description: str = Field(description="Summary of what the tile displays or does.")
    icon: str = Field(default="", description="Icon shown in the tile picker.")
    model: Type[BaseTileConfig] | None = Field(
        default=None,
        description="Pydantic configuration class used to validate saved tile settings.",
    )
    render_cls: Type[BaseTileRenderer] | None = Field(
        default=None,
        description="Renderer class used to render a configured tile.",
    )
    filter_fields_factory: Callable[[BaseTileConfig], list[FilterField]] = Field(
        default=lambda _:[],
        description=(
            "Takes a tile configuration and returns the fields available in the workspace filter editor. "
            'For example, the **Number of todos** tile declares `AnalyticsTileFilter(field="status", type="text")` '
            "in `filters`. The factory exposes `status` so a workspace filter can limit the count to completed todos. "
            "The default callback returns an empty list."
        ),
    )
