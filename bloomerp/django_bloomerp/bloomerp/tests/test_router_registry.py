"""Tests for route registry behavior."""

from django.apps import apps
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse

from bloomerp.router import BloomerpRouteRegistry, RouteDefinition, RouteType
from bloomerp.tests.utils.users import create_admin


def sample_function_view(request, *args, **kwargs):
    return HttpResponse("ok")


def first_route_view(request, *args, **kwargs):
    return HttpResponse("first")


def second_route_view(request, *args, **kwargs):
    return HttpResponse("second")


class BloomerpRouteRegistryTests(TestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.admin_user = create_admin()

    def test_route_types_keep_their_ids_and_describe_their_defaults(self) -> None:
        """Keep enum lookup compatible while exposing the typed route definitions."""
        for route_type in RouteType:
            with self.subTest(route_type=route_type):
                self.assertIsInstance(route_type.definition, RouteDefinition)
                self.assertEqual(route_type.value, route_type.definition.id)
                self.assertIs(RouteType(route_type.value), route_type)
                self.assertTrue(route_type.definition.description)
        self.assertTrue(RouteType.APP.definition.in_global_search)
        self.assertFalse(RouteType.COMPONENT.definition.in_global_search)

    def test_component_path_prefix_and_django_resolution(self) -> None:
        """Prefix paths and reverse names once, including names derived from a title."""
        registry = BloomerpRouteRegistry()
        registry.register(
            route_type="component", path="widgets/preview/", url_name="widget_preview",
        )(sample_function_view)
        registry.register(
            route_type=RouteType.COMPONENT, path="/components/widgets/load/", url_name="components_widget_load",
        )(sample_function_view)
        registry.register(
            route_type="component", path="widgets/status/", name="Widget status",
        )(sample_function_view)

        patterns = tuple(registry.create_url_patterns())
        for name, path in (
            ("components_widget_preview", "/components/widgets/preview/"),
            ("components_widget_load", "/components/widgets/load/"),
            ("components_widget_status", "/components/widgets/status/"),
        ):
            with self.subTest(name=name):
                self.assertEqual(reverse(name, urlconf=patterns), path)
                self.assertEqual(resolve(path, urlconf=patterns).url_name, name)
        for route in registry.get_routes_by_type("component"):
            self.assertTrue(route.is_component)
            self.assertFalse(route.searchable)
            self.assertFalse(route.translatable)

    def test_component_regex_retains_its_pattern(self) -> None:
        """Use a complete component regex without prepending a second prefix."""
        registry = BloomerpRouteRegistry()
        expression = r"^components/widgets/(?P<item_id>[0-9]+)/$"
        registry.register(
            route_type="component", re_path=expression, url_name="widget_by_id",
        )(sample_function_view)
        patterns = tuple(registry.create_url_patterns())
        self.assertEqual(patterns[0].pattern.regex.pattern, expression)
        match = resolve("/components/widgets/7/", urlconf=patterns)
        self.assertEqual(match.kwargs, {"item_id": "7"})
        self.assertEqual(match.url_name, "components_widget_by_id")

    def test_component_override_matches_a_legacy_component(self) -> None:
        """Allow an explicit component to replace the same legacy endpoint."""
        registry = BloomerpRouteRegistry()
        registry.register(path="/components/widgets/preview/", url_name="preview")(first_route_view)
        self.assertIs(registry.routes[0].route_type, RouteType.APP)
        self.assertTrue(registry.routes[0].is_component)
        registry.register(
            route_type="component", path="widgets/preview/", url_name="preview", override=True,
        )(second_route_view)
        self.assertEqual(len(registry.routes), 1)
        self.assertIs(registry.routes[0].route_type, RouteType.COMPONENT)
        self.assertEqual(registry.routes[0].view(self.factory.get("/")).content, b"second")

    def test_override_route_replaces_earlier_conflicting_route(self):
        registry = BloomerpRouteRegistry()
        registry.register(path="/same/", name="Same", url_name="same")(first_route_view)
        registry.register(path="/same/", name="Same", url_name="same", override=True)(second_route_view)

        self.assertEqual(len(registry.routes), 1)
        self.assertTrue(registry.routes[0].override)

        request = self.factory.get("/same/")
        request.user = self.admin_user
        response = registry.routes[0].view(request)

        self.assertEqual(response.content, b"second")

    def test_non_override_route_does_not_replace_earlier_override_route(self):
        registry = BloomerpRouteRegistry()
        registry.register(path="/same/", name="Same", url_name="same", override=True)(first_route_view)
        registry.register(path="/same/", name="Same", url_name="same")(second_route_view)

        self.assertEqual(len(registry.routes), 1)
        self.assertTrue(registry.routes[0].override)

        request = self.factory.get("/same/")
        request.user = self.admin_user
        response = registry.routes[0].view(request)

        self.assertEqual(response.content, b"first")

    def test_get_routes_by_app_returns_only_routes_owned_by_app(self):
        registry = BloomerpRouteRegistry()
        registry.register(path="/owned/", name="Owned")(sample_function_view)
        registry.register(path="/other/", name="Other")(second_route_view)
        registry.routes[1].owner_app_label = "another_app"

        routes = registry.get_routes_by_app(apps.get_app_config("bloomerp"))

        self.assertEqual([route.path for route in routes], ["/owned/"])
