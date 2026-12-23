from django.http import HttpResponse
from django.test import override_settings

from bloomerp.config.definition import (
    BloomerpAuthSettings,
    BloomerpConfig,
    InteractiveAuthSettings,
)
from bloomerp.tests.base import (
    BaseBloomerpTestCaseWithModels,
    ExpectedResult,
    RequestScenario,
)
from bloomerp.tests.base.request_test_case_mixin import RequestTestCaseMixin


class TestBrowserLoginView(RequestTestCaseMixin, BaseBloomerpTestCaseWithModels):
    view_name = "login"

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Check authentication errors and the configurable login identifier."""
        return [
            RequestScenario(
                name="Invalid credentials use the shared danger alert",
                method="POST",
                data={"username": "unknown-login", "password": "invalid"},
                expected=ExpectedResult(status_code=200, response_validators=self.check_error_alert),
            ),
            RequestScenario(
                name="Email can be configured as browser login identifier",
                description=(
                    "UC: Interactive authentication uses email as its login identifier.\n"
                    "Expected Result: Posting the user's email signs them into the browser session."
                ),
                method="POST",
                data={"username": "johndoe@example.com", "password": "testpass123"},
                prepare=self.enable_email_login,
                cleanup=self.disable_settings_override,
                expected=ExpectedResult(
                    status_code=302,
                    response_validators=self.check_login_session,
                ),
            )
        ]

    def check_login_session(self, _response: HttpResponse) -> bool:
        """Verify that the authenticated session belongs to the expected user."""
        return self.client.session.get("_auth_user_id") == str(self.normal_user.pk)

    def check_error_alert(self, response: HttpResponse) -> bool:
        """Ensure the login error has one accessible container without a nested color override."""
        self.assertContains(response, 'class="alert alert-danger mb-4" role="alert"', count=1)
        self.assertNotContains(response, "border-red-400 rounded-b bg-red-100")
        return True

    def enable_email_login(self, _scenario):
        self.settings_override = override_settings(
            BLOOMERP_CONFIG=BloomerpConfig(
                auto_generate_api_endpoints=True,
                auth=BloomerpAuthSettings(
                    interactive=InteractiveAuthSettings(login_identifier="email")
                ),
            )
        )
        self.settings_override.enable()

    def disable_settings_override(self, _scenario):
        self.settings_override.disable()
