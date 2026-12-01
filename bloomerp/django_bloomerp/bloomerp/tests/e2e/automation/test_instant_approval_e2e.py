import json
from functools import partial
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import WebSocketRoute, expect

from bloomerp.models.automation import Workflow, WorkflowNode
from bloomerp.models.automation.workflow_run import WorkflowRunStatus
from bloomerp.models.project_management.todo import Todo
from bloomerp.tests.base import BloomerpE2ETestCase, E2EAction, E2ERequestScenario
from bloomerp.utils.models import get_detail_view_url


@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies")
class TestInstantApprovalE2E(BloomerpE2ETestCase):
    """Exercise the review footer after an instant prompt opens in the browser."""

    def get_test_scenarios(self) -> list[E2ERequestScenario]:
        """Load the application and approve a paused run through its notification dialog."""
        return [
            E2ERequestScenario(
                name=f"{action} from the instant prompt footer",
                prepare=self.listen_for_notifications,
                url=lambda: reverse(get_detail_view_url(Todo), kwargs={"pk": self.todo.pk}),
                user=self.admin_user,
                actions=[E2EAction(execute=partial(self.review_from_footer, action, status))],
            )
            for action, status in (
                ("Approve and continue", WorkflowRunStatus.SUCCEEDED),
                ("Cancel workflow run", WorkflowRunStatus.CANCELLED),
            )
        ]

    def listen_for_notifications(self) -> None:
        """Create a Todo action and intercept its notification socket on the test server."""
        self.page.set_viewport_size({"width": 1728, "height": 1100})
        self.sockets: list[WebSocketRoute] = []
        self.page.route_web_socket("**/ws/notifications/", lambda socket: self.sockets.append(socket))
        self.todo = Todo.objects.create(title="Instant approval test")
        model_id = ContentType.objects.get_for_model(Todo).pk
        self.workflow = Workflow.objects.create(name="Instant review", run_asynchronously=False)
        trigger = WorkflowNode.objects.create(
            workflow=self.workflow, type="TRIGGER", sub_type="OBJECT_ACTION",
            parameters={"content_type_id": str(model_id), "label": "Review draft"},
        )
        approval = WorkflowNode.objects.create(
            workflow=self.workflow, type="ACTION", sub_type="HUMAN_IN_THE_LOOP",
            parameters={"prompt_initiator": True, "message": "Review this draft"},
        )
        self.workflow.connect_nodes(trigger, approval)
        self.action_url = reverse("components_automation_run_object_action", args=[trigger.pk, model_id, self.todo.pk])
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(MEDIA_ROOT=media))

    def review_from_footer(self, action: str, status: WorkflowRunStatus) -> None:
        """Check that both footer controls stay visible and act on the right run in place."""
        expect(self.page.locator("body")).to_have_attribute("data-call-signaling-state", "connected")
        document_start = self.page.evaluate("performance.timeOrigin")
        with (
            patch("bloomerp.automation.actions.human_in_the_loop.send_user_message") as notify,
            self.expect_response_for(self.action_url, method="POST") as result,
        ):
            self.page.locator(f'[hx-post="{self.action_url}"]').first.dispatch_event("click")
        self.assertTrue(result.value.ok, f"{action}: {result.value.status} {result.value.headers.get('location')}")
        notify.assert_called_once()
        run = self.workflow.runs.get(status=WorkflowRunStatus.PAUSED)
        self.sockets[0].send(json.dumps(notify.call_args.args[1]))
        dialog = self.page.get_by_role("dialog", name="Review workflow")
        expect(dialog.get_by_text("Review this draft")).to_be_visible()
        footer = dialog.locator("[data-modal-action-footer]")
        expect(footer.get_by_role("button", name="Approve and continue")).to_be_visible()
        expect(footer.get_by_role("button", name="Cancel workflow run")).to_be_visible()
        footer.get_by_role("button", name=action).click()
        expect(dialog).to_be_hidden()
        run.refresh_from_db()
        self.assertEqual(run.status, status)
        self.assertEqual(self.page.evaluate("performance.timeOrigin"), document_start)
