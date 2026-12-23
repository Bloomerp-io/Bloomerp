"""Independent Inbox, event-row, and event-date permissions for calendar rendering."""

import json
from typing import Any

from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase

from bloomerp.components.objects.dataviews.dataview import _build_dataview_state, dataview
from bloomerp.dataviews.calendar.renderer import CalendarDataviewRenderer
from bloomerp.models import ApplicationField
from bloomerp.filters.definition import FilterCondition
from bloomerp.models.communication.calendar import CalendarEvent
from bloomerp.models.communication.inbox.inbox import Inbox
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.permissions.definition import RowPolicyRuleContent
from bloomerp.permissions.manager import PolicyManager
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.tests.communication.inbox_calendar_fixtures import InboxCalendarFixtures


class InboxCalendarPolicyTests(InboxCalendarFixtures, TestCase):
    """Exercise compiled policies at the calendar's rendering boundary."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Populate runtime field definitions for real field-policy evaluation."""
        call_command("save_application_fields", suppress_output=True, verbosity=0)

    def setUp(self) -> None:
        """Create placed meetings and a normal Inbox owner without event grants."""
        super().setUp()
        self.prepare_calendar()
        PolicyManager.create_policy(
            Inbox,
            global_permissions=["view"],
            field_permissions={"__all__": ["view"]},
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["view"], connector="AND", conditions=[]
                )
            ],
        ).assign_user(self.owner)

    def render_calendar(self, request: HttpRequest) -> HttpResponse:
        """Exercise the normal dataview endpoint with a real calendar preference and Inbox filter."""
        content_type = ContentType.objects.get_for_model(CalendarEvent)
        preference = PreferenceManager(request.user).get_or_create_selected(
            UserListViewPreference, {"content_type_id": content_type.pk}
        )
        preference.view_type = "calendar"
        preference.options = {
            "calendar": {
                "start_field": "start",
                "end_field": "end",
                "start_date_field": "start_date",
                "end_date_field": "end_date",
                "view_mode": "month",
            }
        }
        preference.save()
        query = request.GET.copy()
        query["filter"] = json.dumps(
            [
                {
                    "connector": "AND",
                    "conditions": [
                        {
                            "field_path": "inboxes",
                            "lookup_id": "values_in",
                            "value": [str(self.source.pk)],
                        }
                    ],
                }
            ]
        )
        query["cancelled"] = "false"
        request.GET = query
        return dataview(request, content_type_id=content_type.pk)

    def measure_events(self, request: HttpRequest) -> tuple[list[dict[str, Any]], int]:
        """Measure permission and colour work independently of toolbar and action rendering."""
        content_type = ContentType.objects.get_for_model(CalendarEvent)
        state = _build_dataview_state(request, content_type.pk)
        renderer = CalendarDataviewRenderer(state)
        start, end, color = [
            ApplicationField.get_by_field(CalendarEvent, name)
            for name in ("start", "end", "organizing_inbox")
        ]
        with CaptureQueriesContext(connection) as queries:
            events, _ = renderer._build_events(state.queryset, start, end, color, view_mode="month")
        return events, len(queries)

    def test_calendar_batches_date_change_and_colour_checks(self) -> None:
        """
        Use case: A viewer can move only one meeting and can see its organizing Inbox.
        Expected result: Adding meetings preserves per-row decisions without more queries.
        """
        # 1. Grant placement and date access to all rows, with editing restricted by title.
        PolicyManager.create_policy(
            CalendarEvent, global_permissions=["view"],
            field_permissions={"__all__": ["view"]},
            row_permissions=[RowPolicyRuleContent(permissions=["view"], conditions=[])],
        ).assign_user(self.owner)
        PolicyManager.create_policy(
            CalendarEvent, global_permissions=["change"],
            field_permissions={"start": ["change"], "end": ["change"]},
            row_permissions=[RowPolicyRuleContent(permissions=["change"], conditions=[
                FilterCondition(field_path="title", lookup_id="equals", value=self.timed.title),
            ])],
        ).assign_user(self.owner)
        CalendarEvent.objects.filter(pk=self.timed.pk).update(organizing_inbox=self.source)
        request = RequestFactory().get("/calendar/")
        request.user = self.owner
        self.render_calendar(request)
        self.measure_events(request)
        _, initial_count = self.measure_events(request)

        # 2. Repeat a foreign key across newly visible, read-only events.
        for index in range(6):
            meeting = self.create_event(f"Additional {index}", organizing_inbox=self.source)
            meeting.inboxes.add(self.source)
        events, batch_count = self.measure_events(request)
        self.assertEqual(batch_count, initial_count)
        self.assertEqual(len(events), 8)
        self.assertEqual([event["object"] for event in events if event["can_move"]], [self.timed])
        self.assertEqual(sum(bool(event["color_groups"]) for event in events), 7)

    def test_row_specific_date_denial_does_not_expose_events_or_counts(self) -> None:
        """Only rows whose corresponding date representation is readable enter the grid."""
        common = PolicyManager.create_policy(
            CalendarEvent,
            field_permissions={
                name: ["view"] for name in ("inboxes", "all_day", "cancelled")
            },
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["view"], connector="AND", conditions=[]
                )
            ],
        )
        dates = PolicyManager.create_policy(
            CalendarEvent,
            field_permissions={name: ["view"] for name in ("start", "end")},
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["view"],
                    connector="AND",
                    conditions=[
                        FilterCondition(
                            field_path="title",
                            lookup_id="equals",
                            value=self.timed.title,
                        )
                    ],
                )
            ],
        )
        for policy in (common, dates):
            PolicyManager.assign(policy, self.owner)
        hidden = self.create_event("Private date meeting")
        hidden.inboxes.add(self.source)
        request = RequestFactory().get("/calendar/")
        request.user = self.owner
        response = self.render_calendar(request)
        self.assertContains(response, self.timed.title)
        self.assertNotContains(response, self.all_day.title)
        self.assertNotContains(response, hidden.title)
        self.assertNotContains(response, str(hidden.pk))

    def test_group_row_policy_does_not_expand_inbox_placement(self) -> None:
        """Event grants through a group remain intersected with the selected Inbox's M2M."""
        group = Group.objects.create(name="Inbox calendar viewers")
        self.owner.groups.add(group)
        policy = PolicyManager.create_policy(
            CalendarEvent,
            field_permissions={"__all__": ["view"]},
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["view"], connector="AND", conditions=[]
                )
            ],
        )
        PolicyManager.assign(policy, group)
        request = RequestFactory().get("/calendar/")
        request.user = self.owner
        response = self.render_calendar(request)
        self.assertContains(response, self.timed.title)
        self.assertNotContains(response, self.unplaced.title)
        self.assertNotContains(response, self.cancelled.title)

    def test_date_fields_without_placement_permission_are_insufficient(self) -> None:
        """A user must be allowed to see membership in this Inbox calendar as well as dates."""
        policy = PolicyManager.create_policy(
            CalendarEvent,
            field_permissions={
                name: ["view"] for name in ("all_day", "cancelled", "start", "end")
            },
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["view"], connector="AND", conditions=[]
                )
            ],
        )
        PolicyManager.assign(policy, self.owner)
        request = RequestFactory().get("/calendar/")
        request.user = self.owner
        with self.assertRaises(PermissionDenied):
            self.render_calendar(request)

    def test_date_only_readers_can_view_all_day_events_without_timed_fields(
        self,
    ) -> None:
        """The adapter must not require timed start/end permissions to show date-only events."""
        policy = PolicyManager.create_policy(
            CalendarEvent,
            field_permissions={
                name: ["view"]
                for name in (
                    "inboxes",
                    "all_day",
                    "cancelled",
                    "start_date",
                    "end_date",
                )
            },
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["view"], connector="AND", conditions=[]
                )
            ],
        )
        PolicyManager.assign(policy, self.owner)
        request = RequestFactory().get("/calendar/")
        request.user = self.owner
        response = self.render_calendar(request)
        self.assertContains(response, self.all_day.title)
        self.assertNotContains(response, self.timed.title)
