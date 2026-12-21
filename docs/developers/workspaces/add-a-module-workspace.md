# Add a module workspace

Define a workspace on a `BloomerpModule` to provide an initial layout for its
home page. This example extends the [Dispatch module](../configuration/modules/create-a-custom-module.md)
with a shift handover note and shortcuts to the Todo list and creation form.

## Declare the tiles and layout

Add `tiles` and `workspaces` to the existing module class in your Django
app's `modules` package. The complete declaration below uses the built-in
[Text](tiles/builtins.md#text) and [Links](tiles/builtins.md#links) tile types.

```python
from bloomerp.models.definition import LayoutItem, LayoutRow, WorkspaceLayout
from bloomerp.modules.definition import BloomerpModule
from bloomerp.workspaces.links_tile.model import Link, LinkTileConfig
from bloomerp.workspaces.text_tile.model import TextTileConfig


class DispatchModule(BloomerpModule):
    """Provide a shift handover workspace for dispatch staff."""

    id = "dispatch"
    code = "DSP"
    name = "Dispatch"
    description = "Manage outgoing deliveries."

    tiles = [
        TextTileConfig(
            id="dispatch:handover",
            name="Shift handover",
            markdown="<p>Record any delayed deliveries before the shift ends.</p>",
        ),
        LinkTileConfig(
            id="dispatch:todo_links",
            name="Follow-up tasks",
            links=[
                Link(name="View todos", url_name="todos_model"),
                Link(name="Create a todo", url_name="todos_add"),
            ],
        ),
    ]

    workspaces = [
        WorkspaceLayout(
            name="Dispatch overview",
            is_default=True,
            rows=[
                LayoutRow(
                    title="End of shift",
                    columns=2,
                    items=[
                        LayoutItem(id="dispatch:handover"),
                        LayoutItem(id="dispatch:todo_links"),
                    ],
                ),
            ],
        ),
    ]
```

The order of `LayoutRow.items` places the note on the left and the shortcuts
on the right. To reuse either tile in another layout, reference the same ID
in a new `LayoutItem`.

## Resolve tile references

The module registry looks up each `LayoutItem.id` in `BloomerpModule.tiles`
and in `BloomerpModelConfig.tiles` on models assigned to the module. For
example, `dispatch:todo_links` identifies the configured tile, while
`LINKS_TILE` identifies its registered type. Only the configuration ID belongs
in the layout.

Use stable, globally unique tile IDs. Prefixing each ID with the module or
model name helps avoid collisions when BloomERP synchronizes all modules.
Changing an ID creates a new tile on synchronization. Existing workspaces
retain their references to the original tile.

## Add more layouts

Append a `WorkspaceLayout` to `workspaces` for each additional layout. Give
each one a nonempty name unique within the module. Exactly one layout must
have `is_default=True`. This is the default value, so set `is_default=False`
explicitly on the others.

## Verify the workspace

After migrations, run the following command from the directory containing
`manage.py` to create or update the generated tiles.

```sh
python manage.py sync_defaults tiles
```

Use a fresh account with no workspace preference or shared initial default
for Dispatch. A superuser can open the module before it has any models.
Other accounts need view access to at least one model in the module or
one of its submodules.

Open the Dispatch module.
BloomERP should select **Dispatch overview** and display both tiles in the
**End of shift** row.

If an existing account still shows an older layout, see the
[workspace lifecycle](index.md#workspace-lifecycle). Synchronizing tiles
preserves each user's saved layout.
