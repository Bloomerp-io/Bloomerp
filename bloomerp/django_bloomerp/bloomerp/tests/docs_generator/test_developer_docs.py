"""Verify documentation generation, preservation, and drift checks."""

import re
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import pytest
from django import forms
from django.apps import apps
from django.db.models import Model
from django.test import SimpleTestCase

from bloomerp.actions.definition import DataviewActionDefinition, ObjectActionDefinition
from bloomerp.actions.registry import (
    DATAVIEW_ACTION_REGISTRY,
    OBJECT_ACTION_REGISTRY,
)
from bloomerp.automation.base_executor import BaseExecutor
from bloomerp.automation.ports import WorkflowNodeOutputPort
from bloomerp.automation.registry import WORKFLOW_NODE_REGISTRY, WorkflowNodeDefinition
from bloomerp.dataviews.registry import DATAVIEW_REGISTRY
from bloomerp.docs_generator.developers.base import (
    BloomerpDocsFolder,
    docs,
    generate_index,
    iter_docs_folders,
)
from bloomerp.docs_generator.developers.builtin_models_docs import (
    generate_builtin_models_docs,
)
from bloomerp.docs_generator.developers.registry_docs import generate_registry_docs
from bloomerp.docs_generator.developers.views_docs import generate_views_docs_index_text
from bloomerp.docs_generator.docstring_examples import parse_docstring_examples
from bloomerp.docs_generator.generator import GENERATED_NOTICE, generate_developer_docs
from bloomerp.form_behaviors.builtins import BUILTIN_ACTIONS
from bloomerp.form_behaviors.definition import (
    BehaviorAction,
    BehaviorActionDefinition,
    BehaviorConfig,
    FormBehavior,
)
from bloomerp.form_behaviors.registry import ACTION_REGISTRY
from bloomerp.router import RouteType
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition


class ConfiguredPortsExecutor(BaseExecutor):
    """Provide a configuration-dependent port hook for reference generation tests."""

    @classmethod
    def get_output_ports(
        cls, config: dict[str, Any] | None = None
    ) -> tuple[WorkflowNodeOutputPort, ...]:
        """Fail if static documentation attempts to resolve configured ports."""
        raise AssertionError("Static documentation must not call configured port hooks")


