"""Module-specific schema and hydration for an installed app."""

from typing import Any

from django.apps import AppConfig

from bloomerp.modules.definition import ModuleConfig
from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY

from .base import BaseAppIO


class BloomerpModuleIO(BaseAppIO[ModuleConfig]):
    """Read module hierarchies and resolve the registered tile configuration types."""

    directory_option = "modules_dir"
    model = ModuleConfig

    @staticmethod
    def prepare_data(app: AppConfig, data: dict[str, Any]) -> dict[str, Any]:
        """Supply the owning app, qualified module ID and typed workspace tiles."""
        parent = data.get("parent_module_id")
        full_id = f"{parent}.{data['id']}" if parent else data["id"]
        tiles = []
        for raw in data.get("tiles", []):
            tile = dict(raw)
            kind = tile.pop("tile_type") if "tile_type" in tile else tile.pop("type")
            definition = TILE_TYPE_REGISTRY.get(kind)
            if definition is None or definition.model is None:
                raise ValueError(f"Unknown module tile type: {kind!r}")
            tiles.append(definition.model.model_validate(tile))
        return {**data, "full_id": full_id, "owner_app_label": app.label, "tiles": tiles}

    @staticmethod
    def identity(declaration: ModuleConfig) -> str:
        """Use the full module ID so siblings under different parents remain distinct."""
        return declaration.full_id or declaration.id
