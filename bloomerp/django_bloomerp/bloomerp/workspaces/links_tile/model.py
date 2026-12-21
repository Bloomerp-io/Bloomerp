from collections.abc import Iterator
from typing import Any, Literal, Self

from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext_lazy as _
from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from bloomerp.models.workspaces.sidebar_item import is_internal_sidebar_url
from bloomerp.workspaces.base import BaseTileConfig, tile_action


class Link(BaseModel):
    """A navigation link or a folder containing an ordered list of nested items."""

    url: str = Field(
        default="",
        description="Navigation destination: an instance-relative URL such as '/' or an absolute external URL. Use a discovered page URL rather than guessing a route. Ignored for folders.",
    )
    url_name: SkipJsonSchema[str] = Field(
        default="",
        description="Optional route-name metadata. The renderer does not resolve this value into a URL; supply the destination in url.",
    )
    name: str = Field(description="Visible label of the link or folder.")
    icon: str = Field(
        default="",
        description="Font Awesome CSS classes, for example 'fa-solid fa-link'. Empty hides the link icon; folders use a default folder icon.",
    )
    is_internal: SkipJsonSchema[bool] = Field(
        default=False,
        description="Whether the destination supports internal HTMX navigation. The renderer recalculates this from url; it does not control access to the destination.",
    )
    is_folder: bool = Field(
        default=False,
        description="Set true for an expandable folder that displays children instead of navigating to url. Set false for a clickable link.",
    )
    children: list["Link"] = Field(
        default_factory=list,
        description="Ordered nested links or folders. Displayed only when is_folder is true; leave empty for a clickable link.",
    )


class LinkTileConfig(BaseTileConfig):
    """Configuration for a tile displaying navigation links and nested folders."""
    builder_template_name = "components/workspaces/tiles/builders/links.html"

    id: SkipJsonSchema[str | None] = None
    links: list[Link] = Field(
        description="Ordered top-level links and folders displayed on the tile. Nest items in a folder's children. This list is required; an empty list creates an empty tile.",
    )

    def get_builder_context(self, request: HttpRequest, state: dict[str, Any]) -> dict[str, Any] | HttpResponse:
        """Prepare the links editor controls for the current draft."""
        from bloomerp.workspaces.links_tile.render import links_builder_context

        return links_builder_context(self, request, state)

    @classmethod
    def get_default(cls) -> Self:
        """Return a links tile containing an internal Home link."""
        return cls(
            links=[
                Link(
                    url="/",
                    name="Home",
                    is_internal=True,
                )
            ]
        )

    @tile_action
    def add_link(
        self, url: str, name: str, icon: str = "", parent_path: list[int] | None = None,
    ) -> None:
        """Append a named link at the root or inside a folder."""
        name, url = name.strip(), url.strip()
        if not name:
            raise ValueError(_("Please add a name to the link"))
        if not url:
            raise ValueError(_("Please add a URL to the link"))
        if any(not link.is_folder and link.url == url for link in _iter_links(self.links)):
            raise ValueError(_("Link already existed"))
        _get_items_at_path(self, parent_path or []).append(
            Link(url=url, name=name, icon=icon.strip(), is_internal=is_internal_sidebar_url(url))
        )

    @tile_action
    def add_folder(
        self, name: str, icon: str = "", parent_path: list[int] | None = None,
    ) -> None:
        """Append an empty folder at the selected level."""
        if not name.strip():
            raise ValueError(_("Please add a name to the folder"))
        _get_items_at_path(self, parent_path or []).append(
            Link(name=name.strip(), icon=icon.strip(), is_folder=True)
        )

    @tile_action
    def remove_link(self, path: list[int]) -> None:
        """Remove a link or the complete subtree of a folder."""
        _get_item(self, path)
        _get_items_at_path(self, path[:-1]).pop(path[-1])

    @tile_action
    def update_link(
        self, path: list[int], name: str, url: str = "", icon: str = "",
        parent_path: list[int] | None = None,
    ) -> None:
        """Edit an item and optionally move a link into a different folder."""
        item = _get_item(self, path)
        if not name.strip():
            raise ValueError(_("Please add a name"))
        if not item.is_folder and not url.strip():
            raise ValueError(_("Please add a URL to the link"))

        item.name = name.strip()
        item.icon = icon.strip()
        if item.is_folder:
            return

        item.url = url.strip()
        item.is_internal = is_internal_sidebar_url(item.url)
        if parent_path is not None:
            current = _get_items_at_path(self, path[:-1])
            target = _get_items_at_path(self, parent_path)
            if current is not target:
                target.append(current.pop(path[-1]))

    @tile_action
    def move_link(self, path: list[int], direction: Literal["up", "down"]) -> None:
        """Reorder an item within its current folder, stopping at either end."""
        _get_item(self, path)
        items = _get_items_at_path(self, path[:-1])
        index = path[-1]
        destination = index - 1 if direction == "up" else index + 1
        if 0 <= destination < len(items):
            items[index], items[destination] = items[destination], items[index]


def _get_items_at_path(config: LinkTileConfig, parent_path: list[int]) -> list[Link]:
    """Return the list of items contained by the folder at ``parent_path``."""
    items = config.links
    for index in parent_path:
        if index < 0 or index >= len(items):
            raise ValueError(_("The selected folder no longer exists"))
        folder = items[index]
        if not folder.is_folder:
            raise ValueError(_("Links can only be nested inside folders"))
        items = folder.children
    return items


def _get_item(config: LinkTileConfig, path: list[int]) -> Link:
    """Return one link or folder using its index path."""
    if not path:
        raise ValueError(_("No link was selected"))
    items = _get_items_at_path(config, path[:-1])
    index = path[-1]
    if index < 0 or index >= len(items):
        raise ValueError(_("The selected link no longer exists"))
    return items[index]


def _iter_links(items: list[Link]) -> Iterator[Link]:
    """Yield links and folders from a nested configuration."""
    for item in items:
        yield item
        yield from _iter_links(item.children)
