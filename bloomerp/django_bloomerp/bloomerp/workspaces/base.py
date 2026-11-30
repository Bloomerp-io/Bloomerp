
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Literal, Optional, Self, Type

from django import forms
from django.forms import Form
from django.http import HttpRequest
from django.template.loader import render_to_string
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from bloomerp.filters.definition import FilterField
from bloomerp.utils.registry import RegistryDefinition

if TYPE_CHECKING:
    pass

@dataclass
class TileOperationHandlerRespone:
    config:"BaseTileConfig"
    message:Optional[str]=None
    message_type:Literal["info","success","warning","error"] = "success"

class TileOperationHandler(ABC):
    @staticmethod
    @abstractmethod
    def handle(config:BaseModel, data:BaseModel) -> TileOperationHandlerRespone:
        pass

@dataclass
class TileOperationDefinition:
    validation_model:type[BaseModel]|type[forms.Form]
    handler:TileOperationHandler


class BaseTileConfig(BaseModel):
    """Shared metadata and behavior for declarative tile configurations."""

    id: SkipJsonSchema[str | None] = None
    name: SkipJsonSchema[str | None] = None
    description: SkipJsonSchema[str | None] = None
    icon: SkipJsonSchema[str | None] = None
    filter_shared_keys: dict[str, str | None] = Field(
        default_factory=dict,
        description="Workspace filter aliases by field name. Omitted fields share by name; null keeps a field tile-specific.",
    )

    def get_filter_shared_key(self, name):
        return self.filter_shared_keys.get(name, name)

    @classmethod
    @abstractmethod
    def get_default(cls, *args, **kwargs) -> Self:
        pass

    @classmethod
    @abstractmethod
    def get_operation(cls, operation:str) -> TileOperationDefinition:
        pass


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
    """Connect a workspace tile’s picker entry to its configuration and renderer.

    The module or model supplies an instance of the registered configuration.
    Workspace layouts reference that instance by its tile ID. The registry
    key identifies the tile type itself.

    <!--START_BLOOMERP_EXAMPLE title="Register a tile with typed settings and a renderer" kind="extension"-->
    Define a small configuration model and render the message using Django’s
    HTML escaping.

    ```python
    from typing import Self

    from django.http import HttpRequest
    from django.utils.html import format_html
    from pydantic import Field

    from bloomerp.workspaces.base import BaseTileConfig, BaseTileRenderer, TileOperationDefinition, TileTypeDefinition
    from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY


    class NoticeTileConfig(BaseTileConfig):
        '''Store the text displayed in a notice tile.'''

        message: str = Field(default="Dispatch is open.", description="Text shown to users.")

        @classmethod
        def get_default(cls) -> Self:
            '''Build a notice with the default message.'''
            return cls()

        @classmethod
        def get_operation(cls, operation: str) -> TileOperationDefinition:
            '''Reject operations because the notice has no interactive controls.'''
            raise KeyError(operation)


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
    <!--END_BLOOMERP_EXAMPLE-->

    <!--START_BLOOMERP_EXAMPLE title="Place the new tile on a module workspace" kind="extension"-->
    Use the notice configuration from the previous example. Match the layout
    item ID to the configured tile ID.

    ```python
    from bloomerp.models.definition import LayoutItem, LayoutRow, WorkspaceLayout
    from bloomerp.modules.definition import BloomerpModule


    class DispatchWorkspaceModule(BloomerpModule):
        '''Publish a dispatch workspace with a notice tile.'''

        id = "dispatch_board"
        name = "Dispatch board"
        tiles = [
            NoticeTileConfig(id="dispatch-notice", message="Review today's deliveries."),
        ]
        workspaces = [
            WorkspaceLayout(
                rows=[LayoutRow(columns=1, items=[LayoutItem(id="dispatch-notice")])],
            ),
        ]
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    model_config = ConfigDict(extra="ignore")

    model_config = ConfigDict(extra="ignore")

    name: str = Field(description="Name shown in the tile picker.")
    description: str = Field(description="Summary of what the tile displays or does.")
    icon: str = Field(default="", description="Icon shown in the tile picker.")
    form_cls: Type[Form] | None = Field(
        default=None,
        description="Django form class used to edit this tile.",
    )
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
        description="Callback that exposes a configured tile's workspace filter fields.",
    )
