import asyncio
from typing import Any
from unittest.mock import patch

from django_celery_beat.models import CrontabSchedule
from django.contrib.auth.models import AnonymousUser
from django.db import connection, models
from django.test import RequestFactory, SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve

from bloomerp.models.project_management.initiative import Initiative
from bloomerp.filters.definition import FilterCondition
from bloomerp.models.definition import ApiAccessSettings, ApiNesting, ApiSettings, BloomerpModelConfig
from bloomerp.permissions.definition import AccessRule, RowPolicyRuleContent
from bloomerp.tests.base import BaseBloomerpTestCaseWithModels
from bloomerp.utils.api import apply_queryset_nesting, generate_model_viewset_class, generate_serializer
from bloomerp.api.base import BloomerpModelViewSet


class GeneratedModelApiRouteTests(SimpleTestCase):
    def test_generated_viewset_can_be_built_in_async_context(self):
        async def build_viewset():
            return generate_model_viewset_class(
                model=Initiative,
                serializer=generate_serializer(Initiative),
                base_viewset=BloomerpModelViewSet,
            )

        viewset = asyncio.run(build_viewset())

        self.assertEqual(viewset.model, Initiative)

    def test_generated_model_endpoint_resolves(self):
        match = resolve("/api/initiatives/")

        self.assertEqual(match.url_name, "initiatives-list")

    def test_generated_serializer_normalizes_object_choice_values(self):
        serializer = generate_serializer(CrontabSchedule)()
        timezone_choices = serializer.fields["timezone"].choices

        first_choice_value = next(iter(timezone_choices.keys()))
        self.assertIsInstance(first_choice_value, str)


class GeneratedNestedReadTests(BaseBloomerpTestCaseWithModels):
    """Compare nested API reads across batch sizes with real anonymous access rules."""

    create_foreign_models = True
    auto_create_customers = False

    def configure_read(
        self, model: type[models.Model], fields: list[str], *,
        conditions: list[FilterCondition] | None = None, nesting: list[ApiNesting] | None = None,
    ) -> None:
        """Limit public rows and fields for one level of the response."""
        rule = AccessRule(
            row_permissions=[RowPolicyRuleContent(permissions=["view"], conditions=conditions or [])],
            field_permissions={name: ["view"] for name in fields},
        )
        config = BloomerpModelConfig(api_settings=ApiSettings(
            enable_auto_generation=True, nesting=nesting or [],
            access=ApiAccessSettings(anonymous=[rule]),
        ))
        self.enterContext(patch.object(model, "bloomerp_config", config, create=True))

    def read_rows(self, model: type[models.Model]) -> tuple[list[dict[str, Any]], int]:
        """Measure the complete generated queryset and serialization for a fresh request."""
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        with CaptureQueriesContext(connection) as queries:
            rows = apply_queryset_nesting(model.objects.order_by("pk"), model, request, "list")
            data = generate_serializer(model)(rows, many=True, context={"request": request}).data
        return list(data), len(queries)

    def test_scoped_nested_collections_scale_by_depth(self) -> None:
        """
        Use case: A public list includes two levels of nested collections.
        Expected result: Adding parents and children costs no more queries and hidden data stays out.
        """
        # 1. Restrict child fields and exclude an unreadable customer in each country.
        self.configure_read(self.PlanetModel, ["countries"], nesting=[
            ApiNesting(for_field="countries", fields=["customers"]),
            ApiNesting(for_field="countries.customers"),
        ])
        self.configure_read(self.CountryModel, ["name", "customers"])
        self.configure_read(self.CustomerModel, ["first_name"], conditions=[
            FilterCondition(field_path="age", lookup_id="equals", value=20),
        ])
        # 2. Compare a warm single-parent read to one with several populated parents.
        self.PlanetModel.objects.all().delete()
        for index in range(4):
            planet = self.create_planet(f"Planet {index}")
            country = self.create_country(f"Country {index}", planet)
            self.create_customer("Visible", "Private", 20, country=country)
            self.create_customer("Hidden", "Private", 30, country=country)
            if index == 0:
                self.read_rows(self.PlanetModel)
                _, single_count = self.read_rows(self.PlanetModel)
        data, batch_count = self.read_rows(self.PlanetModel)
        self.assertEqual(batch_count, single_count)
        self.assertEqual(data, [{"countries": [{"customers": [{"first_name": "Visible"}]}]}] * 4)

    def test_nested_foreign_key_distinguishes_denied_and_null(self) -> None:
        """
        Use case: A nested foreign key is missing, visible or filtered out.
        Expected result: Only missing keys become null and authorized labels are projected.
        """
        # 1. Give the related model a more restrictive policy than its parents.
        self.configure_read(self.CustomerModel, ["first_name", "country"], nesting=[
            ApiNesting(for_field="country", fields=["name"]),
        ])
        self.configure_read(self.CountryModel, ["name"], conditions=[
            FilterCondition(field_path="name", lookup_id="equals", value="Visible"),
        ])
        planet = self.create_planet("Planet")
        self.create_customer("Missing", "Test", 10)
        for name in ("Visible", "Hidden"):
            self.create_customer(name, "Test", 10, country=self.create_country(name, planet))
        # 2. Read all three parents together through the scoped prefetch path.
        rows, _ = self.read_rows(self.CustomerModel)
        self.assertEqual({row["first_name"]: row for row in rows}, {
            "Missing": {"first_name": "Missing", "country": None},
            "Visible": {"first_name": "Visible", "country": {"name": "Visible"}},
            "Hidden": {"first_name": "Hidden"},
        })

        # 3. Reusing an instance from a privileged request must not reuse its scoped results.
        privileged = RequestFactory().get("/")
        privileged.user = self.admin_user
        instance = apply_queryset_nesting(
            self.CustomerModel.objects.all(), self.CustomerModel, privileged, "retrieve",
        ).get(first_name="Hidden")
        public = RequestFactory().get("/")
        public.user = AnonymousUser()
        serializer = generate_serializer(self.CustomerModel)(instance, context={"request": public})
        self.assertEqual(serializer.data, {"first_name": "Hidden"})
