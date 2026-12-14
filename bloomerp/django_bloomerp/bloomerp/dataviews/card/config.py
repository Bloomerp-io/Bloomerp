from typing import Literal

from django import forms
from django.utils.translation import gettext_lazy as _
from pydantic import Field

from bloomerp.dataviews.definition import (
    LabeledDataview,
    page_size_choices,
)


class CardDataView(LabeledDataview):
    """Browse records in a grid with one card per record.

    Each card shows the record's label, selected fields, and any available
    record actions. Use cards when readers benefit from seeing each record
    as a unit, such as browsing contacts or a product catalog.
    """

    view_type: Literal["card"] = Field(default="card", description="Select the card grid.")
    dataview_component_id: str | None = Field(
        default="card-view", description="Registered component that renders the card grid."
    )
    page_size: Literal[10, 25, 50, 100] = Field(
        default=25, description="The number of cards shown on each page."
    )

    @classmethod
    def create_form_field(cls, name, field_info, state):
        if name == "page_size":
            return forms.TypedChoiceField(
                **page_size_choices(state.accessible_fields),
                label=_("Page size"),
                help_text=_("The number of cards shown on each page."),
                required=False,
            )
        return super().create_form_field(name, field_info, state)
