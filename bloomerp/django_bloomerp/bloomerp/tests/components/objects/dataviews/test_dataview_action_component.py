"""Exercise renderer operations with signed inline layouts and saved preferences."""

from datetime import UTC, datetime, timedelta

from django.contrib.contenttypes.models import ContentType
from django.http import HttpResponse
from django.utils import timezone

from bloomerp.dataviews.kanban.config import KanbanDataView
from bloomerp.dataviews.table.config import TableDataView
from bloomerp.models.application_field import ApplicationField
from bloomerp.models.project_management.todo import Todo, TodoStatus
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.tests.base import (
    BloomerpComponentTestCase,
    ExpectedResult,
    RequestScenario,
)
from bloomerp.tokens import DataviewToken, RequestToken

COMPLETED_AT = datetime(2024, 1, 2, 3, 4, tzinfo=UTC)


class TestDataviewActionComponent(BloomerpComponentTestCase):
    """Verify layout validation, renderer dispatch and Kanban status changes."""

    view_name = "components_dataview_renderer_operation"
    auto_create_customers = False

    def sign_inline_table(self, scenario: RequestScenario) -> None:
        """Bind an inline Todo table to the current user's session."""
        scenario.headers = self.request_context_headers(
            RequestToken(
                expiry=timezone.now() + timedelta(minutes=5),
                dataviews={Todo: DataviewToken(dataview=TableDataView(display_fields=["title"]))},
            ),
            self.admin_user,
        )

    def prepare_move(self, scenario: RequestScenario, *, completed: bool) -> None:
        """Create a real Todo and the user's Kanban preference for one request."""
        self.todo = Todo.objects.create(
            title="Kanban completion date",
            status=TodoStatus.COMPLETED if completed else TodoStatus.IN_PROGRESS,
            datetime_completed=COMPLETED_AT if completed else None,
        )
        content_type = ContentType.objects.get_for_model(Todo)
        preference = PreferenceManager(self.admin_user).get_or_create_selected(
            UserListViewPreference, {"content_type_id": content_type.pk}
        )
        config = KanbanDataView(display_fields=["title"], group_by_field="status")
        preference.view_type = config.view_type
        preference.options = {"kanban": config.dump_options()}
        title_field = ApplicationField.get_for_model(Todo).get(field="title")
        preference.set_visible_field_ids("kanban", [title_field.pk])
        preference.save(update_fields=["display_fields", "options", "view_type"])
        scenario.view_kwargs = {
            "content_type_id": content_type.pk,
            "preference_id": preference.pk,
            "action": "move",
        }
        scenario.data["object_id"] = str(self.todo.pk)

    def prepare_in_progress_todo(self, scenario: RequestScenario) -> None:
        """Prepare a card that has not yet been completed."""
        self.prepare_move(scenario, completed=False)

    def prepare_completed_todo(self, scenario: RequestScenario) -> None:
        """Prepare a card with a known original completion date."""
        self.prepare_move(scenario, completed=True)

    def has_completion_date(self, response: HttpResponse) -> bool:
        """Confirm the endpoint response and persisted completion agree."""
        self.todo.refresh_from_db()
        return (
            self.todo.status == TodoStatus.COMPLETED
            and self.todo.datetime_completed is not None
        )

    def preserves_completion_date(self, response: HttpResponse) -> bool:
        """Confirm repeated moves to Completed retain the first timestamp."""
        self.todo.refresh_from_db()
        return (
            self.todo.status == TodoStatus.COMPLETED
            and self.todo.datetime_completed == COMPLETED_AT
        )

    def clears_completion_date(self, response: HttpResponse) -> bool:
        """Confirm a move out of Completed removes the persisted timestamp."""
        self.todo.refresh_from_db()
        return (
            self.todo.status == TodoStatus.IN_PROGRESS
            and self.todo.datetime_completed is None
        )

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Exercise signed layout dispatch and saved Kanban moves through HTTP."""
        operation = {"content_type_id": ContentType.objects.get_for_model(Todo).pk, "action": "move"}
        return [
            RequestScenario(
                name="A signed inline table reaches its renderer to reject an unsupported move",
                user=self.admin_user,
                view_kwargs=operation,
                prepare=self.sign_inline_table,
                expected=ExpectedResult(
                    status_code=400,
                    response_validators=self.contains_text("Unsupported dataview action: move"),
                ),
            ),
            RequestScenario(
                name="Operations without a preference ID require a signed layout",
                user=self.admin_user,
                view_kwargs=operation,
                expected=ExpectedResult(status_code=404),
            ),
            RequestScenario(
                name="An inline layout cannot be used with a saved preference ID",
                user=self.admin_user,
                view_kwargs={**operation, "preference_id": 1},
                prepare=self.sign_inline_table,
                expected=ExpectedResult(status_code=404),
            ),
            RequestScenario(
                name="Kanban completes a todo",
                method="POST",
                user=self.admin_user,
                prepare=self.prepare_in_progress_todo,
                data={"group_value": TodoStatus.COMPLETED},
                expected=ExpectedResult(
                    status_code=200, response_validators=self.has_completion_date
                ),
            ),
            RequestScenario(
                name="Kanban reopens a todo",
                method="POST",
                user=self.admin_user,
                prepare=self.prepare_completed_todo,
                data={"group_value": TodoStatus.IN_PROGRESS},
                expected=ExpectedResult(
                    status_code=200, response_validators=self.clears_completion_date
                ),
            ),
            RequestScenario(
                name="Kanban repeats completion",
                method="POST",
                user=self.admin_user,
                prepare=self.prepare_completed_todo,
                data={"group_value": TodoStatus.COMPLETED},
                expected=ExpectedResult(
                    status_code=200, response_validators=self.preserves_completion_date
                ),
            ),
        ]
