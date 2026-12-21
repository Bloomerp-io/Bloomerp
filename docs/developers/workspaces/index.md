# Workspaces

<!-- BEGIN MANUAL -->
A **workspace** is a layout of [tiles](tiles/index.md) that BloomERP stores
as a user preference.
Like a dashboard, it can summarize data with charts and metrics. It can also
include interactive components such as data views, canvases, and links.

Users can create and customize workspaces in BloomERP. Developers can also
define initial layouts for a module, as in the **Todos & Initiatives** example
below.

![Todos & Initiatives workspace with todo counts, shortcuts and charts showing work by status](../../img/workspaces/todos-and-initiatives.png)

See [When to use a workspace](when-to-use-a-workspace.md) for a comparison
with data views, detail views and custom module views.

## Layout composition

A `WorkspaceLayout` contains an ordered list of `LayoutRow` objects. Each row
defines its own column count and contains one `LayoutItem` per tile. The
item's `colspan` determines how many columns the tile occupies and defaults to
one.

For example, the **Quick access** row in the screenshot places two tiles
side by side. Each item references a tile by its configuration ID.

```python
from bloomerp.models.definition import LayoutItem, LayoutRow

quick_access = LayoutRow(
    title="Quick access",
    columns=2,
    items=[
        LayoutItem(id="todos:quick_links"),
        LayoutItem(id="initiatives:quick_links"),
    ],
)
```

## Module workspaces

Each user can select one workspace per module and one general workspace.
The `Workspace.module_id` field identifies the module or holds `None` for a
general workspace.

To [add a module workspace](add-a-module-workspace.md), declare one or more
layouts in `BloomerpModule.workspaces`. A layout can reference tiles declared
by the module or by models assigned to it.

## Workspace lifecycle

When the module home page loads, BloomERP looks for an existing workspace
preference, then a shared initial default. If neither exists and the module
defines layouts, BloomERP creates a `Workspace` record for each layout and
selects the default.
The saved layout references `Tile` records by their primary keys.

Changing a module's layout definitions preserves existing workspace layouts
and selections. Generated tiles can be shared across workspaces. Running
`python manage.py sync_defaults tiles` updates those tiles by configuration
ID without rewriting the layouts that reference them.

## Filtering

A tile type exposes filterable fields through
`TileTypeDefinition.filter_fields_factory`. BloomERP groups fields with the
same name into a shared workspace filter when their types, related models
and choices match.

Use `filter_shared_keys` on a tile configuration to control sharing. For
example, `filter_shared_keys={"assigned_to": "owner"}` lets `assigned_to` share
a filter with a compatible `owner` field on another tile. Setting
`filter_shared_keys={"assigned_to": None}` keeps the filter local to that tile.

<!-- END MANUAL -->

<!-- BEGIN GENERATED: topic-index -->
## Browse this section

- [Add a module workspace](add-a-module-workspace.md)
- [Tiles](tiles/index.md)
- [When to use a workspace](when-to-use-a-workspace.md)
<!-- END GENERATED: topic-index -->
