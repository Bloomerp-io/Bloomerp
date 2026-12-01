import json
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from bs4 import BeautifulSoup
from django.contrib.contenttypes.models import ContentType

from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from bloomerp.automation.run import load_step_output, run_workflow
from bloomerp.models import User
from bloomerp.models.project_management.todo import Todo
from bloomerp.models.automation import Workflow, WorkflowNode
from bloomerp.models.automation.workflow_run import WorkflowRun, WorkflowRunStatus
from bloomerp.models.automation.workflow_run_step import (
    WorkflowRunStep,
    WorkflowRunStepStatus,
)
from bloomerp.tests.base import (
    BloomerpComponentTestCase,
    ExpectedResult,
    RequestScenario,
)


class TestApproveWorkflowContinuationComponent(BloomerpComponentTestCase):
    """Tests the workflow-continuation approval component."""

    view_name = "components_automation_approve_workflow_continuation"

    def setUp(self) -> None:
        super().setUp()
        self.user = User.objects.create_user(
            username="workflow-approver",
            password="password",
        )
        self.workflow = Workflow.objects.create(name="Approval workflow")
        self.approval_node = WorkflowNode.objects.create(
            workflow=self.workflow,
            type="ACTION",
            sub_type="HUMAN_IN_THE_LOOP",
            parameters={},
        )
        self.workflow_run = WorkflowRun.objects.create(
            workflow=self.workflow,
            status=WorkflowRunStatus.PAUSED,
        )
        WorkflowRunStep.objects.create(
            workflow_run=self.workflow_run,
            node=self.approval_node,
            sequence=1,
            action_id="HUMAN_IN_THE_LOOP",
            status=WorkflowRunStepStatus.PAUSED,
        )

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Exercise approval permissions and reject forms for a previous pause."""
        view_kwargs = {"workflow_run_id": self.workflow_run.id}
        return [
            RequestScenario(
                name="Review a Todo, edit a comment, and resume with the original record",
                user=self.user,
                prepare=self._pause_todo_workflow,
                expected=ExpectedResult(response_validators=self._approve_reviewed_todo),
            ),
            RequestScenario(
                name="reject user without approval access",
                user=self.user,
                view_kwargs=view_kwargs,
                prepare=self._prepare_component,
                expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="allow explicitly configured approver",
                user=self.user,
                view_kwargs=view_kwargs,
                prepare=self._prepare_explicit_approver,
            ),
            RequestScenario(
                name="allow configured approver group member",
                user=self.user,
                view_kwargs=view_kwargs,
                prepare=self._prepare_group_approver,
            ),
            RequestScenario(
                name="allow user with workflow change access",
                user=self.user,
                view_kwargs=view_kwargs,
                prepare=self._prepare_superuser,
            ),
            RequestScenario(
                name="reject stale approval after workflow pauses at a later step",
                method="POST",
                user=self.user,
                view_kwargs=view_kwargs,
                data={"data": "{}"},
                prepare=self._prepare_stale_approval,
                expected=ExpectedResult(status_code=404),
            ),
        ]

    def _pause_todo_workflow(self, scenario: RequestScenario) -> None:
        """Run an object action through a real persisted approval pause."""
        media_root = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(MEDIA_ROOT=media_root))
        self.todo = Todo.objects.create(title="Review this Todo")
        self.approval_node.parameters = {
            "prompt_initiator": True,
            "approver_users": [""],
            "approver_groups": [""],
        }
        self.approval_node.save(update_fields=["parameters"])
        self.workflow.enable_logging = True
        self.workflow.save(update_fields=["enable_logging"])
        trigger = WorkflowNode.objects.create(
            workflow=self.workflow, type="TRIGGER", sub_type="OBJECT_ACTION",
            parameters={"content_type_id": str(ContentType.objects.get_for_model(Todo).pk)},
        )
        downstream = WorkflowNode.objects.create(
            workflow=self.workflow, type="ACTION", sub_type="EXTRACT_FIELD",
            parameters={"field_path": "instance.title"},
        )
        self.workflow.connect_nodes(trigger, self.approval_node)
        enrich = WorkflowNode.objects.create(
            workflow=self.workflow, type="ACTION", sub_type="ENRICH_DATA",
            parameters={"data": {"initiator": "{{ run.started_by.id }}"}},
        )
        self.workflow.connect_nodes(self.approval_node, enrich)
        self.workflow.connect_nodes(enrich, downstream)
        origin = uuid4()
        with patch("bloomerp.automation.actions.human_in_the_loop.send_user_message") as notify:
            with DjangoTestCase.captureOnCommitCallbacks(execute=True):
                self.review_run = run_workflow(
                    self.workflow, {"instance": self.todo}, force="SYNC",
                    started_by_id=self.user.pk, origin_tab_id=origin,
                )
                notify.assert_not_called()
            paused = self.review_run.steps.get(status=WorkflowRunStepStatus.PAUSED)
            notify.assert_called_once_with(self.user.pk, {
                "action": "workflow.approval.requested",
                "origin_tab_id": str(origin),
                "review_url": f"{reverse(self.view_name, args=[self.review_run.pk])}?step_id={paused.pk}",
            })
        scenario.view_kwargs = {"workflow_run_id": self.review_run.pk}

    def _approve_reviewed_todo(self, response: HttpResponse) -> bool:
        """Check the rendered form, reject a forged reference, then resume exactly once."""
        self.assertContains(response, "Approve and continue")
        html = BeautifulSoup(response.content, "html.parser")
        form_id = html.select_one("form")["id"]
        footer = html.select_one('[hx-swap-oob="innerHTML:#bloomerp-general-use-modal-footer"]')
        self.assertIsNone(html.select_one("form button"))
        self.assertIsNotNone(footer.select_one(f'button[form="{form_id}"].btn-primary.btn-sm'))
        self.assertIsNotNone(footer.select_one(f'button[form="{form_id}"][name="cancel"].btn-secondary.btn-sm'))
        payload = json.loads(html.select_one('textarea[name="data"]').get_text())
        self.assertEqual(payload["instance"], {"__model__": "bloomerp.todo", "pk": str(self.todo.pk)})
        step = self.review_run.steps.get(status=WorkflowRunStepStatus.PAUSED)
        url = reverse(self.view_name, kwargs={"workflow_run_id": self.review_run.pk})
        forged = {**payload, "instance": {"__model__": "bloomerp.user", "pk": str(self.user.pk)}}
        refused = self.client.post(url, {"step_id": step.pk, "data": json.dumps(forged)},
                                   headers={"HX-Target": "bloomerp-general-use-modal-2-body"})
        self.assertContains(refused, "Workflow references cannot be added or changed")
        self.assertContains(refused, 'hx-swap-oob="innerHTML:#bloomerp-general-use-modal-2-footer"')
        self.assertContains(refused, 'form="bloomerp-general-use-modal-2-review-form"', count=2)
        self.review_run.refresh_from_db()
        self.assertEqual(self.review_run.status, WorkflowRunStatus.PAUSED)

        payload["data"]["comment"] = "Reviewed"
        approved = self.client.post(url, {"step_id": step.pk, "data": json.dumps(payload)})
        self.assertEqual(approved.status_code, 204)
        self.assertIn(f"workflow-approval-updated-{step.pk}", json.loads(approved.headers["HX-Trigger"]))
        step.refresh_from_db()
        output = load_step_output(step)
        self.assertEqual(load_step_output(self.review_run.steps.get(action_id="ENRICH_DATA"))["initiator"], self.user.pk)
        self.assertEqual(output["instance"], self.todo)
        self.assertEqual(output["data"]["comment"], "Reviewed")
        self.assertEqual(load_step_output(self.review_run.steps.get(action_id="EXTRACT_FIELD")), self.todo.title)
        self.assertEqual(self.review_run.steps.filter(action_id="OBJECT_ACTION").count(), 1)
        return True

    def _prepare_stale_approval(self, scenario: RequestScenario) -> None:
        """Bind the submitted form to a completed step before a later pause."""
        self._prepare_explicit_approver(scenario)
        old_step = self.workflow_run.steps.get()
        old_step.status = WorkflowRunStepStatus.COMPLETED
        old_step.save(update_fields=["status"])
        scenario.data["step_id"] = str(old_step.pk)
        WorkflowRunStep.objects.create(
            workflow_run=self.workflow_run,
            node=self.approval_node,
            sequence=2,
            action_id="HUMAN_IN_THE_LOOP",
            status=WorkflowRunStepStatus.PAUSED,
        )

    def _prepare_component(self, _setup: RequestScenario) -> None:
        """Store an ordinary JSON payload for permission and stale-step scenarios."""
        self._set_approvers(users=[""], groups=[""])
        media_root = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(MEDIA_ROOT=media_root))
        self.workflow_run.steps.get().output_file.save("review.json", ContentFile(b"{}"))

    def _set_approvers(self, *, users=None, groups=None) -> None:
        self.approval_node.parameters = {
            "approver_users": users or [],
            "approver_groups": groups or [],
        }
        self.approval_node.save(update_fields=["parameters"])

    def _prepare_explicit_approver(self, setup: RequestScenario) -> None:
        self._prepare_component(setup)
        self._set_approvers(users=[self.user.id])

    def _prepare_group_approver(self, setup: RequestScenario) -> None:
        self._prepare_component(setup)
        group = Group.objects.create(name="Workflow approvers")
        self.user.groups.add(group)
        self._set_approvers(groups=[group.id])

    def _prepare_superuser(self, setup: RequestScenario) -> None:
        self._prepare_component(setup)
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])

    def test_async_approval_reports_that_resume_was_queued(self) -> None:
        """
        Use case: An approver continues an asynchronous workflow.
        Expected result: The response says the resume was queued instead of completed.
        """
        # 1. Configure the workflow and user for asynchronous approval.
        self.workflow.run_asynchronously = True
        self.workflow.save(update_fields=["run_asynchronously"])
        self._set_approvers(users=[self.user.id])
        self.client.force_login(self.user)
        approval_form = Mock()
        approval_form.is_valid.return_value = True
        approval_form.cleaned_data = {"data": {}}

        # 2. Submit approval while isolating the asynchronous dispatcher and response.
        with (
            patch(
                "bloomerp.components.automation.approve_workflow_continuation.load_serialized_step_output",
                return_value={},
            ),
            patch(
                "bloomerp.components.automation.approve_workflow_continuation.ApproveWorkflowContinuationForm",
                return_value=approval_form,
            ),
            patch(
                "bloomerp.components.automation.approve_workflow_continuation.resume_workflow",
                return_value=None,
            ),
        ):
            response = self.client.post(
                reverse(
                    self.view_name,
                    kwargs={"workflow_run_id": self.workflow_run.id},
                ),
                {"data": "{}"},
            )

        # 3. Verify the UI reports queueing rather than premature completion.
        self.assertEqual(response.status_code, 204)
        events = json.loads(response.headers["HX-Trigger"])
        self.assertEqual(events["bloomerp:close-modal"]["messages"][0]["text"], "Workflow resume queued")
        self.assertIn(f"workflow-approval-updated-{self.workflow_run.steps.get().pk}", events)
        self.assertNotIn("HX-Refresh", response.headers)

    def test_cancelling_a_paused_step_cancels_its_workflow_run(self) -> None:
        """Cancel the run, close the modal, and refresh its inbox preview."""
        self._set_approvers(users=[self.user.id])
        self.client.force_login(self.user)
        approval_form = Mock()
        approval_form.is_valid.return_value = True
        approval_form.cleaned_data = {"data": {}}

        with (
            patch(
                "bloomerp.components.automation.approve_workflow_continuation.load_serialized_step_output",
                return_value={},
            ),
            patch(
                "bloomerp.components.automation.approve_workflow_continuation.ApproveWorkflowContinuationForm",
                return_value=approval_form,
            ),
            patch(
                "bloomerp.components.automation.approve_workflow_continuation.send_workflow_run_event"
            ) as send_event,
        ):
            response = self.client.post(
                reverse(
                    self.view_name,
                    kwargs={"workflow_run_id": self.workflow_run.id},
                ),
                {"data": "{}", "cancel": "true"},
            )

        self.assertEqual(response.status_code, 204)
        self.assertNotIn("HX-Refresh", response.headers)
        paused_step = self.workflow_run.steps.get()
        self.workflow_run.refresh_from_db()
        self.assertEqual(paused_step.status, WorkflowRunStepStatus.CANCELLED)
        self.assertEqual(self.workflow_run.status, WorkflowRunStatus.CANCELLED)
        self.assertIsNotNone(self.workflow_run.finished_at)
        send_event.assert_called_once_with(
            self.workflow_run,
            "run.cancelled",
        )
