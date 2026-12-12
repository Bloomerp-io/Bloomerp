"""Value editor rendering and restoration through the scoped POST endpoint."""
import json
import re
from functools import partial
from datetime import timedelta
from html import unescape
from unittest import skip
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone

from bloomerp.filters.definition import FilterCondition
from bloomerp.models.document_templates.document_template import DocumentTemplate
from bloomerp.models.users.user_list_view_preference import UserListViewPreference
from bloomerp.permissions.definition import (
    AccessRule,
    PolicyContent,
    RowPolicyRuleContent,
)
from bloomerp.tests.base import (
    BloomerpComponentTestCase,
    ExpectedResult,
    RequestScenario,
)
from bloomerp.tokens import REQUEST_TOKEN_QUERY_KEYS, RequestToken

from .validators import response_has_widget, widget_has_input


def relation_not_in_picker_matches(response: HttpResponse, selected_ids: tuple[int, ...]) -> bool:
    """Check that the actual editor offers styled multiple selection and restores IDs."""
    widget = BeautifulSoup(json.loads(response.content)["widget"], "html.parser")
    root = widget.select_one('[bloomerp-component="foreign-field-widget"][data-is-m2m="true"]')
    return (
        root is not None
        and root.select_one(".foreign-field-control.input") is not None
        and set(map(str, json.loads(root["data-selected-ids"]))) == set(map(str, selected_ids))
    )


