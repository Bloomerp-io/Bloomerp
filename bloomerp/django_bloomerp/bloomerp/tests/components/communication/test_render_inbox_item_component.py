from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone
from django.urls import reverse

from bloomerp.communication.builtins.in_app_notifications.base import SystemMessage
from bloomerp.models.automation import Workflow, WorkflowNode
from bloomerp.models.automation.workflow_run import WorkflowRun
from bloomerp.models.automation.workflow_run_step import WorkflowRunStep
from bloomerp.communication.builtins.instant_messaging.controller import IMController
from bloomerp.communication.builtins.instant_messaging.inbox_source import (
    publish_conversation_activity,
)
from bloomerp.components.communication.render_inbox_item import render_inbox_item
from bloomerp.models.communication.inbox.inbox import Inbox
from bloomerp.models.communication.inbox.inbox_folder import InboxFolder
from bloomerp.models.communication.inbox.inbox_item import InboxItem
from bloomerp.models.communication.instant_messaging import (
    IMConversation,
    IMConversationParticipant,
)
from bloomerp.tests.base import (
    BloomerpComponentTestCase,
    ExpectedResult,
    RequestScenario,
)


class TestRenderInboxItemBehavior(SimpleTestCase):
    """Tests provider side effects that require a fully mocked inbox item."""

    def setUp(self) -> None:
        """Build an authenticated request for isolated inbox render callbacks."""
        self.enterContext(patch("bloomerp.components.communication.render_inbox_item.render_inbox_actions"))
        self.request = RequestFactory().get("/inbox-item/")
        self.request.user = Mock(is_authenticated=True)

    @patch("bloomerp.components.communication.render_inbox_item.Inbox")
    @patch("bloomerp.components.communication.render_inbox_item.render")
    @patch("bloomerp.components.communication.render_inbox_item.get_object_or_404")
    @patch("bloomerp.components.communication.render_inbox_item.accessible_inbox_items")
    def test_already_read_item_does_not_repeat_provider_mark_as_read(
        self,
        accessible_inbox_items: Mock,
        get_object_or_404: Mock,
        render: Mock,
        inbox: Mock,
    ) -> None:
        """Check the registered read callback follows the stored read flag."""
        item_type = Mock()
        item_type.on_render.return_value = "Stored sent email"
        item = Mock(is_read=True)
        item.get_inbox_item_type.return_value = item_type
        get_object_or_404.return_value = item
        render.return_value = HttpResponse()
        inbox.get_unread_count_for_user.return_value = 0

        render_inbox_item(self.request, "item-id")

        item_type.on_render.assert_called_once_with(item, self.request)
        item_type.on_mark_as_read.assert_not_called()

    @patch("bloomerp.components.communication.render_inbox_item.Inbox")
    @patch("bloomerp.components.communication.render_inbox_item.render")
    @patch("bloomerp.components.communication.render_inbox_item.get_object_or_404")
    @patch("bloomerp.components.communication.render_inbox_item.accessible_inbox_items")
    def test_unread_item_is_marked_as_read_after_rendering(
        self,
        accessible_inbox_items: Mock,
        get_object_or_404: Mock,
        render: Mock,
        inbox: Mock,
    ) -> None:
        """Check the registered read callback follows the stored read flag."""
        item_type = Mock()
        item_type.on_render.return_value = "Received email"
        item = Mock(is_read=False)
        item.get_inbox_item_type.return_value = item_type
        get_object_or_404.return_value = item
        render.return_value = HttpResponse()
        inbox.get_unread_count_for_user.return_value = 0

        render_inbox_item(self.request, "item-id")

        item_type.on_mark_as_read.assert_called_once_with(item, self.request)


