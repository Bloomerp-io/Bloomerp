from collections.abc import Callable
from contextlib import ExitStack
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.http import HttpResponse
from django.test import TestCase as DjangoTestCase

from bloomerp.automation.actions.extract_field import ExtractFieldExecutor
from bloomerp.models.automation import Workflow, WorkflowNode
from bloomerp.models.automation.workflow_run import WorkflowRunStatus
from bloomerp.tests.base import (
    BloomerpComponentTestCase,
    ExpectedResult,
    RequestScenario,
)


class TestRunWorkflowComponent(BloomerpComponentTestCase):
    """Tests the modal and builder response modes of the run endpoint."""

    view_name = "components_automation_run_workflow"

    def setUp(self) -> None:
        """Create both legacy and schema-backed workflows with local, harmless nodes."""
        super().setUp()
        self.workflow = Workflow.objects.create(name="Builder run")
        WorkflowNode.objects.create(
            workflow=self.workflow,
            type="TRIGGER",
            sub_type="HUMAN_TRIGGER",
            parameters={"data": {}},
        )
        self.workflow_without_trigger = Workflow.objects.create(name="No trigger")
        self.client_request_id = "29a47fcf-5046-4bd0-ad52-a62c676be029"
        self.typed_workflow = Workflow.objects.create(name="Typed manual run")
        self.typed_trigger = WorkflowNode.objects.create(
            workflow=self.typed_workflow,
            type="TRIGGER",
            sub_type="HUMAN_TRIGGER",
            parameters={
                "data": {"raw_default": "saved"},
                "input_schema": [
                    {"name": "first_name", "type": "CharField", "settings": {"blank": False}},
                    {"name": "age", "type": "IntegerField", "settings": {"blank": False}},
                    {"name": "last_name", "type": "CharField", "settings": {"blank": False}},
                    {"name": "approved", "type": "BooleanField", "settings": {"blank": False}},
                ],
            },
        )
        self.extract_node = WorkflowNode.objects.create(
            workflow=self.typed_workflow,
            type="ACTION",
            sub_type="EXTRACT_FIELD",
            parameters={"field_path": "age"},
        )
        self.typed_workflow.connect_nodes(self.typed_trigger, self.extract_node)

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Cover both response modes, typed validation, permissions, and raw fallbacks."""
        workflow_kwargs = {"workflow_id": self.workflow.id}
        json_headers = {"Accept": "application/json"}
        typed_kwargs = {"workflow_id": self.typed_workflow.pk}
        typed_data = {
            "input-first_name": "Ada", "input-age": "31", "input-last_name": "Lovelace",
        }
        return [
            RequestScenario(
                name="render run form",
                user=self.admin_user,
                view_kwargs=workflow_kwargs,
                expected=ExpectedResult(
                    response_validators=[
                        self.contains_text("Run workflow"),
                        self.contains_text('name="data"'),
                    ],
                ),
            ),
            RequestScenario(
                name="run synchronous workflow from builder",
                method="POST",
                user=self.admin_user,
                view_kwargs=workflow_kwargs,
                data={"data": "{}", "client_request_id": self.client_request_id},
                headers=json_headers,
                expected=ExpectedResult(
                    response_validators=[
                        self.json_key_equals("status", WorkflowRunStatus.SUCCEEDED),
                        self.json_key_equals("run_asynchronously", False),
                        self._workflow_run_has_status(WorkflowRunStatus.SUCCEEDED),
                    ],
                ),
            ),
            RequestScenario(
                name="queue workflow configured for asynchronous execution",
                method="POST",
                user=self.admin_user,
                view_kwargs=workflow_kwargs,
                data={"data": "{}", "client_request_id": self.client_request_id},
                headers=json_headers,
                prepare=self._prepare_async_workflow,
                expected=ExpectedResult(
                    status_code=202,
                    response_validators=[
                        self.json_key_equals("status", WorkflowRunStatus.QUEUED),
                        self.json_key_equals("run_asynchronously", True),
                        self._workflow_run_has_status(WorkflowRunStatus.QUEUED),
                        self._celery_dispatch_uses_response_run_id(),
                    ],
                ),
            ),
            RequestScenario(
                name="reject invalid client request id",
                method="POST",
                user=self.admin_user,
                view_kwargs=workflow_kwargs,
                data={"data": "{}", "client_request_id": "not-a-uuid"},
                headers=json_headers,
                expected=ExpectedResult(
                    status_code=400,
                    response_validators=self.key_in_json("errors"),
                ),
            ),
            RequestScenario(
                name="reject workflow without trigger",
                method="POST",
                user=self.admin_user,
                view_kwargs={"workflow_id": self.workflow_without_trigger.id},
                data={"data": "{}"},
                headers=json_headers,
                expected=ExpectedResult(
                    status_code=400,
                    response_validators=self.json_exact(
                        {
                            "errors": {
                                "workflow": ["Workflow does not have a trigger."]
                            }
                        }
                    ),
                ),
            ),
            RequestScenario(
                name="reject user without workflow access",
                method="POST",
                user=self.normal_user,
                view_kwargs=workflow_kwargs,
                data={"data": "{}"},
                headers=json_headers,
                expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="render the saved scalar fields",
                user=self.admin_user,
                view_kwargs=typed_kwargs,
                expected=ExpectedResult(response_validators=self.renders_typed_form),
            ),
            RequestScenario(
                name="run the saved workflow with typed scalar values",
                method="POST",
                user=self.admin_user,
                view_kwargs=typed_kwargs,
                prepare=self.capture_downstream_input,
                cleanup=self.stop_capturing_downstream_input,
                data=typed_data,
                headers=json_headers,
                expected=ExpectedResult(response_validators=[
                    self.json_key_equals("status", WorkflowRunStatus.SUCCEEDED),
                    self.downstream_received({
                        "first_name": "Ada", "age": 31, "last_name": "Lovelace",
                        "approved": False,
                    }),
                ]),
            ),
            RequestScenario(
                name="reject an invalid integer while preserving the submitted form",
                method="POST",
                user=self.admin_user,
                view_kwargs=typed_kwargs,
                data={**typed_data, "input-age": "thirty"},
                expected=ExpectedResult(response_validators=self.renders_integer_error),
            ),
            RequestScenario(
                name="an explicit start node accepts raw data and keeps saved defaults",
                method="POST",
                user=self.admin_user,
                view_kwargs=typed_kwargs,
                prepare=self.capture_downstream_input,
                cleanup=self.stop_capturing_downstream_input,
                data={"start_node_id": self.typed_trigger.pk, "data": '{"age": "raw"}'},
                headers=json_headers,
                expected=ExpectedResult(response_validators=[
                    self.json_key_equals("status", WorkflowRunStatus.SUCCEEDED),
                    self.downstream_received({"raw_default": "saved", "age": "raw"}),
                ]),
            ),
            RequestScenario(
                name="reject an existing relation schema before starting the workflow",
                method="POST",
                user=self.admin_user,
                view_kwargs=typed_kwargs,
                prepare=self.configure_saved_relation,
                data={"input-customer": "42"},
                headers=json_headers,
                expected=ExpectedResult(
                    status_code=400, response_validators=self.reports_unavailable_field
                ),
            ),
        ]

    def configure_saved_relation(self, _scenario: RequestScenario) -> None:
        """Simulate a previously saved workflow with a record-backed input."""
        WorkflowNode.objects.filter(pk=self.typed_trigger.pk).update(parameters={
            "input_schema": [{"name": "customer", "type": "ForeignKey", "settings": {"to": "bloomerp.todo"}}]
        })

    def reports_unavailable_field(self, response: HttpResponse) -> bool:
        """Verify the error identifies the unsupported field and no run was created."""
        self.assertIn("customer", response.json()["errors"]["__all__"][0]["message"])
        return not self.typed_workflow.runs.exists()

    def capture_downstream_input(self, _scenario: RequestScenario) -> None:
        """Observe the input of the real downstream executor while letting it execute."""
        self.extract_observer = patch.object(
            ExtractFieldExecutor, "execute", autospec=True, side_effect=ExtractFieldExecutor.execute,
        )
        self.extract_call = self.extract_observer.start()

    def stop_capturing_downstream_input(self, _scenario: RequestScenario) -> None:
        """Restore the real executor before the next request scenario."""
        self.extract_observer.stop()

    def downstream_received(self, expected: dict[str, object]) -> Callable[[HttpResponse], bool]:
        """Build a validator for exact values received by the downstream executor."""
        def verify(_response: HttpResponse) -> bool:
            """Check downstream values and distinguish integer age from submitted text."""
            self.extract_call.assert_called_once()
            payload = self.extract_call.call_args.args[1]
            self.assertEqual(payload, expected)
            self.assertIs(type(payload["age"]), type(expected["age"]))
            return True

        return verify

    def renders_typed_form(self, response: HttpResponse) -> bool:
        """Inspect the rendered scalar fields and their order."""
        form = response.context["form"]
        html = BeautifulSoup(response.content, "html.parser")
        self.assertEqual(list(form.fields), ["first_name", "age", "last_name", "approved"])
        controls = (("first_name", "text"), ("age", "number"), ("last_name", "text"))
        for name, input_type in controls:
            with self.subTest(field=name):
                control = html.select_one(
                    f'input[type="{input_type}"][name="input-{name}"]'
                )
                self.assertIsNotNone(control)
                self.assertIn("input", control["class"])
                self.assertIn("w-full", control["class"])
        self.assertIsNotNone(html.select_one('input[type="checkbox"][name="input-approved"]'))
        self.assertIsNone(html.select_one("[bloomerp-close-modal]"))
        return True

    def renders_integer_error(self, response: HttpResponse) -> bool:
        """Confirm invalid typed input stays in the dialog and never starts a run."""
        form = response.context["form"]
        self.assertEqual(form["first_name"].value(), "Ada")
        self.assertIn("Enter a whole number.", form.errors["age"])
        self.assertContains(response, "Enter a whole number.")
        self.renders_typed_form(response)
        return not self.typed_workflow.runs.exists()

    def _prepare_async_workflow(self, _setup: RequestScenario) -> None:
        """Capture the queue callback even though the request scenario rolls back."""
        self.workflow.run_asynchronously = True
        self.workflow.save(update_fields=["run_asynchronously"])
        self.async_dispatch = ExitStack()
        self.addCleanup(self.async_dispatch.close)
        self.async_delay_mock = self.async_dispatch.enter_context(
            patch("bloomerp.automation.run.run_workflow_async.delay")
        )
        self.async_dispatch.enter_context(DjangoTestCase.captureOnCommitCallbacks(execute=True))

    def _workflow_run_has_status(self, expected_status: WorkflowRunStatus):
        def validator(response) -> bool:
            run_id = response.json().get("workflow_run_id")
            return self.workflow.runs.filter(
                pk=run_id,
                status=expected_status,
            ).exists()

        return self._named_validator(
            f"workflow_run_has_status({expected_status!r})",
            validator,
        )

    def _celery_dispatch_uses_response_run_id(self) -> Callable[[HttpResponse], bool]:
        """Check that the committed queue callback dispatches the returned run."""
        def validator(response: HttpResponse) -> bool:
            """Release the callback capture and compare the dispatched run ID."""
            self.async_dispatch.close()
            return (
                self.async_delay_mock.call_count == 1
                and self.async_delay_mock.call_args.args[3]
                == response.json().get("workflow_run_id")
            )

        return self._named_validator(
            "celery_dispatch_uses_response_run_id",
            validator,
        )
