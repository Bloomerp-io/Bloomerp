# Proposed scaffolding parameters for a reusable workspace tile type.
# app: str | None = None - Target app; resolve with cli.app._utils.resolve_app_dir.
# name: str - Python module name and generated symbol prefix.
# id: str - ID exposed by TILE_TYPE_REGISTRY.
# label: str - Human-readable TileTypeDefinition.name.
# description: str - Explanation of the tile's purpose.
# icon: str = "" - Tile picker icon.
# model: str | None = None - BaseTileConfig subclass import path or scaffold.
# render_cls: str | None = None - BaseTileRenderer subclass import path or scaffold.
# builder_template_name: str | None = None - Optional settings template on the configuration.
# template_name: str | None = None - Template to use or create for tile rendering.
# filter_fields_factory: str | None = None - Optional tile filter factory import path.
# actions: tuple[str, ...] = () - Configuration methods to expose with @tile_action.
# Registration: TILE_TYPE_REGISTRY.register(definition).
