from typing import Any

from bs4 import BeautifulSoup
from django import forms
from django.http import QueryDict
from django.template.loader import render_to_string

from bloomerp.tests.base import BloomerpWidgetTestCase, WidgetOperation, WidgetScenario
from bloomerp.widgets.mapping_widget import MappingWidget


class TestMappingWidget(BloomerpWidgetTestCase[MappingWidget]):
    widget_class = MappingWidget

    def extract_multi_values(self, widget: MappingWidget) -> Any:
        """Extract multiple selected values with sparse row indices."""
        data = QueryDict(
            "mapping__rows=7&mapping__key_7=Applied&mapping__value_7=web&mapping__value_7=email"
        )
        return widget.value_from_datadict(data, {}, "mapping")

    def matches_multi_values(self, value: Any) -> bool:
        """Check that all selected values retain their mapping key."""
        return value == [("Applied", ["web", "email"])]

    def render_mapping(self, widget: MappingWidget) -> str:
        """Render saved values with independently named child inputs."""
        return widget.render(
            "mapping", {"Applied": ["web", "email"]}, attrs={"id": "id_mapping"}
        )

    def validates_rendered_mapping(self, value: Any) -> bool:
        """Check selected values, unique IDs and inert new-row markup."""
        return all(
            fragment in value
            for fragment in [
                'name="mapping__key_0"',
                'id="id_mapping__value_0"',
                'data-choice-label="Email" checked',
                "Website, Email",
                "data-mapping-up",
                "data-mapping-down",
                "data-mapping-key",
                "data-mapping-value",
                "data-mapping-selection",
                "data-mapping-template",
                "__prefix__",
            ]
        )

    def render_display_options(self, widget: MappingWidget) -> str:
        """Render a custom mapping and a plain input through the shared display options."""
        form = forms.Form()
        form.fields["aliases"] = forms.Field(widget=widget)
        form.fields["title"] = forms.CharField()
        return render_to_string(
            "cotton/features/dataviews/display_options.html",
            {"content_type_id": 1, "dataview_options_form": form},
        )

    def validates_display_layout(self, html: str) -> bool:
        """Check that the mapping stacks below its label and the text field stays inline."""
        soup = BeautifulSoup(html, "html.parser")
        return (
            soup.select_one(".space-y-2 > #id_aliases") is not None
            and soup.select_one(".flex > #id_title") is not None
        )

    def get_test_scenarios(self) -> list[WidgetScenario[MappingWidget]]:
        """Cover composable widgets through extraction and rendering scenarios."""
        return [
            WidgetScenario(
                name="Display options use the widget layout regardless of the field name",
                operations=[
                    WidgetOperation(
                        name="Render custom display options",
                        execute=self.render_display_options,
                        result_validators=self.validates_display_layout,
                    ),
                ],
            ),
            WidgetScenario(
                name="One-to-many mapping",
                constructor_kwargs={
                    "right_widget": forms.SelectMultiple(
                        choices=[("web", "Website"), ("email", "Email")]
                    )
                },
                operations=[
                    WidgetOperation(
                        name="Extract values",
                        execute=self.extract_multi_values,
                        result_validators=self.matches_multi_values,
                    ),
                    WidgetOperation(
                        name="Render values",
                        execute=self.render_mapping,
                        result_validators=self.validates_rendered_mapping,
                    ),
                ],
            )
        ]
