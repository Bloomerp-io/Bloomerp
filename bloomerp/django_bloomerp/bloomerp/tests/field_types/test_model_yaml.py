"""Regression coverage for field constructor validation before Django registers models."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from django.apps import apps
from django.db import models
from django.test import SimpleTestCase

from bloomerp.app_io.models import BloomerpModelIO, BloomerpSerializedModel
from bloomerp.field_types.construction import FieldConstructionOption
from bloomerp.field_types.registry import (
    FIELD_TYPE_REGISTRY,
    FieldConstruction,
    FieldTypeDefinition,
)


class TestModelYaml(SimpleTestCase):
    def test_invalid_mixins_precede_model_registration(self) -> None:
        """Report malformed, missing, duplicate and concrete bases against their YAML file."""
        app = apps.get_app_config("bloomerp")
        with TemporaryDirectory() as directory, patch.object(app, "path", directory):
            root = Path(directory) / "models"
            root.mkdir()
            (root / "a.yaml").write_text("name: Valid\nfields: {}")
            invalid = root / "b.yaml"
            cases = (
                ("models.BloomerpModel", "mixins"),
                ("[Invalid]", "dotted mixin path"),
                ("[models.MissingMixin]", "MissingMixin"),
                ("[app_io.models.constructor_keywords]", "mixins.0"),
                ("[models.Todo]", "must be abstract"),
                ("[models.BloomerpModel, models.BloomerpModel]", "duplicate mixin"),
            )
            for value, expected in cases:
                with self.subTest(value=value), patch.object(BloomerpSerializedModel, "build_model") as build:
                    invalid.write_text(f"name: Broken\nmixins: {value}\nfields: {{}}")
                    with self.assertRaises(ValueError) as raised:
                        BloomerpModelIO.load_app_models(app)
                    self.assertIn(str(invalid), str(raised.exception))
                    self.assertIn(expected, str(raised.exception))
                    build.assert_not_called()

    def test_invalid_inheritance_precedes_model_registration(self) -> None:
        """Report unknown bases, concrete parents and cycles before creating any class."""
        app = apps.get_app_config("bloomerp")
        with TemporaryDirectory() as directory, patch.object(app, "path", directory):
            root = Path(directory) / "models"
            root.mkdir()
            (root / "a.yaml").write_text("name: A\nextends: B\nmeta: {abstract: true}\nfields: {}")
            for definition, message in (
                ("name: Other", "unknown model 'B'"),
                ("name: B", "meta.abstract: true"),
                ("name: B\nextends: A\nmeta: {abstract: true}", "circular model inheritance"),
            ):
                with self.subTest(definition=definition), patch.object(BloomerpSerializedModel, "build_model") as build:
                    (root / "b.yaml").write_text(f"{definition}\nfields: {{}}")
                    with self.assertRaisesRegex(ValueError, message):
                        BloomerpModelIO.load_app_models(app)
                    build.assert_not_called()

    def test_preflight_validates_all_files_before_registration(self) -> None:
        """A later malformed declaration must fail before an earlier class is built."""
        app = apps.get_app_config("bloomerp")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.bloomerp.toml").write_text('name = "sample"\nmodels_dir = "models"')
            model_dir = root / "models"
            model_dir.mkdir()
            (model_dir / "a.yaml").write_text("name: Valid\nfields: {}")
            invalid = model_dir / "b.yaml"
            cases = [
                ("title: {type: CHAR_FIELD, max_lenght: 20}", ("Broken.title", "max_lenght", "max_length")),
                ("title: {type: CHAR_FIELD}\n  title: {type: DATE_FIELD}", ("Duplicate YAML key", "title")),
                ("owner: {type: FOREIGN_KEY}", ("Broken.owner", "to")),
            ]
            with patch.object(app, "path", directory), patch.object(BloomerpSerializedModel, "build_model") as build:
                for fields, fragments in cases:
                    with self.subTest(fields=fields):
                        invalid.write_text(f"name: Broken\nfields:\n  {fields}")
                        with self.assertRaises(ValueError) as raised:
                            BloomerpModelIO.load_app_models(app)
                        for part in (str(invalid), *fragments):
                            self.assertIn(part, str(raised.exception))
                build.assert_not_called()

    def test_forwarded_and_metadata_only_constructor_options(self) -> None:
        """A registered custom field may consume an option before forwarding Django kwargs."""
        class TaggedField(models.CharField):
            def __init__(self, **kwargs: Any) -> None:
                """Consume the custom tag and forward the remaining CharField arguments."""
                self.tag = kwargs.pop("tag")
                super().__init__(**kwargs)

        FIELD_TYPE_REGISTRY.register("TEST_TAGGED", FieldTypeDefinition(
            id="TestTagged", label="Tagged", model_field_cls=TaggedField,
            construction=FieldConstruction(options=(
                FieldConstructionOption("tag", "Tag", "text", required=True, python_type=str),
            )),
        ))
        self.addCleanup(FIELD_TYPE_REGISTRY.unregister, "TEST_TAGGED")
        declaration = BloomerpSerializedModel.model_validate({
            "name": "Example",
            "fields": {
                "code": {"type": "TEST_TAGGED", "tag": "sku", "max_length": 12, "db_column": "item_code"},
                "owner": {"type": "FOREIGN_KEY", "to": "UnloadedOwner"},
            },
        })
        field_class, kwargs = declaration.fields["code"].constructor()
        code = field_class(**kwargs)
        self.assertEqual((code.tag, code.max_length, code.db_column), ("sku", 12, "item_code"))
        self.assertEqual(declaration.fields["owner"].constructor()[1]["to"], "UnloadedOwner")
