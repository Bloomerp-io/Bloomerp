from datetime import date

from django.db.models import Q

from bloomerp.field_types.builtins.relations import REL_NOT_IN_LOOKUP
from bloomerp.lookups.builtins.not_in import NOT_IN
from bloomerp.lookups.definition import CompiledLookup, CompiledSQL, SQLLookupContext
from bloomerp.models.document_templates.document_template import DocumentTemplate
from bloomerp.tests.base import (
    BloomerpLookupTestCase,
    LookupScenario,
    PythonEvaluation,
)


class TestNotInLookup(BloomerpLookupTestCase):
    lookup = NOT_IN

    def get_test_scenarios(self) -> list[LookupScenario]:
        return [
            LookupScenario(
                name="CSV integers",
                application_field=lambda: self.get_application_field("age"),
                field_path="age",
                expression="not_in",
                value="20, 25, 29",
                sql_context=SQLLookupContext(
                    field_path="age",
                    sql_type="integer",
                    nullable=False,
                ),
                sql_value=(20, 25, 29),
                expected_lookup=CompiledLookup(predicate=~Q(age__in=(20, 25, 29))),
                expected_sql=CompiledSQL(
                    clause="age NOT IN (%s, %s, %s)",
                    parameters=(20, 25, 29),
                ),
                python_evaluations=[
                    PythonEvaluation(actual="24", expected=True),
                    PythonEvaluation(actual="25", expected=False),
                    PythonEvaluation(actual=["25"], expected=True),
                ],
            ),
            LookupScenario(
                name="empty candidate list",
                application_field=lambda: self.get_application_field("age"),
                field_path="age",
                expression="nin",
                value=[],
                expected_lookup=CompiledLookup(predicate=~Q(age__in=())),
                expected_sql=CompiledSQL(clause="1 = 1"),
            ),
            LookupScenario(
                name="nullable field preserves null rows",
                application_field=lambda: self.get_application_field("date_joined"),
                field_path="date_joined",
                expression="nin",
                value=["2026-09-12", "2026-09-13"],
                sql_context=SQLLookupContext(
                    field_path="date_joined",
                    sql_type="date",
                    nullable=True,
                ),
                sql_value=(date(2026, 9, 12), date(2026, 9, 13)),
                expected_lookup=CompiledLookup(
                    predicate=~Q(
                        date_joined__in=(date(2026, 9, 12), date(2026, 9, 13))
                    )
                ),
                expected_sql=CompiledSQL(
                    clause=(
                        "(date_joined NOT IN (%s, %s) OR date_joined IS NULL)"
                    ),
                    parameters=(date(2026, 9, 12), date(2026, 9, 13)),
                ),
            ),
        ]

class TestRelationNotInLookup(BloomerpLookupTestCase):
    """Cover the bound relation lookup without altering the scalar definition."""

    lookup = REL_NOT_IN_LOOKUP
    create_foreign_models = True

    def get_test_scenarios(self) -> list[LookupScenario]:
        """Exercise ordinary lookup cleaning, compilation and Python evaluation."""
        country_ids = tuple(self.CountryModel.objects.order_by("pk").values_list("pk", flat=True)[:2])
        content_ids = tuple(self.get_content_type_for_model(model).pk for model in (self.CustomerModel, self.CountryModel))
        return [
            LookupScenario(
                name="FK accepts multiple IDs and retains a missing foreign key",
                application_field=lambda: self.get_application_field("country"),
                field_path="country",
                expression="not_in",
                form_value=[str(value) for value in country_ids],
                expected_cleaned_form_value=country_ids,
                value=country_ids,
                expected_lookup=CompiledLookup(predicate=~Q(country__in=country_ids)),
                python_evaluations=[
                    PythonEvaluation(actual=str(country_ids[0]), expected=False),
                    PythonEvaluation(actual=None, expected=True),
                ],
            ),
            LookupScenario(
                name="O2M accepts CSV IDs and a mixed collection does not match",
                application_field=lambda: self.get_application_field("countries", self.PlanetModel),
                field_path="countries",
                expression="nin",
                form_value=",".join(str(value) for value in country_ids),
                expected_cleaned_form_value=country_ids,
                value=country_ids,
                expected_lookup=CompiledLookup(predicate=~Q(countries__in=country_ids)),
                python_evaluations=[
                    PythonEvaluation(actual=[country_ids[0], -1], expected=False),
                    PythonEvaluation(actual=[{"id": country_ids[0]}, {"id": None}], expected=False),
                    PythonEvaluation(actual=[], expected=True),
                ],
            ),
            LookupScenario(
                name="M2M accepts selected IDs and excludes if any selected value matches",
                application_field=lambda: self.get_application_field("content_types", DocumentTemplate),
                field_path="content_types",
                expression="not_in",
                form_value=[str(value) for value in content_ids],
                expected_cleaned_form_value=tuple(sorted(content_ids)),
                value=content_ids,
                expected_lookup=CompiledLookup(predicate=~Q(content_types__in=content_ids)),
                python_evaluations=[
                    PythonEvaluation(actual=[-1, str(content_ids[1])], expected=False),
                    PythonEvaluation(actual=[-1], expected=True),
                    PythonEvaluation(actual=[], expected=True),
                ],
            ),
            LookupScenario(
                name="An empty relation selection adds no restriction",
                application_field=lambda: self.get_application_field("country"),
                field_path="country",
                expression="nin",
                form_value=[],
                expected_cleaned_form_value=(),
                value=[],
                expected_lookup=CompiledLookup(predicate=~Q(country__in=())),
                python_evaluations=[PythonEvaluation(actual=country_ids[0], expected=True)],
            ),
        ]
