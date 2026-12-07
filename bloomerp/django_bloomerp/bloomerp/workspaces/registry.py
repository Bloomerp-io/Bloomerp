"""
Registry for BloomERP tile types. Each tile type is something that can be rendered on a workspace.

"""

from django.utils.translation import gettext_lazy as _

from bloomerp.utils.registry import BaseRegistry
from bloomerp.workspaces.analytics_tile.model import AnalyticsTileConfig
from bloomerp.workspaces.analytics_tile.render import AnalyticsTileRenderer
from bloomerp.workspaces.base import TileTypeDefinition
from bloomerp.workspaces.canvas_tile.model import CanvasTileConfig
from bloomerp.workspaces.canvas_tile.render import CanvasTileRenderer
from bloomerp.workspaces.dataview_tile.form import DataViewTileForm
from bloomerp.workspaces.dataview_tile.model import DataViewTileConfig, dataview_tile_filter_fields_factory
from bloomerp.workspaces.analytics_tile.utils import analytics_tile_filter_field_factory
from bloomerp.workspaces.dataview_tile.render import DataViewTileRenderer
from bloomerp.workspaces.form_tile.model import FormTileConfig, FormTileForm
from bloomerp.workspaces.form_tile.render import FormTileRenderer
from bloomerp.workspaces.html_tile.model import HtmlTileConfig, HtmlTileForm
from bloomerp.workspaces.html_tile.render import HtmlTileRenderer
from bloomerp.workspaces.links_tile.model import LinkTileConfig
from bloomerp.workspaces.links_tile.render import LinksTileRenderer
from bloomerp.workspaces.text_tile.model import TextTileConfig
from bloomerp.workspaces.text_tile.render import TextTileRenderer


class TileTypeRegistry(BaseRegistry[TileTypeDefinition]):
    """Register workspace tile types and resolve their configuration classes.

    Use the registry key to open or render a stored tile. The registry can
    also identify a tile type from a declarative configuration instance.
    """

    def choices(self) -> list[tuple[str, str]]:
        """Return model choices from the currently registered tile types."""
        return [(key, definition.name) for key, definition in self.items()]

    def key_for_config(self, config: object) -> str:
        """Return the registered key whose model accepts the supplied config."""
        for key, definition in self.items():
            if definition.model is not None and isinstance(config, definition.model):
                return key

        raise ValueError(
            f"No registered tile type accepts config '{type(config).__name__}'."
        )

TILE_TYPE_REGISTRY = TileTypeRegistry(TileTypeDefinition)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="ANALYTICS_TILE",
        name=str(_("Analytics Tile")),
        description=str(_("Visualizes data from a custom query and presents it in a structured format such as a chart, KPI, table, or pie chart.")),
        documentation=(
            "Run a read-only SQL query in the query editor, then choose a table, pivot table, KPI, 2D chart, or pie chart. "
            "Map the query's column names or aliases to the fields required by that visualization. "
            "Register columns in `filters` to let viewers filter the result. To restrict source rows before aggregation, "
            "place the condition in the query's `WHERE` clause."
        ),
        icon="fa-chart-line",
        form_cls=None, # TODO: Implement form for analytics tile configuration
        model=AnalyticsTileConfig,
        filter_fields_factory=analytics_tile_filter_field_factory,
        render_cls=AnalyticsTileRenderer
    )
)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="CANVAS_TILE",
        name=str(_("Canvas")),
        description=str(_("A free-form workspace where users can add and arrange different types of content such as text, media, and embedded components.")),
        documentation=(
            "Set `height` in pixels (256–1600, default 384). Leave `content` empty to start with a blank drawing, "
            "or supply saved canvas state to restore a drawing. The workspace canvas saves edits against the tile's ID."
        ),
        icon="fa-palette",
        model=CanvasTileConfig,
        render_cls=CanvasTileRenderer,
    )
)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="LINKS_TILE",
        name=str(_("Links")),
        description=str(_("Provides quick access to a collection of internal or external links, allowing users to navigate efficiently to frequently used resources.")),
        documentation=(
            "List items in display order under `links`. Give each link a `name` and a `url`, "
            "using an instance-relative path for a Bloomerp page or an absolute URL for an external site. "
            "To group links, set `is_folder` to true and place the nested items in `children`."
        ),
        icon="fa-link",
        model=LinkTileConfig,
        render_cls=LinksTileRenderer,
    )
)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="TEXT_TILE",
        name=str(_("Text")),
        description=str(_("Displays simple markdown content such as notes, instructions, or reference text.")),
        documentation=(
            "Use the rich-text editor for workspace notes, instructions, or links. When configuring a tile directly, "
            "store the editor's HTML in the `markdown` field, for example `<p>Review open orders.</p>`. "
            "The renderer sanitizes the markup and applies workspace styles to supported elements."
        ),
        icon="fa-align-left",
        model=TextTileConfig,
        render_cls=TextTileRenderer,
    )
)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="DATAVIEW_TILE",
        name=str(_("Data View")),
        description=str(_("Displays and manages records from a selected model in a structured view with filtering, sorting, and interaction capabilities.")),
        documentation=(
            "Select the model through `content_type_id`. Set `list_view_preference_id` to use a saved view, "
            "or omit it to use the viewer's selected preference for that model. Use `actions` to choose toolbar actions "
            "and `initial_query_params` for starting filters. Request parameters take precedence over those defaults."
        ),
        icon="fa-table",
        form_cls=DataViewTileForm,
        model=DataViewTileConfig,
        render_cls=DataViewTileRenderer,
        filter_fields_factory=dataview_tile_filter_fields_factory,
    )
)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="HTML_TILE",
        name=str(_("HTML")),
        description=str(_("Render an HTML template with optional SQL query results.")),
        documentation=(
            "Leave the SQL editor blank for static HTML, or enter a read-only query that runs with the viewer's permissions. "
            "In the HTML editor, `rows` contains one dictionary per result row, keyed by column name or alias. "
            "For a query returning `name`, use `{% for row in rows %}<p>{{ row.name }}</p>{% empty %}<p>No results.</p>{% endfor %}`. "
            "A blank query supplies an empty list. The configured Django template engine renders the HTML on the server, "
            "including standard tags, registered tag libraries, and template includes. The browser displays the result in a sandboxed frame."
        ),
        icon="fa-code",
        form_cls=HtmlTileForm,
        model=HtmlTileConfig,
        render_cls=HtmlTileRenderer,
    )
)

TILE_TYPE_REGISTRY.register(
    TileTypeDefinition(
        id="FORM_TILE",
        name=str(_("Form")),
        description=str(_("Displays a form, containing inputs, etc.")),
        documentation=(
            "The configuration identifies an existing Bloomerp form through its string `form_id`. "
            "The current builder displays a form picker, but saving the selection and rendering the form are unimplemented."
        ),
        icon="fa-rectangle-list",
        form_cls=FormTileForm,
        model=FormTileConfig,
        render_cls=FormTileRenderer,
    )
)





