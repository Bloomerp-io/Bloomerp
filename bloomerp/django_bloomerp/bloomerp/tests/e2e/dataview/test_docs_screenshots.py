"""Render the dataview documentation examples in a live Bloomerp instance."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import skipUnless
from unittest.mock import patch
from uuid import UUID

import pytest
from bloomerp.models.definition import ModelViewSettings, get_model_config
from bloomerp.models.files.file_node import FileNode
from bloomerp.models.project_management.initiative import Initiative, InitiativeStatus
from bloomerp.models.project_management.todo import Todo, TodoPriority, TodoStatus
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.tests import base as test_cases
from bloomerp.tests.base import E2EAction, E2ERequestScenario
from bloomerp.utils.models import get_list_view_url
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import Response, expect

if TYPE_CHECKING:
    from bloomerp.docs_generator.developers.dataview_examples import DataviewExample

dataview_examples = pytest.importorskip(
    "bloomerp.docs_generator.developers.dataview_examples",
    reason="The dedicated dataview screenshot generator is pending.",
).dataview_examples
SCREENSHOT_ENV = pytest.importorskip(
    "bloomerp.docs_generator.developers.dataview_screenshots"
).SCREENSHOT_ENV
built_in_dataviews = pytest.importorskip(
    "bloomerp.docs_generator.developers.dataviews"
).built_in_dataviews


SCREENSHOT_DATE = date(2026, 5, 13)
SCREENSHOT_TIME = datetime.combine(SCREENSHOT_DATE, time(12), tzinfo=UTC)
FIRST_TODO = "Prepare launch brief"
FIRST_INITIATIVE = "Launch planning"
FIRST_FILE = "Launch checklist.txt"


def seed_todos() -> None:
    """Create a small launch plan with stable statuses, priorities, and dates."""
    records = (
        (FIRST_TODO, TodoStatus.COMPLETED, TodoPriority.HIGH, 8),
        ("Review campaign copy", TodoStatus.IN_REVIEW, TodoPriority.MEDIUM, 13),
        ("Create product screenshots", TodoStatus.IN_PROGRESS, TodoPriority.HIGH, 14),
        ("Build launch checklist", TodoStatus.IN_PROGRESS, TodoPriority.HIGH, 16),
        ("Schedule partner briefing", TodoStatus.SCOPED, TodoPriority.MEDIUM, 19),
        ("Publish launch announcement", TodoStatus.SCOPED, TodoPriority.URGENT, 22),
        ("Collect feedback", TodoStatus.BACKLOG, TodoPriority.LOW, 26),
    )
    for index, (title, status, priority, day) in enumerate(records, start=1):
        Todo.objects.create(
            id=UUID(int=index),
            title=title,
            status=status,
            priority=priority,
            required_by=SCREENSHOT_DATE.replace(day=day),
        )


def seed_initiatives() -> None:
    """Create overlapping date ranges so the Gantt timeline shows parallel work."""
    records = (
        (FIRST_INITIATIVE, InitiativeStatus.COMPLETED, 4, 8),
        ("Campaign production", InitiativeStatus.IN_PROGRESS, 6, 14),
        ("Partner briefing", InitiativeStatus.IN_PROGRESS, 9, 15),
        ("Release readiness", InitiativeStatus.SCOPED, 12, 19),
        ("Launch communications", InitiativeStatus.SCOPED, 16, 22),
        ("Feedback review", InitiativeStatus.BACKLOG, 20, 26),
    )
    for name, status, start_day, end_day in records:
        Initiative.objects.create(
            name=name,
            status=status,
            start_date=SCREENSHOT_DATE.replace(day=start_day),
            target_date=SCREENSHOT_DATE.replace(day=end_day),
        )


def seed_files() -> None:
    """Create example documents and folders in the isolated media directory."""
    folders = ("Brand assets", "Partner materials", "Release notes")
    files = (FIRST_FILE, "Campaign copy.txt", "Publication schedule.txt")
    for index, name in enumerate(folders, start=1):
        FileNode.objects.create(
            id=UUID(int=index), name=name, kind=FileNode.FileNodeKind.FOLDER
        )
    for index, name in enumerate(files, start=len(folders) + 1):
        FileNode.objects.create(
            id=UUID(int=index),
            name=name,
            kind=FileNode.FileNodeKind.FILE,
            content=SimpleUploadedFile(name, name.encode(), content_type="text/plain"),
        )
    FileNode.objects.all().update(
        datetime_created=SCREENSHOT_TIME, datetime_updated=SCREENSHOT_TIME
    )


@dataclass(frozen=True)
class DataviewScreenshot:
    """Pair a documentation example with its browser fixtures and checks."""

    dataview: DataviewExample
    seed: Callable[[], None]
    visible_text: str
    route_name: str | None = None


@skipUnless(
    os.environ.get(SCREENSHOT_ENV),
    "Run through scripts.sh generate-developer-docs --screenshots.",
)
@override_settings(BLOOMERP_VITE_DEV_SERVER_URL="", LANGUAGE_CODE="en", TIME_ZONE="UTC")
class TestDataviewDocumentationScreenshots(test_cases.BloomerpE2ETestCase):
    """Capture one populated screenshot for every built-in dataview type."""

    auto_create_customers = False
    default_timeout = 30_000

    def get_browser_context_options(self) -> dict[str, Any]:
        """Fix browser dimensions and presentation settings for docs images."""
        return {
            "viewport": {"width": 1500, "height": 900},
            "device_scale_factor": 1,
            "locale": "en-US",
            "timezone_id": "UTC",
            "color_scheme": "light",
        }

    def prepare_example(self, example: DataviewScreenshot) -> None:
        """Seed the example and materialize its declarative dataview preference."""
        if example.seed not in self.seeded_fixtures:
            example.seed()
            self.seeded_fixtures.add(example.seed)
        model = example.dataview.model
        content_type = ContentType.objects.get_for_model(model)
        UserListViewPreference.objects.filter(
            user=self.admin_user, content_type=content_type
        ).delete()
        config = get_model_config(model)
        assert config is not None
        model_config = config.model_copy(
            update={
                "model_view_settings": ModelViewSettings(
                    default_dataviews=[example.dataview.configuration]
                ),
            }
        )
        with patch.object(model, "bloomerp_config", model_config):
            UserListViewPreference.create_default_for_user(
                self.admin_user, content_type_id=content_type.pk
            )
        self.page.clock.set_fixed_time(SCREENSHOT_TIME)

    def load_dataview(self, page_url: str, dataview_url: str) -> Response:
        """Open the model page and return the response that loads its dataview."""
        with self.expect_response_for(dataview_url, method="GET") as loaded:
            response = self.goto(page_url)
            assert response is not None
            self.assertEqual(response.status, 200)
        return loaded.value

    def capture_example(self, example: DataviewScreenshot) -> None:
        """Wait for the intended populated dataview and capture the full page."""
        configuration = example.dataview.configuration
        model = example.dataview.model
        content_type = ContentType.objects.get_for_model(model)
        dataview_url = reverse(
            "components_dataview", kwargs={"content_type_id": content_type.pk}
        )
        page_url = reverse(example.route_name or get_list_view_url(model))
        loaded = self.load_dataview(page_url, dataview_url)
        if loaded.status == 500:
            # Surface persistent server exceptions and retry a transient live-server error once.
            diagnostic = self.client.get(
                dataview_url, HTTP_HX_REQUEST="true", HTTP_X_BLOOMERP_SYNC_URL="true"
            )
            self.assertEqual(diagnostic.status_code, 200, loaded.url)
            loaded = self.load_dataview(page_url, dataview_url)
        self.assertEqual(loaded.status, 200, loaded.url)

        data = self.page.locator("#data-view-data-section")
        component = data.locator(
            f'[bloomerp-component="{configuration.dataview_component_id}"]'
        )
        expect(component).to_have_attribute(
            "data-component-initialized", "true", timeout=self.default_timeout
        )
        expect(data).to_contain_text(example.visible_text, timeout=self.default_timeout)
        if configuration.view_type == "gantt":
            component.locator("[data-gant-zoom]").select_option(label="Month")
        self.page.evaluate("document.fonts.ready.then(() => true)")
        self.page.screenshot(
            path=Path(os.environ[SCREENSHOT_ENV]) / f"{configuration.view_type}.png",
            animations="disabled",
            full_page=True,
        )

    def get_test_scenarios(self) -> list[E2ERequestScenario]:
        """Declare the screenshot suite and enforce registry coverage."""
        self.seeded_fixtures: set[Callable[[], None]] = set()
        self.admin_user.first_name = "Alex"
        self.admin_user.last_name = "Morgan"
        self.admin_user.save(update_fields=["first_name", "last_name"])
        calendar_timezone = self.enterContext(
            patch("bloomerp.dataviews.calendar.renderer.timezone", wraps=timezone)
        )
        calendar_timezone.localdate.return_value = SCREENSHOT_DATE
        examples = dataview_examples()
        screenshots = (
            DataviewScreenshot(examples["table"], seed_todos, FIRST_TODO),
            DataviewScreenshot(examples["card"], seed_todos, FIRST_TODO),
            DataviewScreenshot(examples["kanban"], seed_todos, FIRST_TODO),
            DataviewScreenshot(examples["calendar"], seed_todos, FIRST_TODO),
            DataviewScreenshot(examples["gantt"], seed_initiatives, FIRST_INITIATIVE),
            DataviewScreenshot(examples["pivot_table"], seed_todos, "In Progress"),
            DataviewScreenshot(
                examples["file_browser"],
                seed_files,
                FIRST_FILE,
                route_name="files_module_files",
            ),
        )
        self.assertCountEqual(
            [example.dataview.configuration.view_type for example in screenshots],
            [definition.id for definition in built_in_dataviews()],
        )
        return [
            E2ERequestScenario(
                name=example.dataview.configuration.view_type,
                user=self.admin_user,
                prepare=partial(self.prepare_example, example),
                actions=[
                    E2EAction(
                        name="Capture full dataview page",
                        execute=partial(self.capture_example, example),
                    )
                ],
            )
            for example in screenshots
        ]
