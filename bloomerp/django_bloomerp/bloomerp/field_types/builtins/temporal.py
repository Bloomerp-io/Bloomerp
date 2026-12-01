from bloomerp.field_types.utils.form_field_factories import form
from bloomerp.field_types.lookups import (
    DATE_LOOKUPS,
    NUMERIC_LOOKUPS,
    TIME_LOOKUPS,
    WEEK_LOOKUPS,
)
from bloomerp.field_types.construction import (
    AUTO_NOW_ADD_FIELD_OPTION,
    AUTO_NOW_FIELD_OPTION,
    COMMON_FIELD_OPTIONS,
)
from bloomerp.field_types.utils.widget_factories import widget
from bloomerp.form_fields.week_field import WeekFormField
from bloomerp.model_fields.week_field import WeekField
from bloomerp.widgets.week_widget import WeekWidget
from django import forms
from django.db import models
from bloomerp.field_types.registry import (
    FieldConstruction,
    FieldTypeDefinition,
    FieldTypeRegistry,
)
from bloomerp.field_types.builtins.display import standard_display_options

DATE_FIELD = FieldTypeDefinition(
    form_factory=form(forms.DateField),
    id="DateField",
    description="Store a calendar date for values such as deadlines or birthdays.",
    icon="fa-solid fa-calendar-days",
    model_field_cls=models.DateField,
    label="Date Field",
    lookups=tuple(DATE_LOOKUPS),
    construction=FieldConstruction(
        defaults={},
        options=(
            *COMMON_FIELD_OPTIONS,
            AUTO_NOW_FIELD_OPTION,
            AUTO_NOW_ADD_FIELD_OPTION,
        ),
    ),
    widget_factory=widget(
        forms.widgets.DateInput,
        attrs={"type": "date"},
        format="%Y-%m-%d",
    ),
    display_options=standard_display_options,
)

WEEK_FIELD = FieldTypeDefinition(
    id="WeekField",
    description="Store an ISO year and week for planning or reporting by week.",
    icon="fa-solid fa-calendar-week",
    model_field_cls=WeekField,
    label="Week Field",
    lookups=tuple(WEEK_LOOKUPS),
    construction=FieldConstruction(
        defaults={"max_length": 8}, options=tuple(COMMON_FIELD_OPTIONS)
    ),
    widget_factory=widget(WeekWidget, attrs={}),
    form_factory=form(WeekFormField, virtual=False),
    display_options=standard_display_options,
)

DATE_TIME_FIELD = FieldTypeDefinition(
    form_factory=form(forms.DateTimeField),
    id="DateTimeField",
    description="Store a date and time for values such as appointments and timestamps.",
    icon="fa-solid fa-clock",
    model_field_cls=models.DateTimeField,
    label="DateTime Field",
    lookups=tuple(DATE_LOOKUPS),
    construction=FieldConstruction(
        defaults={},
        options=(
            *COMMON_FIELD_OPTIONS,
            AUTO_NOW_FIELD_OPTION,
            AUTO_NOW_ADD_FIELD_OPTION,
        ),
    ),
    widget_factory=widget(
        forms.widgets.DateTimeInput,
        attrs={"type": "datetime-local"},
        format="%Y-%m-%dT%H:%M:%S",
    ),
    display_options=standard_display_options,
)

TIME_FIELD = FieldTypeDefinition(
    form_factory=form(forms.TimeField),
    id="TimeField",
    description="Store a time of day independently of the date.",
    icon="fa-solid fa-clock",
    model_field_cls=models.TimeField,
    label="Time Field",
    lookups=tuple(TIME_LOOKUPS),
    construction=FieldConstruction(defaults={}, options=tuple(COMMON_FIELD_OPTIONS)),
    widget_factory=widget(forms.widgets.TimeInput, attrs={}),
    display_options=standard_display_options,
)

DURATION_FIELD = FieldTypeDefinition(
    form_factory=form(forms.DurationField),
    id="DurationField",
    description="Store an elapsed time or interval.",
    icon="fa-solid fa-hourglass-half",
    model_field_cls=models.DurationField,
    label="Duration Field",
    lookups=tuple(NUMERIC_LOOKUPS),
    construction=FieldConstruction(defaults={}, options=tuple(COMMON_FIELD_OPTIONS)),
    display_options=standard_display_options,
)


def register(registry: FieldTypeRegistry) -> None:
    registry.register("DATE_FIELD", DATE_FIELD)
    registry.register("WEEK_FIELD", WEEK_FIELD)
    registry.register("DATE_TIME_FIELD", DATE_TIME_FIELD)
    registry.register("TIME_FIELD", TIME_FIELD)
    registry.register("DURATION_FIELD", DURATION_FIELD)
