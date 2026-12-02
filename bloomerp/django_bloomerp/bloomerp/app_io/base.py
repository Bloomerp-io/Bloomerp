"""Shared YAML declaration IO for installed Bloomerp apps."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import yaml
from django.apps import AppConfig
from pydantic import BaseModel

from bloomerp.cli.app._utils import APP_MANIFEST_FILENAME, read_app_manifest

CALL_TAG = "<call>{}</call>"


class DeclarationLoader(yaml.SafeLoader):
    """Load YAML mappings without silently discarding repeated declaration keys."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        """Reject duplicate source keys and read the Django option null as a string key."""
        seen = set()
        for index, (key_node, value_node) in enumerate(node.value):
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            if key_node.tag == "tag:yaml.org,2002:null" and key_node.value == "null":
                key_node = yaml.ScalarNode("tag:yaml.org,2002:str", "null",
                                           key_node.start_mark, key_node.end_mark)
                node.value[index] = (key_node, value_node)
            key = self.construct_object(key_node)
            if key in seen:
                raise ValueError(f"Duplicate YAML key {key!r} on line {key_node.start_mark.line + 1}")
            seen.add(key)
        return super().construct_mapping(node, deep)


class BaseAppIO[Declaration: BaseModel](ABC):
    """Discover, validate and write one kind of manifest-configured declaration."""

    directory_option: str
    model: type[Declaration]

    @classmethod
    def directory(cls, app: AppConfig) -> Path | None:
        """Resolve this declaration kind's optional directory inside the owning app."""
        root = Path(app.path).resolve()
        override = None
        if (root / APP_MANIFEST_FILENAME).is_file():
            override = getattr(read_app_manifest(root), cls.directory_option)
        directory = cls.directory_option.removesuffix("_dir") if override is None else override
        path = (root / directory).resolve()
        if override is None and not path.exists():
            return None
        if not path.is_relative_to(root) or not path.is_dir():
            raise ValueError(f"{app.label}.{cls.directory_option} must identify a directory inside {root}: {directory}")
        return path

    @staticmethod
    @contextmanager
    def file_errors(path: Path) -> Iterator[None]:
        """Attach the declaration's source path to decoding, validation and construction errors."""
        try:
            yield
        except (ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            raise ValueError(f"{path}: {exc}") from exc

    @staticmethod
    def prepare_data(app: AppConfig, data: dict[str, Any]) -> dict[str, Any]:
        """Allow declaration kinds to hydrate app-specific values before schema validation."""
        return data

    @staticmethod
    @abstractmethod
    def identity(declaration: Declaration) -> str:
        """Return the normalized identifier that must be unique within the app."""

    @classmethod
    def iter_declarations(cls, app: AppConfig) -> Iterator[tuple[Path, Declaration]]:
        """Yield validated declarations in path order, rejecting duplicate identifiers."""
        root = cls.directory(app)
        if root is None:
            return
        seen: dict[str, Path] = {}
        for path in sorted(root.rglob("*.yaml")):
            with cls.file_errors(path):
                data = yaml.load(path.read_text(encoding="utf-8"), Loader=DeclarationLoader)
                if not isinstance(data, dict):
                    raise ValueError("Expected a YAML mapping")
                declaration = cls.model.model_validate(cls.prepare_data(app, data))
                key = cls.identity(declaration)
                if key in seen:
                    raise ValueError(f"Duplicate identifier {key!r}, already declared in {seen[key]}")
                seen[key] = path
            yield path, declaration

    @classmethod
    def write_declaration(
        cls, app: AppConfig, path: Path, data: dict[str, Any], *, mode: Literal["x", "w"]
    ) -> None:
        """Validate and serialize portable declaration data before creating or updating its file."""
        root = cls.directory(app)
        if root is None or not path.resolve().is_relative_to(root):
            raise ValueError(f"{path}: expected a declaration inside {app.label}.{cls.directory_option}")
        with cls.file_errors(path):
            cls.model.model_validate(cls.prepare_data(app, data))
            contents = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open(mode, encoding="utf-8") as file:
            file.write(contents)