class TestValueEditorComponent(BloomerpComponentTestCase):
    """Check widget behavior without depending on HTML attribute order or styling."""

    view_name = "components_filters_value_editor"
    create_foreign_models = True

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Cover value restoration and model-scoped authorization for editor requests."""
        model_params = {
            "scope": "model",
            "id": self.get_content_type_for_model(self.CustomerModel).pk,
            "field_path": "first_name",
            "lookup_id": "equals",
        }
        scenarios = [
            RequestScenario(
                name="A model-scoped token authorizes the JSON value-editor POST",
                method="POST", user=self.normal_user, content_type="application/json",
                data=model_params, prepare=self.attach_view_token,
                expected=ExpectedResult(response_validators=[response_has_widget, widget_has_input(name="value", type="text")]),
            ),
            RequestScenario(
                name="The same user cannot load the value editor without the token",
                method="POST", user=self.normal_user, content_type="application/json",
                data=model_params, expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="EDITOR: Text equality renders a named text input",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data=model_params,
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", type="text"),
                ]),
            ),
            RequestScenario(
                name="RESTORE: Text restores quotes and markup as input data",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={**model_params, "value": 'David "<example>" & friends'},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", value='David "<example>" & friends'),
                ]),
            ),
            RequestScenario(
                name="EDITOR: Numeric field renders a number input and preserves zero",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={**model_params, "field_path": "age", "value": 0},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", type="number", value="0"),
                ]),
            ),
            RequestScenario(
                name="RESTORE: Date input restores an ISO date",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={**model_params, "field_path": "date_joined", "value": "2026-09-13"},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", type="date", value="2026-09-13"),
                ]),
            ),
            RequestScenario(
                name="LOOKUP: Is-null overrides a text field with a boolean editor",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={**model_params, "lookup_id": "is_null", "value": True},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", type="checkbox", checked=True),
                ]),
            ),
            RequestScenario(
                name="RESTORE: False leaves the boolean editor unchecked",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={**model_params, "lookup_id": "is_null", "value": False},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", type="checkbox", checked=False),
                ]),
            ),
            RequestScenario(
                name="NESTED: Related text field uses its terminal lookup editor",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={**model_params, "field_path": "country__name", "value": "Belgium"},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", type="text", value="Belgium"),
                ]),
            ),
            RequestScenario(
                name="REQUEST: Form-encoded POST is also supported",
                method="POST",
                user=self.admin_user,
                data={**model_params, "value": "David"},
                expected=ExpectedResult(response_validators=[
                    response_has_widget,
                    widget_has_input(name="value", value="David"),
                ]),
            ),
            RequestScenario(
                name="AUTH: User without model access is denied",
                method="POST",
                user=self.normal_user,
                content_type="application/json",
                data=model_params,
                expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="AUTH: Anonymous request redirects to login",
                method="POST",
                content_type="application/json",
                data=model_params,
                expected=ExpectedResult(status_code=302),
            ),
            RequestScenario(
                name="REQUEST: GET is rejected",
                user=self.admin_user,
                query_params=model_params,
                expected=ExpectedResult(status_code=405),
            ),
        ]
        for name, data in [
            ("Missing scope", {key: value for key, value in model_params.items() if key != "scope"}),
            ("Missing scope ID", {key: value for key, value in model_params.items() if key != "id"}),
            ("Missing field path", {key: value for key, value in model_params.items() if key != "field_path"}),
            ("Missing lookup", {key: value for key, value in model_params.items() if key != "lookup_id"}),
            ("Unknown field", {**model_params, "field_path": "missing_field"}),
            ("Unknown lookup", {**model_params, "lookup_id": "missing_lookup"}),
            ("Lookup unavailable for field", {**model_params, "lookup_id": "foreign_advanced"}),
            ("Nested lookup has no value editor", {**model_params, "field_path": "country", "lookup_id": "foreign_advanced"}),
            ("JSON body must be an object", []),
            ("Malformed JSON", '{"scope":'),
        ]:
            scenarios.append(RequestScenario(
                name=f"INVALID: {name}",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data=data,
                expected=ExpectedResult(status_code=400),
            ))
        country_ids = tuple(self.CountryModel.objects.order_by("pk").values_list("pk", flat=True)[:2])
        content_ids = tuple(self.get_content_type_for_model(model).pk for model in (self.CustomerModel, self.CountryModel))
        for model, relation, values in (
            (self.CustomerModel, "country", country_ids),
            (self.PlanetModel, "countries", country_ids),
            (DocumentTemplate, "content_types", content_ids),
        ):
            scenarios.append(RequestScenario(
                name=f"RELATION NOT IN: Reopen the multi-picker for {relation}",
                method="POST",
                user=self.admin_user,
                content_type="application/json",
                data={
                    **model_params,
                    "id": self.get_content_type_for_model(model).pk,
                    "field_path": relation,
                    "lookup_id": "not_in",
                    "value": list(values),
                },
                expected=ExpectedResult(response_validators=[
                    partial(relation_not_in_picker_matches, selected_ids=values),
                ]),
            ))
        scenarios.append(RequestScenario(
            name="RELATION NOT IN: Restore only the selected country the viewer can read",
            method="POST",
            user=self.normal_user,
            content_type="application/json",
            data={**model_params, "field_path": "country", "lookup_id": "not_in", "value": list(country_ids)},
            prepare=partial(self.attach_relation_view_token, readable_country_id=country_ids[0]),
            expected=ExpectedResult(response_validators=[
                partial(relation_not_in_picker_matches, selected_ids=country_ids[:1]),
            ]),
        ))
        return scenarios

    @skip("TODO: Grant model access but deny access to the requested field")
    def test_inaccessible_field_cannot_render_editor(self):
        """A direct request must not render an editor for a forbidden field."""

    @skip("TODO: Create a workspace dataview tile")
    def test_workspace_dataview_editor(self):
        """The tile-prefixed field uses its underlying application field's editor."""

    @skip("TODO: Create a Decimal analytics field without an application field")
    def test_workspace_analytics_editor(self):
        """The standalone Decimal form factory restores a decimal value."""

    @skip("TODO: Create an analytics field with a lookup lacking SQL support")
    def test_workspace_unsupported_lookup_is_rejected(self):
        """The editor rejects a lookup that cannot execute for the analytics field."""

    @skip("TODO: Define the structured-value restoration contract and widget fixture")
    def test_structured_value_restoration(self):
        """Objects and arrays restore without coercing their contents to strings."""

    def view_token(self) -> RequestToken:
        """Issue a test capability for one readable field on the dynamic customer model."""
        rule = AccessRule(
            row_permissions=[RowPolicyRuleContent(permissions=["view"], conditions=[])],
            field_permissions={"first_name": ["view"]},
        )
        return RequestToken(
            expiry=timezone.now() + timedelta(minutes=5),
            policies={self.CustomerModel: PolicyContent(global_permissions=["view"], access_rules=[rule])},
        )

    def attach_view_token(self, scenario: RequestScenario) -> None:
        """Carry the grant on the context header, including for JSON requests."""
        scenario.headers = {**(scenario.headers or {}), **self.request_context_headers(self.view_token(), self.normal_user)}

    def attach_relation_view_token(self, scenario: RequestScenario, *, readable_country_id: int) -> None:
        """Grant access to customer-country filtering and one of its possible values."""
        customer_rule = AccessRule(
            row_permissions=[RowPolicyRuleContent(permissions=["view"], conditions=[])],
            field_permissions={"country": ["view"]},
        )
        country_rule = AccessRule(
            row_permissions=[RowPolicyRuleContent(
                permissions=["view"],
                conditions=[FilterCondition(field_path="pk", lookup_id="equals", value=readable_country_id)],
            )],
            field_permissions={"name": ["view"]},
        )
        token = RequestToken(policies={
            self.CustomerModel: PolicyContent(global_permissions=["view"], access_rules=[customer_rule]),
            self.CountryModel: PolicyContent(global_permissions=["view"], access_rules=[country_rule]),
        })
        scenario.headers = {
            **(scenario.headers or {}), **self.request_context_headers(token, self.normal_user),
        }

    def test_filter_templates_render_clean_endpoints(self) -> None:
        """Leave filter URL construction independent of the current view's grant."""
        headers = self.request_context_headers(self.view_token(), self.normal_user)
        request = RequestFactory().get("/calendar/", headers=headers)
        request.user = self.normal_user
        request.session = self.client.session
        content_type = self.get_content_type_for_model(self.CustomerModel)
        preference = UserListViewPreference.objects.create(user=self.normal_user, content_type=content_type)
        context = {"request": request, "scope": "model", "id": content_type.pk, "filter_host": preference}
        for name in ("container", "rendered"):
            with self.subTest(template=name), patch("bloomerp.middleware.current_request", return_value=request):
                html = render_to_string(f"cotton/features/filters/{name}.html", context)
                urls = re.findall(r'data-[a-z-]+-url="([^"]+)"', html)
                self.assertTrue(urls)
                for url in urls:
                    self.assertFalse(REQUEST_TOKEN_QUERY_KEYS.intersection(parse_qs(urlsplit(unescape(url)).query)))