class GenerateDeveloperDocsTests(SimpleTestCase):
    """Cover the filesystem output used by the repository's docs script."""

    def test_registry_definition_extension_examples(self) -> None:
        """Require and run the extension examples for every documented registry."""
        registries = [
            item.generator_kwargs["registry"]
            for _, item in iter_docs_folders(docs)
            if item.auto_generator is generate_registry_docs
        ]
        for registry in registries:
            definition = registry.registry_item_class
            docstring, examples = parse_docstring_examples(
                definition.__doc__, source=definition.__name__
            )
            with self.subTest(registry=type(registry).__name__):
                self.assertTrue(type(registry).__doc__)
                self.assertTrue(docstring)
                self.assertIn("id", definition.model_fields)
                self.assertNotIn("key", definition.model_fields)
                for lookup_id, entry in registry.items():
                    self.assertTrue(entry.id, lookup_id)
                self.assertGreaterEqual(len(examples), 2)
                pages = generate_registry_docs(registry)
                (guide_path,) = pages.keys() - {Path("builtins.md")}
                guide = pages[guide_path]
                reference = pages[Path("builtins.md")]
                self.assertTrue(guide_path.name.startswith("create-a-custom-"))
                self.assertNotIn("**Usage example**", guide)
                self.assertEqual(reference.count(f"]({guide_path})"), 1)
                namespace: dict[str, Any] = {}
                with patch.object(registry, "_registry", dict(registry.items())):
                    for example in examples:
                        with self.subTest(example=example.title):
                            self.assertEqual(example.kind, "extension")
                            self.assertNotIn(example.body, reference)
                            self.assertIn(
                                f"## {example.title}\n\n{example.body}", guide
                            )
                            snippet = re.search(
                                r"```python\n(.*?)\n```", example.body, re.DOTALL
                            )
                            self.assertIsNotNone(snippet)
                            exec(snippet.group(1), namespace)  # noqa: S102 - Run repository-authored examples.

    def test_registry_guide_requires_an_extension_example(self) -> None:
        """Generate a guide only when the registry supplies an extension example."""
        registry = BaseRegistry(RegistryDefinition)
        usage = """<!--START_BLOOMERP_EXAMPLE title="Use the sample" kind="usage"-->
        Use the registered entry.
        <!--END_BLOOMERP_EXAMPLE-->"""
        definition = RegistryDefinition(id="sample", documentation=usage)
        registry.register(definition)
        self.assertEqual(set(generate_registry_docs(registry)), {Path("builtins.md")})

        extension = """
        <!--START_BLOOMERP_EXAMPLE title="Extend the sample" kind="extension"-->
        Register a new entry.
        <!--END_BLOOMERP_EXAMPLE-->"""
        registry.unregister(definition.id)
        registry.register(
            definition.model_copy(update={"documentation": usage + extension})
        )
        pages = generate_registry_docs(registry)
        guide = pages[Path("create-a-custom-registry.md")]
        self.assertIn("Register a new entry.", guide)
        self.assertNotIn("Use the registered entry.", guide)
        self.assertIn("Use the registered entry.", pages[Path("builtins.md")])
        self.assertNotIn("Register a new entry.", pages[Path("builtins.md")])

    def test_workflow_catalog_groups_nodes_by_type(self) -> None:
        """Check heading depth and registration order for each workflow category."""
        folder = dict(iter_docs_folders(docs))[Path("automation")]
        reference = generate_registry_docs(**folder.generator_kwargs)[
            Path("builtins.md")
        ]
        sections = re.split(r"^## ", reference, flags=re.MULTILINE)[1:]
        groups = dict(section.split("\n", 1) for section in sections)
        self.assertEqual(
            list(groups),
            ["WorkflowNodeDefinition", "Triggers", "Actions", "Flow nodes"],
        )
        for node_type, heading in (
            ("TRIGGER", "Triggers"),
            ("ACTION", "Actions"),
            ("FLOW", "Flow nodes"),
        ):
            with self.subTest(node_type=node_type):
                self.assertEqual(
                    re.findall(r"^### (.+)$", groups[heading], flags=re.MULTILINE),
                    [node.name for node in WORKFLOW_NODE_REGISTRY.for_type(node_type)],
                )
        self.assertIn("#### Extract an order quantity", groups["Actions"])
        ungrouped = generate_registry_docs(WORKFLOW_NODE_REGISTRY)[Path("builtins.md")]
        self.assertNotIn("## Triggers\n", ungrouped)

    def test_action_catalogs_list_registered_ids_and_model_scopes(self) -> None:
        """Use the live action definitions to document IDs and model scope."""
        dataview = generate_registry_docs(DATAVIEW_ACTION_REGISTRY)[Path("builtins.md")]
        objects = generate_registry_docs(OBJECT_ACTION_REGISTRY)[Path("builtins.md")]
        for catalog, registry in (
            (dataview, DATAVIEW_ACTION_REGISTRY),
            (objects, OBJECT_ACTION_REGISTRY),
        ):
            for definition in registry.values():
                with self.subTest(action=definition.id):
                    self.assertIn(f"**ID** `{definition.id}`", catalog)
        self.assertIn("**Models** All models", objects)
        self.assertIn("**Models** `bloomerp.sqlquery`", objects)
        self.assertIn("**Models** `bloomerp.filenode`", objects)
        self.assertIn("**Models** All models", dataview)
        for key, label in (
            ("calendar-filter", "bloomerp.calendarevent"),
            ("create-voip-connection", "bloomerp.voipconnection"),
            ("create-workspace", "bloomerp.workspace"),
            ("export-tutorial-yaml", "bloomerp.tutorial"),
        ):
            with self.subTest(action=key):
                entry = dataview.split(f"**ID** `{key}`", 1)[1].split("\n## ", 1)[0]
                self.assertIn(f"**Models** `{label}`", entry)

    def test_actions_resolve_router_model_selectors(self) -> None:
        """Support exact classes, class lists, and deferred selectors with matching documentation."""
        file_node = apps.get_model("bloomerp", "FileNode")
        sql_query = apps.get_model("bloomerp", "SqlQuery")

        def selected_models() -> list[type[Model]]:
            """Supply the action's scope once Django has loaded its models."""
            return [file_node, sql_query]

        for definition, registry in (
            (ObjectActionDefinition, OBJECT_ACTION_REGISTRY),
            (DataviewActionDefinition, DATAVIEW_ACTION_REGISTRY),
        ):
            with self.subTest(definition=definition.__name__):
                single = definition(id="test-single-model", models=file_node)
                self.assertTrue(single.applies_to_model(file_node))
                self.assertFalse(single.applies_to_model(sql_query))
                multi = definition(
                    id="test-multiple-models", models=[file_node, sql_query]
                )
                self.assertTrue(multi.applies_to_model(sql_query))
                deferred = definition(id="test-deferred-models", models=selected_models)
                self.assertTrue(deferred.applies_to_model(sql_query))
                self.assertFalse(
                    definition(id="test-no-models", models=None).applies_to_model(
                        file_node
                    )
                )
                self.assertTrue(
                    definition(id="test-all-models").applies_to_model(file_node)
                )
                with patch.dict(registry._registry, {deferred.id: deferred}):
                    catalog = generate_registry_docs(registry)[Path("builtins.md")]
                self.assertIn(
                    "**Models** `bloomerp.filenode`, `bloomerp.sqlquery`", catalog
                )

    def test_form_behavior_action_definition_fields_are_documented(self) -> None:
        """Check source descriptions for all fields and rows for public settings."""
        reference = generate_registry_docs(ACTION_REGISTRY)[Path("builtins.md")]
        for name, field in BehaviorActionDefinition.model_fields.items():
            with self.subTest(field=name):
                self.assertTrue(field.description and field.description.strip())
                if name == "documentation":
                    self.assertNotIn(field.description, reference)
                    continue
                self.assertIn(f"| `{name}` |", reference)
                self.assertIn(field.description, reference)

    def test_form_behavior_examples_declare_every_built_in_action(self) -> None:
        """Build each published action and verify it round-trips in the rule schema."""
        builtins = generate_registry_docs(ACTION_REGISTRY)[Path("builtins.md")]
        self.assertNotIn("BLOOMERP_EXAMPLE", builtins)
        for definition in BUILTIN_ACTIONS:
            with self.subTest(action=definition.id):
                entry = builtins.split(f"**ID** `{definition.id}`", 1)[1].split(
                    "\n## ", 1
                )[0]
                snippet = re.search(r"```python\n(.*?)\n```", entry, re.DOTALL)
                self.assertIsNotNone(snippet)
                namespace: dict[str, Any] = {}
                exec(snippet.group(1), namespace)  # noqa: S102 - Run repository-authored examples.
                action = namespace["action"]
                self.assertIsInstance(action, BehaviorAction)
                self.assertEqual(action.action, definition.id)
                self.assertEqual(
                    action.target_field is not None, definition.requires_target_field
                )
                rules = BehaviorConfig(
                    behaviors=[FormBehavior(id="example", actions=[action])]
                )
                self.assertEqual(
                    BehaviorConfig.model_validate(rules.to_storage()), rules
                )

    def test_form_behavior_options_reflect_target_and_mode(self) -> None:
        """Keep mode-specific keys, choice values, and policy descriptions apart."""
        reference = pytest.importorskip(
            "bloomerp.docs_generator.developers.form_behaviors",
            reason="The dedicated form behavior configuration reference is pending.",
        )
        builtins = reference.render_form_behavior_builtins()
        fetch = builtins.split("## Fetch", 1)[1].split("\n## ", 1)[0]
        scalar, populate, per_row = fetch.split("### Configuration · ")[1:]
        self.assertNotIn("| `mode` |", scalar)
        self.assertIn("| `column_mappings` |", populate)
        self.assertIn("`'replace_unsaved'`", populate)
        self.assertIn("populate only when there are no active rows", populate)
        self.assertIn("skips the entire update if any row has a saved ID", populate)
        self.assertIn("write only when the destination is empty", scalar)
        self.assertNotIn("| `target_column` |", populate)
        self.assertIn("| `target_column` |", per_row)
        self.assertNotIn("| `column_mappings` |", per_row)
        self.assertIn(
            "write only when the destination is empty or numerically zero", builtins
        )
        self.assertIn("This action takes no configuration options.", builtins)

    def test_docstring_examples_keep_prose_and_markdown(self) -> None:
        """Preserve prose, example order, and indented Markdown body lines."""
        prose, examples = parse_docstring_examples(
            """Introduce the model.

            <!--START_BLOOMERP_EXAMPLE title="Use a model" kind="usage"-->
            ```python
            if enabled:
                load()
            ```
            <!--END_BLOOMERP_EXAMPLE-->

            <!--START_BLOOMERP_EXAMPLE kind='extension' title='Add a hook'-->
            Add the hook.
            <!--END_BLOOMERP_EXAMPLE-->

            Learn more in the reference.
            """,
            source="SampleModel",
        )
        self.assertEqual(prose.splitlines()[0], "Introduce the model.")
        self.assertEqual(prose.splitlines()[-1], "Learn more in the reference.")
        self.assertEqual(
            [(example.title, example.kind) for example in examples],
            [
                ("Use a model", "usage"),
                ("Add a hook", "extension"),
            ],
        )
        self.assertIn("if enabled:\n    load()", examples[0].body)

    def test_docstring_example_errors_include_the_source(self) -> None:
        """Reject invalid categories, attributes, and broken marker boundaries."""
        opening = '<!--START_BLOOMERP_EXAMPLE title="A model" kind="usage"-->'
        cases = (
            (opening.replace("usage", "testing"), "Example kind must be"),
            (
                opening.replace('title="A model"', 'id="model"'),
                "example attribute 'id'",
            ),
            (
                opening.replace('title="A model"', 'title=""'),
                "An example needs a title",
            ),
            ("<!--END_BLOOMERP_EXAMPLE-->", "Unmatched example end marker"),
            (opening, "Unclosed example"),
            (f"{opening}\n{opening}", "Example blocks cannot be nested"),
        )
        for docstring, message in cases:
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(ValueError, rf"SampleModel:\d+: .*{message}"),
            ):
                parse_docstring_examples(docstring, source="SampleModel")

    def test_built_in_models_are_documented_by_module(self) -> None:
        """List every installed built-in model and render its real schema and examples."""
        pages = generate_builtin_models_docs()
        catalog = "\n".join(pages.values())
        files = pages[Path("files.md")]
        for model in apps.get_app_config("bloomerp").get_models():
            if model.__module__.startswith("bloomerp.models."):
                with self.subTest(model=model.__name__):
                    self.assertRegex(
                        catalog,
                        rf"\[{model.__name__}\]\([^)]*#{model._meta.model_name}\)",
                    )
        self.assertIn("# File Management models", files)
        self.assertIn("[FileReference](#filereference) · Internal", files)
        self.assertIn("Stored files and folders managed by Bloomerp.", files)
        self.assertIn("A file node owns the stored bytes.", files)
        self.assertIn("**Database table** `bloomerp_file_reference`", files)
        self.assertIn(
            "| `file` | `ForeignKey` to `bloomerp.FileNode` | `file_id` | No |", files
        )
        self.assertIn("| `content_object` | `GenericForeignKey` | — | — |", files)
        self.assertIn(
            "| `content_types` | `ManyToManyField` to `contenttypes.ContentType` | — | — |",
            files,
        )
        self.assertNotIn("DocumentTemplate(id,", files)
        self.assertIn(
            "The name of the todo",
            pages[Path("todos_and_initiatives.md")],
        )
        self.assertIn("### Attach a stored file to a to-do\n\n**Usage example**", files)
        self.assertNotIn("BLOOMERP_EXAMPLE", files)

    def test_builtin_dataview_fields_have_descriptions(self) -> None:
        """Require a source description for every built-in dataview setting."""
        for definition in DATAVIEW_REGISTRY.values():
            for name, field in definition.config_cls.model_fields.items():
                with self.subTest(dataview=definition.id, field=name):
                    self.assertTrue(field.description and field.description.strip())

    def test_dataview_examples_recreate_screenshot_configurations(self) -> None:
        """Execute every documented constructor and compare it with the shared example."""
        example_source = pytest.importorskip(
            "bloomerp.docs_generator.developers.dataview_examples",
            reason="The dedicated dataview screenshot fixtures are pending.",
        )
        reference = pytest.importorskip("bloomerp.docs_generator.developers.dataviews")
        examples = example_source.dataview_examples()
        definitions = reference.built_in_dataviews()
        self.assertCountEqual(examples, [definition.id for definition in definitions])
        snippets = re.findall(
            r"\*\*Example configuration for [^\n]+\*\*\n\n```python\n(.*?)\n```",
            reference.render_dataview_reference(),
            re.DOTALL,
        )
        for definition, snippet in zip(definitions, snippets, strict=True):
            with self.subTest(dataview=definition.id):
                namespace: dict[str, Any] = {}
                exec(snippet, namespace)  # noqa: S102 - Run repository-authored examples.
                self.assertIsInstance(namespace["dataview"], definition.config_cls)
                self.assertEqual(
                    namespace["dataview"], examples[definition.id].configuration
                )

    def test_generate_index_creates_the_declared_folder(self) -> None:
        """Create a nested index with its declared title and no empty browse heading."""
        with TemporaryDirectory() as directory:
            root = Path(directory) / "developers"
            views = BloomerpDocsFolder(
                "views",
                "Views",
                children=(BloomerpDocsFolder("custom-views", "Extend a view"),),
            )
            _, (path, folder) = iter_docs_folders(views)
            content = generate_index(folder, folder_path=path, docs_root=root)

            self.assertEqual(
                (root / "views/custom-views/index.md").read_text(encoding="utf-8"),
                content,
            )
            self.assertIn("# Extend a view\n", content)
            self.assertIn("<!-- BEGIN MANUAL -->\n<!-- END MANUAL -->", content)
            self.assertIn("<!-- BEGIN GENERATED: topic-index -->", content)
            self.assertNotIn("## Browse this section", content)

            parent = generate_index(views, docs_root=root)
            self.assertIn(
                "## Browse this section\n\n- [Extend a view](custom-views/index.md)",
                parent,
            )

    def test_view_index_prefers_route_documentation(self) -> None:
        """Explain a route type from its authored docs and fall back to its description."""
        route_type = RouteType.MODEL
        summary_only = route_type.definition.model_copy(update={"documentation": ""})
        with patch.object(route_type, "_definition", summary_only):
            self.assertEqual(
                generate_views_docs_index_text(route_type),
                summary_only.description,
            )
        documentation = "Start here to build a model collection view."
        definition = route_type.definition.model_copy(
            update={"documentation": documentation}
        )
        with patch.object(route_type, "_definition", definition):
            self.assertEqual(generate_views_docs_index_text(route_type), documentation)

    def test_generate_and_check_preserve_manual_text(self) -> None:
        """Sync the declared folders while preserving tagged prose and allowed files."""
        with TemporaryDirectory() as directory:
            root = Path(directory) / "developers"
            views = root / "views"
            views.mkdir(parents=True)
            index = views / "index.md"
            intro = (
                b"# Views\r\n\r\n<!-- BEGIN MANUAL -->\r\n"
                b"Write an extension.\r\n<!-- END MANUAL -->\r\n\r\n"
            )
            end = b"<!-- END GENERATED: topic-index -->\r\n"
            source = (
                intro.replace(b"# Views", b"# Previous heading", 1)
                + b"<!-- BEGIN GENERATED: topic-index -->\r\nOld index.\r\n"
                + end
            )
            index.write_bytes(source)
            manual = views / "guide.md"
            manual.write_text("# Create a view\n", encoding="utf-8")
            registry_folder = root / "workspaces/tiles"
            registry_folder.mkdir(parents=True)
            stale = registry_folder / "old.md"
            stale.write_text("# Stale page\n", encoding="utf-8")
            automation = root / "automation"
            automation.mkdir()
            obsolete_guide = automation / "create-a-custom-old-node.md"
            obsolete_guide.write_text(
                f"# Old guide\n\n{GENERATED_NOTICE}\n", encoding="utf-8"
            )
            router_reference = views / "router/route-types.md"

            with self.assertRaisesRegex(ValueError, "out of date"):
                generate_developer_docs(root, check=True, stdout=StringIO())
            self.assertEqual(index.read_bytes(), source)
            self.assertTrue(stale.is_file())
            self.assertTrue(obsolete_guide.is_file())
            self.assertFalse(router_reference.exists())

            stdout = StringIO()
            generate_developer_docs(root, check=False, stdout=stdout)
            result = index.read_bytes()
            self.assertTrue(result.startswith(intro))
            self.assertIn(b"- [Create a view](guide.md)\r\n", result)
            self.assertIn(b"- [Router](router/index.md)\r\n" + end, result)
            self.assertEqual(manual.read_text(encoding="utf-8"), "# Create a view\n")
            self.assertFalse(stale.exists())
            self.assertFalse(obsolete_guide.exists())
            self.assertIn(f"Removed {stale.resolve()}", stdout.getvalue())

            for folder_path, item in iter_docs_folders(docs):
                with self.subTest(folder=str(folder_path)):
                    self.assertTrue((root / folder_path / "index.md").is_file())
                    if item.auto_generator is generate_registry_docs:
                        registry = item.generator_kwargs["registry"]
                        catalog = (root / folder_path / "builtins.md").read_text(
                            encoding="utf-8"
                        )
                        self.assertIn(registry.registry_item_class.__name__, catalog)
                        self.assertIn("| `id` |", catalog)
                        self.assertNotIn("| `documentation` |", catalog)
            self.assertIn(
                "**ID** `file` · **Lookup ID** `file@1`",
                (root / "agent/artifacts/builtins.md").read_text(encoding="utf-8"),
            )
            router = router_reference.read_text(encoding="utf-8")
            self.assertIn(
                "| `component` | http | `/components/widgets/preview/` | `components_` |",
                router,
            )
            self.assertIn("| `url_name` |", router)
            for route_type in RouteType:
                with self.subTest(route_type=route_type):
                    self.assertTrue(route_type.definition.documentation.strip())
                    self.assertIn(
                        f"### `{route_type.value}`\n\n{generate_views_docs_index_text(route_type)}",
                        router,
                    )
            models_index = (root / "models/builtins/index.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("[File Management models](files.md)", models_index)
            self.assertTrue(models_index.startswith("# Built-in models\n"))
            automation_index = (automation / "index.md").read_text(encoding="utf-8")
            self.assertIn(
                "[Create a custom workflow node](create-a-custom-workflow-node.md)",
                automation_index,
            )
            model_views = views / "model-views"
            views_index = (model_views / "index.md").read_text(encoding="utf-8")
            self.assertIn(generate_views_docs_index_text(RouteType.MODEL), views_index)
            self.assertIn("[Built-in views](builtins.md)", views_index)
            model_catalog = (model_views / "builtins.md").read_text(encoding="utf-8")
            self.assertEqual(model_catalog.count("## BloomerpListView\n"), 1)
            self.assertIn("| `model` |", model_catalog)
            self.assertNotIn("| `detail` |", model_catalog)
            api_views = root / "api/api-views"
            api_index = (api_views / "index.md").read_text(encoding="utf-8")
            api_catalog = (api_views / "builtins.md").read_text(encoding="utf-8")
            for route_type in (
                RouteType.API,
                RouteType.API_MODEL,
                RouteType.API_DETAIL,
            ):
                with self.subTest(route_type=route_type):
                    self.assertIn(generate_views_docs_index_text(route_type), api_index)
                    self.assertIn(f"| `{route_type.value}` |", api_catalog)

            stdout = StringIO()
            generate_developer_docs(root, check=True, stdout=stdout)
            self.assertEqual(index.read_bytes(), result)
            self.assertIn("Developer documentation is up to date.", stdout.getvalue())

    def test_workflow_parameters_follow_registered_forms(self) -> None:
        """Include inherited fields and distinguish empty forms from missing forms."""
        reference = generate_registry_docs(WORKFLOW_NODE_REGISTRY)[Path("builtins.md")]
        self.assertNotIn("| `icon` |", reference)
        for entry in WORKFLOW_NODE_REGISTRY.values():
            with self.subTest(node=entry.id):
                node = reference.split(f"**ID** `{entry.id}`", 1)[1].split("\n## ", 1)[
                    0
                ]
                self.assertIn(f"**Type** `{entry.type}`", node)
                form = entry.executor_cls.config_form if entry.executor_cls else None
                if form is None:
                    self.assertIn("No configuration form is declared.", node)
                elif not form.base_fields:
                    self.assertIn("No parameters are declared.", node)
                else:
                    for name, field in form.base_fields.items():
                        self.assertIn(f"| `{name}` | `{type(field).__name__}` |", node)

    def test_workflow_parameter_reference_uses_static_metadata(self) -> None:
        """Document custom fields without executing providers or leaking secrets."""

        def dynamic_initial() -> str:
            """Fail if documentation evaluates the callable initial value."""
            raise AssertionError("Unexpected initial value evaluation")

        class ExampleForm(forms.Form):
            """Declare custom fields for the generated reference."""

            count = forms.IntegerField(initial=0, min_value=0, help_text="Rows | items")
            mode = forms.ChoiceField(
                choices=[("all", "All"), ("one", "One")], required=False
            )
            dynamic = forms.CharField(initial=dynamic_initial)
            secret = forms.CharField(
                initial="private-value", widget=forms.PasswordInput
            )

        entry = WorkflowNodeDefinition(
            "DOCS_TEST",
            "FLOW",
            "Sample",
            "Sample node",
            ConfiguredPortsExecutor,
            "test-icon",
        )
        registry = BaseRegistry(WorkflowNodeDefinition)
        registry.register(entry)
        with patch.object(ConfiguredPortsExecutor, "config_form", ExampleForm):
            page = generate_registry_docs(registry)[Path("builtins.md")]
        self.assertIn(
            r"| `count` | `IntegerField` | Yes | `0` | Rows \| items<br>Minimum: `0` |",
            page,
        )
        self.assertIn(
            "| `mode` | `ChoiceField` | No | — | Mode<br>Choices: `all`, `one` |", page
        )
        self.assertIn("| `dynamic` | `CharField` | Yes | Dynamic |", page)
        self.assertNotIn("private-value", page)
        self.assertNotIn("test-icon", page)

    def test_workflow_reference_marks_configuration_dependent_ports(self) -> None:
        """Describe dynamic ports without calling the hook or listing an implicit port."""
        reference_source = pytest.importorskip(
            "bloomerp.docs_generator.developers.workflow_nodes",
            reason="The dedicated workflow ports reference is pending.",
        )
        definition = WorkflowNodeDefinition(
            "REFERENCE_CONFIGURED_PORTS",
            "FLOW",
            "Reference configured ports",
            "A configuration-dependent test node.",
            ConfiguredPortsExecutor,
            documentation="""
            <!--START_BLOOMERP_EXAMPLE title="Connect a configured port" kind="extension"-->
            Select the output in the workflow editor.
            <!--END_BLOOMERP_EXAMPLE-->
            """,
        )
        WORKFLOW_NODE_REGISTRY.register(definition.id, definition)
        self.addCleanup(WORKFLOW_NODE_REGISTRY.unregister, definition.id)

        reference = reference_source.render_workflow_node_reference()
        node = reference.split("### Reference configured ports\n", 1)[1].split(
            "\n### ", 1
        )[0]
        self.assertIn(
            "The configured parameters determine this node's output ports.", node
        )
        self.assertIn(
            "#### Connect a configured port\n\nSelect the output in the workflow editor.",
            node,
        )
        self.assertNotIn("BLOOMERP_EXAMPLE", node)
        self.assertNotIn("| `default` |", node)

    def test_invalid_marker_fails_before_writing(self) -> None:
        """Validate marker pairs before creating any generated files."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            index = root / "index.md"
            source = "# Developers\n\n<!-- BEGIN GENERATED: topic-index -->\n"
            index.write_text(source, encoding="utf-8")

            with self.assertRaisesRegex(
                ValueError, "index.md: Unclosed generated section"
            ):
                generate_developer_docs(root, check=False, stdout=StringIO())

            self.assertEqual(list(root.iterdir()), [index])
            self.assertEqual(index.read_text(encoding="utf-8"), source)