class TestIMInboxRendering(BloomerpComponentTestCase):
    """Exercise conversation delivery and rendering at the existing inbox endpoint."""

    view_name = "components_render_inbox_item"

    def prepare_conversation(self, scenario: RequestScenario) -> None:
        """Send twice and retry source delivery before opening the same conversation item."""
        inbox = Inbox.objects.create(user=self.normal_user, name="IM test")
        self.folder = InboxFolder.objects.create(inbox=inbox, type="instant_messaging")
        self.chat = IMConversation.objects.create(name="Inbox conversation")
        self.member = IMConversationParticipant.objects.create(
            conversation=self.chat, user=self.normal_user
        )
        IMConversationParticipant.objects.create(
            conversation=self.chat, user=self.admin_user
        )
        with TestCase.captureOnCommitCallbacks(execute=True):
            IMController(self.admin_user).send_message(
                self.chat.pk, "<p>First message</p>", "first"
            )
            self.latest = IMController(self.admin_user).send_message(
                self.chat.pk, "<p>Latest message</p>", "latest"
            )
        publish_conversation_activity(self.chat.pk)
        self.item = InboxItem.objects.get(
            folder=self.folder, related_item_id=str(self.chat.pk)
        )
        self.assertEqual(self.item.snippet, "Latest message")
        self.assertFalse(self.item.is_read)
        scenario.view_kwargs = {"item_id": str(self.item.pk)}

    def prepare_revoked(self, scenario: RequestScenario) -> None:
        """Revoke membership after delivery to ensure stored previews grant no access."""
        self.prepare_conversation(scenario)
        self.member.left_at = timezone.now()
        self.member.save(update_fields=["left_at"])

    def prepare_read(self, scenario: RequestScenario) -> None:
        """Acknowledge rendered messages through the controller used by both hosts."""
        self.prepare_conversation(scenario)
        IMController(self.normal_user).mark_read(self.chat.pk, self.latest.pk)
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_read)
        with TestCase.captureOnCommitCallbacks(execute=True):
            IMController(self.admin_user).send_message(
                self.chat.pk, "<p>New unread message</p>", "third"
            )
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_read)
        self.assertEqual(InboxItem.objects.filter(folder=self.folder).count(), 1)

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Cover fragment reuse, read synchronization, upserts and revoked access."""
        return [
            RequestScenario(
                name="Render the conversation with editor",
                user=self.normal_user,
                prepare=self.prepare_conversation,
                expected=ExpectedResult(
                    status_code=200,
                    response_validators=[
                        self.contains_text("data-conversation-id"),
                        self.contains_text("bloomerp-text-editor"),
                        self.contains_text("Latest message"),
                    ],
                ),
            ),
            RequestScenario(
                name="Read then receive updates the same item",
                user=self.normal_user,
                prepare=self.prepare_read,
                expected=ExpectedResult(
                    status_code=200,
                    response_validators=[self.contains_text("New unread message")],
                ),
            ),
            RequestScenario(
                name="Revoked participant cannot open stored item",
                user=self.normal_user,
                prepare=self.prepare_revoked,
                expected=ExpectedResult(status_code=404),
            ),
        ]


class TestGeneralSystemMessageRendering(BloomerpComponentTestCase):
    """Cover the general notification detail displayed in the inbox."""

    view_name = "components_render_inbox_item"

    def prepare_notification(self, scenario: RequestScenario) -> None:
        """Create a plain-text notification with a URL and HTML-like text."""
        inbox = Inbox.objects.create(user=self.normal_user, name="Notification test")
        folder = InboxFolder.objects.create(inbox=inbox, type="in_app_notifications")
        item = SystemMessage.create_item(
            message_type="general", folder=folder,
            data={
                "title": "Launch checklist updated",
                "severity": "success",
                "message": "Read https://example.com/launch\n<script>alert(1)</script>",
            },
        )
        scenario.view_kwargs = {"item_id": str(item.pk)}

    def renders_plain_message(self, response: HttpResponse) -> bool:
        """Render a borderless detail with a clickable URL and safely escaped text."""
        section = BeautifulSoup(response.content, "html.parser").select_one(
            "[data-general-system-message]"
        )
        self.assertIsNotNone(section)
        self.assertTrue(
            {"border", "rounded-xl", "bg-white", "shadow-xs"}.isdisjoint(section["class"])
        )
        body = section.select_one("p.whitespace-pre-wrap")
        self.assertIsNotNone(body)
        self.assertIsNotNone(body.select_one('a[href="https://example.com/launch"]'))
        self.assertIn("<script>alert(1)</script>", body.get_text())
        self.assertIsNone(body.select_one("script"))
        self.assertEqual(section.select_one("p").get_text(strip=True), "success")
        return True

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Verify the public notification rendering entry point."""
        return [
            RequestScenario(
                name="Plain general notification links URLs without a card border",
                user=self.normal_user,
                prepare=self.prepare_notification,
                expected=ExpectedResult(
                    status_code=200,
                    response_validators=self.renders_plain_message,
                ),
            ),
        ]


