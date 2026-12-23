"""Exercise discovery in a fresh Django process, with real installed app packages."""

import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

from bloomerp.cli.app.init import create_app


def test_consumer_app_population(tmp_path: Path) -> None:
    """Discover mixed, Python-only and YAML-only apps while leaving ordinary Django apps alone."""
    mixed = create_app("mixed", tmp_path)
    python_only = create_app("python_only", tmp_path)
    yaml_only = create_app("yaml_only", tmp_path)
    (mixed / "models" / "__init__.py").write_text(dedent("""\
        from django.db import models

        class PythonOrder(models.Model):
            customer = models.ForeignKey("Customer", on_delete=models.CASCADE)

        __all__ = ["PythonOrder"]
    """))
    (mixed / "models" / "customer.yaml").write_text(dedent("""\
        name: Customer
        fields:
          order: {type: FOREIGN_KEY, to: PythonOrder, related_name: customers}
    """))
    (mixed / "modules").mkdir()
    (mixed / "modules" / "__init__.py").write_text(dedent("""\
        from bloomerp.modules.definition import BloomerpModule

        class PythonSales(BloomerpModule):
            id = "python_sales"
            name = "Python sales"
    """))
    (mixed / "modules" / "sales.yaml").write_text("id: yaml_sales\nname: YAML sales\ncode: YS")
    (python_only / "models" / "__init__.py").rename(python_only / "models.py")
    (python_only / "models" / "sample.py").unlink()
    (python_only / "models").rmdir()
    (python_only / "models.py").write_text("from django.db import models\nclass Product(models.Model): pass")
    (yaml_only / "models").rename(yaml_only / "definitions")
    (yaml_only / "definitions" / "__init__.py").unlink()
    (yaml_only / "definitions" / "sample.py").unlink()
    (yaml_only / "mixins.py").write_text(dedent("""\
        from typing import Any
        from django.core.exceptions import ValidationError
        from django.db import models

        class NormalizeCode:
            def clean(self) -> None:
                '''Normalize the value before the next mixin validates it.'''
                self.code = self.code.strip().upper()
                super().clean()

            def save(self, *args: Any, **kwargs: Any) -> None:
                '''Pass the original save options through to the YAML parent.'''
                self.code = self.code.strip().upper()
                super().save(*args, **kwargs)

        class CheckCode(models.Model):
            class Meta:
                abstract = True

            def clean(self) -> None:
                '''Check the normalized code before delegating to the parent.'''
                super().clean()
                if self.code != "ABC":
                    raise ValidationError({"code": "Unknown ledger code"})
    """))
    (yaml_only / "definitions" / "ledger.yaml").write_text(dedent("""\
        name: Ledger
        extends: Record
        mixins:
          - mixins.NormalizeCode
          - mixins.CheckCode
        fields:
          code: {type: CHAR_FIELD, max_length: 20}
    """))
    (yaml_only / "definitions" / "record.yaml").write_text(dedent("""\
        name: Record
        meta: {abstract: true}
        fields:
          code: {type: CHAR_FIELD, max_length: 10}
          active: {type: BOOLEAN_FIELD, default: true}
    """))
    manifest = yaml_only / "app.bloomerp.toml"
    manifest.write_text('models_dir = "definitions"\nmodules_dir = "catalog"\n' + manifest.read_text())
    (yaml_only / "catalog").mkdir()
    (yaml_only / "catalog" / "books.yaml").write_text("id: books\nname: Books\ncode: BK")
    plain = tmp_path / "ordinary_app"
    (plain / "modules").mkdir(parents=True)
    (plain / "__init__.py").touch()
    (plain / "modules" / "unrelated.yaml").write_text("not a module declaration")
    (tmp_path / "consumer_settings.py").write_text(dedent("""\
        from config.settings import *
        INSTALLED_APPS = [*INSTALLED_APPS, "apps.mixed", "apps.python_only", "apps.yaml_only", "ordinary_app"]
    """))
    script = dedent("""\
        import django
        django.setup()
        from importlib import import_module
        from pathlib import Path
        from unittest.mock import patch
        from django.apps import apps
        from django.core.exceptions import ValidationError
        from django.core.management.sql import emit_post_migrate_signal, emit_pre_migrate_signal
        from django.db.migrations.state import ModelState
        from django.db.migrations.writer import MigrationWriter
        from bloomerp.config.definition import BloomerpAppConfig
        from bloomerp.app_io.models import BloomerpModelIO
        from bloomerp.app_io.modules import BloomerpModuleIO
        from bloomerp.modules.definition import MODULE_REGISTRY
        from apps.mixed.models import Customer, PythonOrder
        from apps.python_only.models import Product
        from apps.yaml_only.mixins import CheckCode, NormalizeCode
        from apps.yaml_only.models import Ledger, Record

        mixed = apps.get_app_config("mixed")
        yaml_only = apps.get_app_config("yaml_only")
        assert isinstance(mixed, BloomerpAppConfig)
        assert Customer._meta.get_field("order").related_model is PythonOrder
        assert PythonOrder._meta.get_field("customer").related_model is Customer
        assert set(mixed.models_module.__all__) == {"Customer", "PythonOrder"}
        assert apps.get_model("python_only.Product") is Product
        assert apps.get_model("yaml_only.Ledger") is Ledger
        assert issubclass(Ledger, Record) and Record._meta.abstract
        assert Ledger.__bases__ == (NormalizeCode, CheckCode, Record)
        bases = ModelState.from_model(Ledger).bases
        assert NormalizeCode in bases and CheckCode not in bases and Record not in bases
        assert "apps.yaml_only.mixins.NormalizeCode" in MigrationWriter.serialize(bases)[0]
        ledger = Ledger(code=" abc ")
        ledger.clean()
        assert ledger.code == "ABC"
        ledger.code = "unknown"
        try:
            ledger.clean()
        except ValidationError as error:
            assert error.message_dict == {"code": ["Unknown ledger code"]}
        else:
            raise AssertionError("The validation mixin did not run")
        with patch.object(Record, "save", autospec=True) as save:
            ledger.code = " abc "
            ledger.save(update_fields=["code"])
            save.assert_called_once_with(ledger, update_fields=["code"])
            assert ledger.code == "ABC"
        assert list(yaml_only.get_models()) == [Ledger]
        assert Ledger._meta.get_field("active").default is True
        assert Ledger._meta.get_field("code").max_length == 20
        assert Record._meta.get_field("code").max_length == 10
        assert yaml_only.models_module is import_module("apps.yaml_only.models")
        assert import_module("apps.yaml_only").models is yaml_only.models_module
        assert apps.get_app_config("ordinary_app").models_module is None
        for signal, emit in [("pre_migrate", emit_pre_migrate_signal), ("post_migrate", emit_post_migrate_signal)]:
            with patch(f"django.db.models.signals.{signal}.send") as send:
                emit(verbosity=0, interactive=False, db="default")
                senders = [call.kwargs["sender"] for call in send.call_args_list]
                assert yaml_only in senders and mixed in senders
        assert MODULE_REGISTRY.get("books").owner_app_label == "yaml_only"
        assert MODULE_REGISTRY.get("yaml_sales").owner_app_label == "mixed"
        assert MODULE_REGISTRY.get("python_sales").owner_app_label == "mixed"
        mixed.import_models()
        yaml_only.import_models()
        assert mixed.get_model("Customer") is Customer
        assert yaml_only.get_model("Ledger") is Ledger
        assert yaml_only.models_module.Record is Record

        root = Path(mixed.path) / "models"
        (root / "a.yaml").write_text("name: BeforeCollision\\nfields: {}")
        collision = root / "z.yaml"
        for name in ["pythonorder", "CUSTOMER"]:
            collision.write_text(f"name: {name}\\nfields: {{}}")
            try:
                mixed.import_models()
            except ValueError as exc:
                assert str(collision) in str(exc), exc
            else:
                raise AssertionError(name)
            assert "beforecollision" not in mixed.models
        manifest = Path(yaml_only.path) / "app.bloomerp.toml"
        for key, reader in [("models_dir", BloomerpModelIO), ("modules_dir", BloomerpModuleIO)]:
            manifest.write_text(f'name="yaml_only"\\n{key}="missing"\\n')
            try:
                list(reader.iter_declarations(yaml_only))
            except ValueError as exc:
                assert key in str(exc) and "missing" in str(exc), exc
            else:
                raise AssertionError(key)
    """)
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "consumer_settings",
        "PYTHONPATH": os.pathsep.join([str(tmp_path), os.getcwd(), os.environ.get("PYTHONPATH", "")]),
    }
    result = subprocess.run([sys.executable, "-B", "-c", script], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
