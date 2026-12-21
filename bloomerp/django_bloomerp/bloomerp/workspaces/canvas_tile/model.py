from typing import Any

from pydantic import Field

from bloomerp.workspaces.base import BaseTileConfig, tile_action


class CanvasTileConfig(BaseTileConfig):
    builder_template_name = "components/workspaces/tiles/builders/canvas.html"

    content: dict[str, Any] = Field(default_factory=dict)
    height: int = Field(default=384, ge=256, le=1600)

    @tile_action
    def set_height(self, height: int) -> None:
        """Resize the canvas while preserving its drawing."""
        self.height = height
