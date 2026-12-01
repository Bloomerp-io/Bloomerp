from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.apps import apps
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from bloomerp.management.commands.generate_test_cases import (
    GENERATED_FILE_HEADER,
    SUPPORTED_FUNCTIONALITIES,
    Command,
    GeneratedTestCase,
)
from bloomerp.mcp.definition import McpResourceTemplate
from bloomerp.models.project_management.todo import Todo
from bloomerp.router import RouteType, router


class GenerateTestCasesCommandTests(SimpleTestCase):
    def test_mcp_tools_and_resources_use_mcp_scenarios(self) -> None:
        """Generate executable MCP scaffolds for tools, resources, and templates."""
        command = Command(stdout=StringIO())
        app_config = apps.get_app_config("bloomerp")
        generated = command._discover_views(app_config)
        for definition in ("get_content_type", "workflow_resource", "policy_resource"):
            with self.subTest(definition=definition):
                cases = [case for case in generated if f"`{definition}`" in case.content]
                self.assertEqual(len(cases), 1)
                case = cases[0]
                self.assertIn("BloomerpMcpViewTestCase", case.content)
                self.assertIn("    McpRequestScenario,", case.content)
                self.assertIn("list[McpRequestScenario]", case.content)
                compile(case.content, str(case.target), "exec")
                self.assertIn("tests/views/mcp/", case.target.as_posix())

        resource = next(
            route for route in router.get_mcp_resources()
            if route.mcp.uri == "bloomerp://guides/create-workflow"
        )
        template = replace(resource, mcp=McpResourceTemplate(
            uri_template="bloomerp://nodes/{subtype}",
        ))
        with patch.object(router, "get_routes_by_app", return_value=[template]):
            generated_template = command._discover_views(app_config)
        self.assertEqual(len(generated_template), 1)
        self.assertIn("BloomerpMcpViewTestCase", generated_template[0].content)
        self.assertIn("list[McpRequestScenario]", generated_template[0].content)

    def setUp(self):
        self.command = Command(stdout=StringIO())
        self.app_config = apps.get_app_config("bloomerp")

    def test_functionality_selection_is_normalized_and_validated(self):
        """
        Use case: A developer selects categories on the command line.
        Expected result: Names are normalized, deduplicated, and validated.
        """
        # 1. Normalize hyphenated names and remove duplicates in input order.
        self.assertEqual(
            self.command._parse_functionalities(
                "views, workflow-nodes, views"
            ),
            ("views", "workflow_nodes"),
        )

        # 2. Expand the explicit all alias to every supported category.
        self.assertEqual(
            self.command._parse_functionalities("all"),
            SUPPORTED_FUNCTIONALITIES,
        )

        # 3. Reject unknown categories with an actionable command error.
        with self.assertRaisesRegex(CommandError, "Unsupported functionality"):
            self.command._parse_functionalities("views,unknown")

    def test_model_target_mirrors_its_source_directory(self):
        """
        Use case: A model lives in a nested source package.
        Expected result: Its generated test mirrors that nesting under tests/models.
        """
        # 1. Discover the real Todo model test skeleton.
        generated = self.command._discover_models(self.app_config)
        todo_case = next(
            test_case
            for test_case in generated
            if "from bloomerp.models.project_management.todo import Todo"
            in test_case.content
        )

        # 2. Confirm its source nesting and non-redundant name are preserved.
        relative_target = todo_case.target.relative_to(self.app_config.path)
        self.assertEqual(
            relative_target,
            Path("tests/models/project_management/test_todo_model.py"),
        )
        self.assertIn("class TestTodoModel(BloomerpModelTestCase):", todo_case.content)
        self.assertIn("    ModelScenario,", todo_case.content)
        self.assertIn("    ExpectedModelException,", todo_case.content)
        self.assertIn(
            "def get_test_scenarios(self) -> list[ModelScenario[Todo]]:",
            todo_case.content,
        )

    def test_route_discovery_groups_registrations_by_source_definition(self):
        """
        Use case: One view implementation is registered under multiple route names.
        Expected result: The command emits one nested test class for that implementation.
        """
        # 1. Discover view skeletons from the populated application router.
        generated = self.command._discover_views(self.app_config)
        targets = [test_case.target for test_case in generated]

        # 2. Confirm each implementation has one unique nested target.
        self.assertEqual(len(targets), len(set(targets)))
        self.assertTrue(
            any("tests/views/generic/" in target.as_posix() for target in targets)
        )

        # 3. Confirm route expansions are represented by one selected context.
        self.assertTrue(all("route_url_names" not in case.content for case in generated))
        generic_model_case = next(
            case for case in generated if "class TestBloomerpListView" in case.content
        )
        self.assertIn("BloomerpModelViewTestCase", generic_model_case.content)
        self.assertIn("model = None", generic_model_case.content)

        # 4. Populate a model automatically when the route has exactly one model.
        submit_case = next(
            case for case in generated if "class TestSubmitFormView" in case.content
        )
        self.assertIn("from bloomerp.models.forms.form import Form", submit_case.content)
        self.assertIn("BloomerpDetailViewTestCase", submit_case.content)
        self.assertIn("view_name = 'submit'", submit_case.content)
        self.assertIn("model = Form", submit_case.content)
        self.assertIn(
            '"""Tests class `SubmitFormView` from '
            '`bloomerp/views/forms/submit.py`."""',
            submit_case.content,
        )
        self.assertIn("    ExpectedResult,", submit_case.content)
        self.assertIn("    RequestScenario,", submit_case.content)
        self.assertIn("    ModelRequestScenario,", submit_case.content)
        self.assertIn(
            "def get_test_scenarios(self) -> list[RequestScenario]:",
            submit_case.content,
        )

        # 5. Include all API route families with their specialized base classes.
        api_case = next(
            case
            for case in generated
            if "class TestBloomerpApiRootView" in case.content
        )
        self.assertIn("BloomerpAPIViewTestCase", api_case.content)
        self.assertIn("    ExpectedResult,", api_case.content)
        self.assertIn("    RequestScenario,", api_case.content)

        api_model_case = next(
            case
            for case in generated
            if "class TestBloomerpListApiView" in case.content
        )
        self.assertIn("BloomerpAPIModelViewTestCase", api_model_case.content)
        self.assertIn("    ModelRequestScenario,", api_model_case.content)

        api_detail_case = next(
            case
            for case in generated
            if "class TestBloomerpDetailApiView" in case.content
        )
        self.assertIn("BloomerpAPIDetailViewTestCase", api_detail_case.content)
        self.assertIn("    ModelRequestScenario,", api_detail_case.content)

    def test_component_skeleton_imports_request_scenario_classes(self):
        """
        Use case: A developer implements a generated component test.
        Expected result: The request setup and expected-result classes are imported.
        """
        # 1. Render a representative component skeleton.
        content = self.command._render_request_test(
            base_class="BloomerpComponentTestCase",
            class_name="TestExampleComponent",
            view_name="components_example",
            source_file="example/components/example.py",
            view_definition="example_component",
            view_kind="function",
        )

        # 2. Confirm all classes needed for request scenarios are ready to use.
        self.assertIn("    BloomerpComponentTestCase,", content)
        self.assertIn("    ExpectedResult,", content)
        self.assertIn("    RequestScenario,", content)
        self.assertIn(
            '"""Tests function `example_component` from '
            '`example/components/example.py`."""',
            content,
        )
        self.assertIn("def get_test_scenarios(self) -> list[RequestScenario]:", content)

    def test_component_discovery_recognizes_the_explicit_route_type(self) -> None:
        """Select component scaffolds through the route type even without legacy name markers."""
        legacy = next(
            route for route in router.get_routes_by_app(self.app_config)
            if route.url_name == "components_dataview_action"
        )
        self.assertIs(legacy.route_type, RouteType.APP)
        explicit = replace(
            legacy, route_type=RouteType.COMPONENT, path="/preview/", url_name="preview_probe",
        )
        with patch.object(router, "get_routes_by_app", return_value=[explicit]):
            self.assertEqual(self.command._discover_views(self.app_config), [])
            generated = self.command._discover_components(self.app_config)
        self.assertEqual(len(generated), 1)
        self.assertIn("BloomerpComponentTestCase", generated[0].content)
        self.assertIn("view_name = 'preview_probe'", generated[0].content)

    def test_e2e_discovery_only_generates_browser_accessible_views(self):
        """
        Use case: A developer generates end-to-end test skeletons.
        Expected result: Ordinary views are included but APIs, components, and
        websocket channels are excluded.
        """
        generated = self.command._discover_e2e(self.app_config)
        content = "\n".join(test_case.content for test_case in generated)

        self.assertTrue(generated)
        self.assertTrue(
            all(test_case.functionality == "e2e" for test_case in generated)
        )
        self.assertTrue(
            all(
                "tests/e2e/views/" in test_case.target.as_posix()
                for test_case in generated
            )
        )
        self.assertIn("class TestBloomerpHomeViewE2E", content)
        self.assertIn("BloomerpE2ETestCase", content)
        self.assertIn("E2EAction", content)
        self.assertIn("E2ERequestScenario", content)
        self.assertNotIn("TestBloomerpApiRootView", content)
        self.assertNotIn("components_", content)

    def test_component_discovery_fails_when_a_source_module_cannot_import(self):
        """
        Use case: A component module contains a broken import.
        Expected result: Generation fails instead of silently omitting its routes.
        """
        with patch.object(
            self.command,
            "_import_source_modules",
            side_effect=CommandError("Unable to import broken component"),
        ):
            with self.assertRaisesRegex(CommandError, "broken component"):
                self.command._discover_components(self.app_config)

    def test_registry_ownership_is_inferred_from_implementations(self):
        """
        Use case: Registries do not expose developer-authored app ownership metadata.
        Expected result: Workflow-node and dataview tests are assigned by class module.
        """
        # 1. Discover both kinds of registry-backed skeleton.
        workflow_cases = self.command._discover_workflow_nodes(self.app_config)
        dataview_cases = self.command._discover_dataviews(self.app_config)

        # 2. Confirm known built-in registrations are assigned to the Bloomerp app.
        self.assertTrue(
            any("node_id = 'ON_OBJECT_CREATE'" in case.content for case in workflow_cases)
        )
        object_create_case = next(
            case
            for case in workflow_cases
            if "node_id = 'CREATE_OBJECT'" in case.content
        )
        self.assertIn(
            "from bloomerp.automation.actions.create_object import CreateObjectExecutor",
            object_create_case.content,
        )
        self.assertIn("executor_class = CreateObjectExecutor", object_create_case.content)
        self.assertIn("WorkflowNodeScenario", object_create_case.content)
        self.assertTrue(
            any("dataview_key = 'table'" in case.content for case in dataview_cases)
        )

    def test_writing_respects_dry_run_existing_files_and_force(self):
        """
        Use case: A developer previews and then regenerates a test skeleton.
        Expected result: Dry-run is inert, existing work is safe, and force is explicit.
        """
        with TemporaryDirectory() as directory:
            target = Path(directory) / "tests" / "views" / "nested" / "test_demo_view.py"
            test_case = GeneratedTestCase(
                functionality="views",
                target=target,
                content=GENERATED_FILE_HEADER + "generated = True\n",
            )

            # 1. Previewing reports creation without touching the filesystem.
            self.assertEqual(
                self.command._write_test_case(test_case, force=False, dry_run=True),
                "created",
            )
            self.assertFalse(target.exists())

            # 2. Creating writes the test and package markers.
            self.assertEqual(
                self.command._write_test_case(test_case, force=False, dry_run=False),
                "created",
            )
            self.assertEqual(target.read_text(encoding="utf-8"), test_case.content)
            self.assertTrue((target.parent / "__init__.py").exists())

            # 3. Existing developer work is skipped unless force is supplied.
            target.write_text("developer_work = True\n", encoding="utf-8")
            self.assertEqual(
                self.command._write_test_case(test_case, force=False, dry_run=False),
                "skipped",
            )
            self.assertEqual(
                target.read_text(encoding="utf-8"), "developer_work = True\n"
            )

            # 4. Generated files with developer work are protected too.
            customized_generated_content = GENERATED_FILE_HEADER + "old = True\n"
            target.write_text(customized_generated_content, encoding="utf-8")
            self.assertEqual(
                self.command._write_test_case(test_case, force=False, dry_run=False),
                "skipped",
            )
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                customized_generated_content,
            )

            # 5. Untouched legacy class-only skeletons can be upgraded safely.
            legacy_generated_skeleton = (
                GENERATED_FILE_HEADER
                + "from example.models import Example\n"
                + "from bloomerp.tests.base import BloomerpModelTestCase\n\n\n"
                + "class TestExampleModel(BloomerpModelTestCase):\n"
                + "    model = Example\n\n    \n"
            )
            target.write_text(legacy_generated_skeleton, encoding="utf-8")
            self.assertEqual(
                self.command._write_test_case(
                    test_case,
                    force=False,
                    dry_run=False,
                ),
                "overwritten",
            )
            self.assertEqual(target.read_text(encoding="utf-8"), test_case.content)

            # 6. Empty generated request skeletons can be refreshed safely.
            generated_skeleton = (
                GENERATED_FILE_HEADER
                + "class TestExample:\n"
                + "    def get_test_scenarios(self):\n"
                + "        # Add only the route scenarios this callable needs.\n"
                + "        return []\n"
            )
            target.write_text(generated_skeleton, encoding="utf-8")
            self.assertEqual(
                self.command._write_test_case(test_case, force=False, dry_run=False),
                "overwritten",
            )
            self.assertEqual(target.read_text(encoding="utf-8"), test_case.content)

            # 7. The explicit force option replaces handwritten targets.
            target.write_text("developer_work = True\n", encoding="utf-8")
            self.assertEqual(
                self.command._write_test_case(test_case, force=True, dry_run=False),
                "overwritten",
            )
            self.assertEqual(target.read_text(encoding="utf-8"), test_case.content)

    def test_model_discovery_uses_the_configured_model_class(self):
        """
        Use case: A model skeleton is generated for a concrete model.
        Expected result: The class imports and assigns the exact model class.
        """
        # 1. Locate the generated Todo skeleton by its source class.
        generated = self.command._discover_models(self.app_config)
        todo_case = next(case for case in generated if "model = Todo" in case.content)

        # 2. Confirm the model source module remains the source of truth.
        self.assertEqual(Todo.__module__, "bloomerp.models.project_management.todo")
        self.assertIn(f"from {Todo.__module__} import Todo", todo_case.content)

    def test_form_field_discovery_uses_the_form_field_base(self):
        """
        Use case: An app exposes a standalone Django form field.
        Expected result: The generated skeleton uses the form-field test base.
        """
        generated = self.command._discover_form_fields(self.app_config)
        text_editor_case = next(
            case
            for case in generated
            if "TextEditorFormField" in case.content
        )

        self.assertEqual(
            text_editor_case.target.relative_to(self.app_config.path),
            Path("tests/form_fields/test_text_editor_form_field.py"),
        )
        self.assertIn("BloomerpFormFieldTestCase", text_editor_case.content)
        self.assertIn("    FormFieldScenario,", text_editor_case.content)
        self.assertIn("    ExpectedFormFieldException,", text_editor_case.content)
        self.assertIn("field_class = TextEditorFormField", text_editor_case.content)
        self.assertIn(
            "def get_test_scenarios(self) -> "
            "list[FormFieldScenario[TextEditorFormField]]:",
            text_editor_case.content,
        )

    def test_widget_and_model_field_skeletons_include_scenario_stubs(self):
        """
        Use case: A developer generates widget and model-field test skeletons.
        Expected result: Each skeleton imports and exposes its scenario type.
        """
        widget_case = next(
            case
            for case in self.command._discover_widgets(self.app_config)
            if "AddressWidget" in case.content
        )
        model_field_case = next(
            case
            for case in self.command._discover_model_fields(self.app_config)
            if "AddressField" in case.content
        )

        self.assertIn("    WidgetScenario,", widget_case.content)
        self.assertIn("    WidgetOperation,", widget_case.content)
        self.assertIn("    ExpectedWidgetException,", widget_case.content)
        self.assertIn(
            "def get_test_scenarios(self) -> list[WidgetScenario[AddressWidget]]:",
            widget_case.content,
        )
        self.assertIn("    ModelFieldScenario,", model_field_case.content)
        self.assertIn("    ExpectedModelFieldException,", model_field_case.content)
        self.assertIn(
            "def get_test_scenarios(self) -> "
            "list[ModelFieldScenario[AddressField]]:",
            model_field_case.content,
        )

    def test_lookup_skeleton_imports_scenario_dependencies(self):
        """
        Use case: A developer fills in a generated per-lookup test.
        Expected result: ORM, SQL, field, and Python scenario types are imported.
        """
        content = self.command._render_lookup_test(
            import_path="example.lookups.equals",
            imported_name="EQUALS",
            class_name="TestEqualsLookup",
        )

        self.assertIn("from django.db.models import Q", content)
        self.assertIn(
            "from bloomerp.lookups.definition import CompiledLookup, CompiledSQL",
            content,
        )
        self.assertIn(
            "from bloomerp.models.application_field import ApplicationField",
            content,
        )
        self.assertIn("    BloomerpLookupTestCase,", content)
        self.assertIn("    LookupScenario,", content)
        self.assertIn("    PythonEvaluation,", content)
        self.assertIn("    lookup = EQUALS", content)
        self.assertIn(
            "def get_test_scenarios(self) -> list[LookupScenario]:",
            content,
        )
        compile(content, "<generated lookup test>", "exec")
