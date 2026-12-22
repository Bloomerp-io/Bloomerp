from bloomerp.workspaces.base import BaseTileConfig, tile_action


class TextTileConfig(BaseTileConfig):
    builder_template_name = "components/workspaces/tiles/builders/text.html"

    markdown: str = ""

    @tile_action
    def update_markdown(self, markdown: str = "") -> None:
        """Replace the rich text with the editor's current HTML."""
        self.markdown = markdown
