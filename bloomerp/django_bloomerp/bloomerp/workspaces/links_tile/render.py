from typing import Any

from django.http import HttpRequest

from bloomerp.widgets.icon_picker_widget import IconPickerWidget
from bloomerp.workspaces.base import BaseTileRenderer
from bloomerp.utils.navigation import supports_main_content_navigation
from bloomerp.workspaces.links_tile.model import Link, LinkTileConfig, _iter_links
from bloomerp.workspaces.utils import UserParameterResolver


class LinksTileRenderer(BaseTileRenderer):
    template_name = "cotton/features/workspaces/tiles/link.html"

    @classmethod
    def render(cls, config: LinkTileConfig, request: HttpRequest) -> str:
        """Resolve nested link parameters and enable supported HTMX destinations."""
        rendered_config = config.model_copy(deep=True)
        resolver = UserParameterResolver(request.user)
        for link in _iter_links(rendered_config.links):
            link.url = resolver.resolve(link.url)
            link.is_internal = supports_main_content_navigation(link.url)

        return cls.render_to_string(
            {
                "config": rendered_config
            }
        )


def _render_link_icon_picker(name: str, value: str = "") -> str:
    """Render the shared optional icon picker for a link-tile item."""
    return IconPickerWidget(attrs={"class": "input input-sm w-full"}).render(name, value)


def _build_link_builder_items(links: list[Link], parent_path: list[int] | None = None) -> list[dict[str, Any]]:
    """Build recursive template data with stable index paths for link operations."""
    parent_path = parent_path or []
    return [
        {
            "link": link,
            "path": [*parent_path, index],
            "icon_picker": _render_link_icon_picker(
                f"edit_link_icon_{'_'.join(map(str, [*parent_path, index]))}",
                link.icon,
            ),
            "children": _build_link_builder_items(link.children, [*parent_path, index]),
        }
        for index, link in enumerate(links)
    ]


def _build_link_folder_options(
    links: list[Link],
    parent_path: list[int] | None = None,
    depth: int = 0,
) -> list[dict[str, Any]]:
    """Flatten folders into choices while preserving their hierarchy labels."""
    parent_path = parent_path or []
    options: list[dict[str, Any]] = []
    for index, link in enumerate(links):
        if not link.is_folder:
            continue
        path = [*parent_path, index]
        options.append({"name": f"{'— ' * depth}{link.name}", "path": path})
        options.extend(_build_link_folder_options(link.children, path, depth + 1))
    return options


def links_builder_context(
    config: LinkTileConfig, request: HttpRequest, state: dict[str, Any],
) -> dict[str, Any]:
    """Build the nested link controls, route suggestions and icon pickers."""
    from bloomerp.router import router

    return {
        "link_builder_items": _build_link_builder_items(config.links),
        "link_folder_options": _build_link_folder_options(config.links),
        "link_route_suggestions": router.get_link_route_suggestions(),
        "add_link_icon_picker": _render_link_icon_picker("add_link_icon"),
        "add_folder_icon_picker": _render_link_icon_picker("add_folder_icon"),
    }
