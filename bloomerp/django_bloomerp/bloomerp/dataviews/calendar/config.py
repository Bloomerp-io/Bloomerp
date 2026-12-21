from __future__ import annotations

import re

from typing import TYPE_CHECKING, Any, ClassVar, Literal

from django import forms
from django.db import models
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _
from pydantic import Field, field_validator, model_validator
from pydantic.fields import FieldInfo

from bloomerp.dataviews.definition import (
    LabeledDataview,
    DataviewState,
    application_field_choices,
)

from bloomerp.form_fields.mapping_field import MappingField

if TYPE_CHECKING:
    from bloomerp.models.application_field import ApplicationField


class CalendarViewMode(models.TextChoices):
    DAY = "day", _("Day")
    WEEK = "week", _("Week")
    MONTH = "month", _("Month")
    YEAR = "year", _("Year")
    LIST = "list", _("List")


class CalendarDataView(LabeledDataview):
    """See dated records on a calendar or in a chronological list.

    Map model fields to event dates or times. You can show timed events and
    all-day events together, choose a day, week, month, year, or list view,
    and color events by a field such as status. Use a calendar for appointments,
    deadlines, or other records you want to find by date.
    """

    view_type: Literal["calendar"] = Field(default="calendar", description="Select the calendar view.")
    dataview_component_id: str | None = Field(
        default="calendar", description="Registered component that renders the calendar body."
    )
    start_field: str | None = Field(
        default=None, description="Date or date-time field that places the start of each event."
    )
    end_field: str | None = Field(
        default=None, description="Date or date-time field that sets the end of each event range."
    )
    start_date_field: str | None = Field(
        default=None, description="Start date for an all-day event. Configure this with `end_date_field`."
    )
    end_date_field: str | None = Field(
        default=None, description="Exclusive end date for an all-day event. Configure this with `start_date_field`."
    )
    view_mode: Literal["normal", "split", "drawer"] = Field(
        default="drawer", description="Choose how the calendar opens the details of a selected event."
    )
    calendar_view_mode: Literal["day", "week", "month", "year", "list"] = Field(
        default="week", description="Calendar period or list layout to display by default."
    )
    color_grouping_field: str | None = Field(
        default=None, description="Field whose values determine event colors and the legend."
    )
    event_colouring: dict[str, str] = Field(
        default_factory=dict, description="Map calendar grouping values to six-digit hex colors."
    )
    application_field_options: ClassVar[dict[str, Literal["single", "multiple"]]] = {
        "start_field": "single",
        "end_field": "single",
        "start_date_field": "single",
        "end_date_field": "single",
        "color_grouping_field": "single",
    }

    @model_validator(mode="before")
    @classmethod
    def read_legacy_period(cls, value: Any) -> Any:
        """Keep saved calendar periods readable after separating detail navigation mode."""
        if isinstance(value, dict) and value.get("view_mode") in ("day", "week", "month", "year", "list"):
            value = dict(value)
            value.setdefault("calendar_view_mode", value.pop("view_mode"))
        return value

    @model_validator(mode="after")
    def validate_date_pair(self) -> CalendarDataView:
        """Require both boundaries when configuring a separate all-day date range."""
        if bool(self.start_date_field) != bool(self.end_date_field):
            raise ValueError("Configure both all-day date fields or neither.")
        if self.start_date_field and bool(self.start_field) != bool(self.end_field):
            raise ValueError("Configure both timed fields when combining timed and all-day ranges.")
        return self

    @classmethod
    def form_factory(cls, state: DataviewState) -> type[forms.Form]:
        """Keep custom colors attached to the saved grouping field."""
        base = super().form_factory(state)
        previous = getattr(state.options, "color_grouping_field", None)

        class CalendarOptionsForm(base):
            def clean(self) -> dict[str, Any]:
                """Reset stale colors when the grouping field changes."""
                cleaned = super().clean()
                if cleaned.get("color_grouping_field") != previous:
                    cleaned["event_colouring"] = {}
                return cleaned

        return CalendarOptionsForm

    @field_validator("event_colouring")
    @classmethod
    def validate_event_colours(cls, value: dict[str, str]) -> dict[str, str]:
        """Accept only safe six-digit CSS hex colors for calendar items."""
        if any(not re.fullmatch(r"#[0-9a-fA-F]{6}", colour) for colour in value.values()):
            raise ValueError("Event colors must use six-digit hex colors, such as #336699.")
        return value

    @classmethod
    def create_form_field(cls, name: str, field_info: FieldInfo, state: DataviewState) -> forms.Field | None:
        """Offer readable temporal fields for timed and exclusive date-only ranges."""
        if name == "event_colouring":
            from .renderer import CalendarDataviewRenderer

            renderer = CalendarDataviewRenderer(state)
            groups = renderer.colour_mapping_choices()
            saved = getattr(state.options, name, {})
            for key in saved:
                groups.setdefault(key, key)
            return MappingField(
                left_field=forms.CharField(
                    strip=False, widget=forms.Select(choices=[("", _("Choose value")), *groups.items()])
                ),
                right_field=forms.RegexField(
                    regex=r"\A#[0-9a-fA-F]{6}\Z",
                    widget=forms.TextInput(attrs={"type": "color"}),
                ),
                required=False,
                label=_("Event colors"),
                help_text=_("Choose a color grouping first, then assign colors to its values."),
            )
        application_fields = state.accessible_fields
        field_options = {
            "start_field": (
                forms.TypedChoiceField,
                {
                    **date_field_choices(application_fields),
                    "label": _("Date field"),
                    "help_text": _("The date field used to place records on the calendar."),
                },
            ),
            "end_field": (
                forms.TypedChoiceField,
                {
                    **date_field_choices(application_fields),
                    "label": _("End date field"),
                    "help_text": _("Optional date field used as the end of an event range."),
                },
            ),
            "calendar_view_mode": (
                forms.ChoiceField,
                {
                    **view_mode_choices(application_fields),
                    "label": _("Calendar period"),
                    "help_text": _("The calendar period to show."),
                },
            ),
            "color_grouping_field": (
                forms.TypedChoiceField,
                {
                    **calendar_color_field_choices(application_fields),
                    "label": _("Color grouping"),
                    "help_text": _("Optional field used to color calendar items and build the legend."),
                },
            ),
        }
        if name in {"start_date_field", "end_date_field"}:
            return forms.TypedChoiceField(
                required=False,
                choices=application_field_choices(
                    application_fields, include_empty=True,
                    empty_label=_("No all-day date field"), field_types={"DateField"},
                ),
                label=_("All-day start date") if name == "start_date_field" else _("All-day end date (exclusive)"),
                coerce=optional_field_name,
                empty_value=None,
            )
        field_definition = field_options.get(name)
        if field_definition is None:
            return super().create_form_field(name, field_info, state)
        field_cls, kwargs = field_definition
        return field_cls(required=False, **kwargs)


def optional_field_name(value: str) -> str | None:
    """Normalize an empty optional field selection to no configured field."""
    return value or None


def date_field_choices(
    application_fields: QuerySet[ApplicationField],
) -> dict[str, Any]:
    return {
        "choices": application_field_choices(
            application_fields,
            include_empty=True,
            empty_label=_("Select a date field"),
            field_types={"DateField", "DateTimeField"},
        ),
        "coerce": lambda value: value or None,
        "empty_value": None,
    }


def view_mode_choices(
    _application_fields: QuerySet[ApplicationField],
) -> dict[str, Any]:
    return {"choices": CalendarViewMode.choices}


def calendar_color_field_choices(
    application_fields: QuerySet[ApplicationField],
) -> dict[str, Any]:
    return {
        "choices": application_field_choices(
            application_fields,
            include_empty=True,
            empty_label=_("No color grouping"),
        ),
        "coerce": lambda value: value or None,
        "empty_value": None,
    }
