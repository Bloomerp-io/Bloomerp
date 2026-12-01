from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _
from pydantic import Field

from bloomerp.dataviews.definition import (
    BaseDataview,
    PageSize,
    application_field_name_choices,
    page_size_choices,
)

if TYPE_CHECKING:
    from bloomerp.models.application_field import ApplicationField


class TableDataView(BaseDataview):
    """Compare records side by side in rows and columns.

    Choose the columns and their order, set an initial sort, and control how
    many records appear per page. Readers can sort supported columns and use
    filters to narrow the list. Use a table when scanning across fields matters,
    such as reviewing invoice amounts, due dates, and statuses together.
    """

    view_type: Literal["table"] = Field(default="table", description="Select the table view.")
    dataview_component_id: str | None = Field(
        default="datatable", description="Registered component that renders the table body."
    )
    page_size: Literal[10, 25, 50, 100] = Field(
        default=25, description="The number of records shown on each page."
    )
    sort_field: str | None = Field(
        default=None, description="The field used for table sorting."
    )
    sort_direction: Literal["asc", "desc"] = Field(
        default="asc", description="The direction used for table sorting."
    )
    application_field_options = {"sort_field": "single"}

    @classmethod
    def create_form_field(cls, name, field_info, state):
        application_fields = state.accessible_fields
        field_options = {
            "page_size": (
                forms.TypedChoiceField,
                {
                    **page_size_choices(application_fields),
                    "label": _("Page size"),
                    "help_text": _("The number of records shown on each page."),
                },
            ),
            "sort_field": (
                forms.TypedChoiceField,
                {
                    **sort_field_choices(application_fields),
                    "label": _("Sort on"),
                    "help_text": _("The field used for table sorting."),
                },
            ),
            "sort_direction": (
                forms.ChoiceField,
                {
                    **sort_direction_choices(application_fields),
                    "label": _("Sort direction"),
                    "help_text": _("The direction used for table sorting."),
                },
            ),
        }
        field_definition = field_options.get(name)
        if field_definition is None:
            return super().create_form_field(name, field_info, state)
        field_cls, kwargs = field_definition
        return field_cls(required=False, **kwargs)


def sort_field_choices(
    application_fields: QuerySet[ApplicationField],
) -> dict[str, Any]:
    return {
        "choices": application_field_name_choices(
            application_fields,
            include_empty=True,
            empty_label=_("Default"),
        ),
        "coerce": lambda value: value or None,
        "empty_value": None,
    }


def sort_direction_choices(
    _application_fields: QuerySet[ApplicationField],
) -> dict[str, Any]:
    return {
        "choices": [
            ("asc", _("Ascending")),
            ("desc", _("Descending")),
        ]
    }
