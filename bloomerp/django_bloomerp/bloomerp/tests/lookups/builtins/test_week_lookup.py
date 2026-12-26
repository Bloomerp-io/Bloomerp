from datetime import date

from django.core.exceptions import ValidationError

from bloomerp.lookups.definition import FilterFieldContext

from bloomerp.lookups.builtins.week import WEEK
from bloomerp.tests.base import BloomerpLookupTestCase, LookupScenario
from bloomerp.tests.lookups.builtins.date_part_scenarios import date_part_scenario


class TestWeekLookup(BloomerpLookupTestCase):
    lookup = WEEK

    def get_test_scenarios(self) -> list[LookupScenario]:
        return [date_part_scenario(self, "week", 37, date(2026, 9, 12), date(2026, 9, 14))]

    def test_missing_week_is_invalid(self) -> None:
        """Reject empty calendar-component values before calling int()."""
        field = self.get_application_field("date_joined")
        factory = self.get_lookup().get_form_factory()
        form = factory(FilterFieldContext(
            field_type=field.get_field_type(), application_field=field,
        ))
        for value in ("", None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                form.clean(value)