class TestWorkflowInboxRendering(BloomerpComponentTestCase):
    """Cover durable run previews and the approval message lifecycle."""

    view_name = "components_render_inbox_item"

    def prepare_workflow(self, scenario: RequestScenario) -> None:
        """Deliver a paused workflow with a prompt to its configured approver."""
        workflow = Workflow.objects.create(name="Review purchase")
        node = WorkflowNode.objects.create(
            workflow=workflow, type="ACTION", sub_type="HUMAN_IN_THE_LOOP",
            name="Review purchase", parameters={"approver_users": [self.normal_user.pk]},
        )
        self.run = WorkflowRun.objects.create(workflow=workflow, status="PAUSED")
        self.step = WorkflowRunStep.objects.create(
            workflow_run=self.run, node=node, sequence=1,
            action_id="HUMAN_IN_THE_LOOP", status="PAUSED",
        )
        inbox = Inbox.objects.create(user=self.normal_user, name="Workflow test")
        folder = InboxFolder.objects.create(inbox=inbox, type="in_app_notifications")
        self.item = SystemMessage.create_item(
            message_type="workflow", folder=folder,
            data={
                "workflow_run_id": self.run.pk, "status": "PAUSED",
                "approval_step_id": self.step.pk,
                "approval_message": "Please check the purchase total.",
            },
        )
        scenario.view_kwargs = {"item_id": str(self.item.pk)}

    def prepare_deleted_run(self, scenario: RequestScenario) -> None:
        """Save a completed run preview and remove its original database record."""
        self.prepare_workflow(scenario)
        node_id = self.step.node_id
        self.run.steps.all().delete()
        self.item = SystemMessage.create_item(
            message_type="workflow", folder=self.item.folder,
            data={
                "workflow_run_id": self.run.pk, "status": "SUCCEEDED",
                "execution_trace": [{"node_id": node_id, "status": "success"}],
            },
        )
        self.run.delete()
        scenario.view_kwargs = {"item_id": str(self.item.pk)}

    def approval_resolves(self, response: HttpResponse) -> bool:
        """Keep review and navigation controls in the canvas toolbar while approval is pending."""
        toolbar = BeautifulSoup(response.content, "html.parser").select_one(".workflow-toolbar")
        self.assertIsNotNone(toolbar.select_one(f'button[hx-get*="step_id={self.step.pk}"]'))
        self.assertIsNotNone(toolbar.select_one(f'a[hx-get="{self.run.get_absolute_url()}"]'))
        self.assertNotIn("Please check the purchase total.", toolbar.get_text())
        self.assertContains(response, "Approval required")
        self.assertContains(response, f"step_id={self.step.pk}")
        self.assertContains(response, f'workflow-approval-updated-{self.step.pk} from:body')
        self.assertContains(response, 'hx-target="#inbox-item-render-target"')
        self.assertContains(response, f'hx-get="{self.run.get_absolute_url()}"')
        self.assertContains(response, 'hx-push-url="true"')
        self.step.status = "COMPLETED"
        self.step.save(update_fields=["status"])
        resolved = self.client.get(reverse(self.view_name, kwargs={"item_id": self.item.pk}))
        self.assertContains(resolved, "Approval handled")
        self.assertNotContains(resolved, "This approval has already been handled")
        self.assertNotContains(resolved, f"step_id={self.step.pk}")
        return True

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Exercise completion snapshot reuse and review action availability."""
        return [
            RequestScenario(
                name="Completed run uses the shared canvas after run deletion",
                user=self.normal_user, prepare=self.prepare_deleted_run,
                expected=ExpectedResult(response_validators=[
                    self.contains_text('bloomerp-component="workflow"'),
                    self.contains_text('data-workflow-readonly="true"'),
                    self.contains_text("Completed"),
                    self.contains_text("node.completed"),
                    self.does_not_contain_text("data-workflow-run-url"),
                    self.does_not_contain_text("data-workflow-edit-tools"),
                ]),
            ),
            RequestScenario(
                name="Approval prompt links to review until its step is resolved",
                user=self.normal_user, prepare=self.prepare_workflow,
                expected=ExpectedResult(response_validators=self.approval_resolves),
            ),
        ]
