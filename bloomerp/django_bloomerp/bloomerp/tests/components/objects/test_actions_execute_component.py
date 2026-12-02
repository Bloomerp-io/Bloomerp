import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files import File
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import FileResponse, HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from bloomerp.actions import (
    OBJECT_ACTION_REGISTRY,
    ObjectActionDefinition,
    component_action_factory,
    confirm_action_factory,
    download_action_factory,
    file_picker_action_factory,
)
from bloomerp.actions.builtins import modal_action_attrs
from bloomerp.actions.definition import ObjectActionContext, ObjectActionGroup
from bloomerp.actions.shortcuts import FormActionContext, form_action_factory
from bloomerp.models import FileNode
from bloomerp.models.definition import DetailViewSettings
from bloomerp.templatetags.bloomerp import render_object_action
from bloomerp.tests.base import (
    BloomerpComponentTestCase,
    ExpectedResult,
    RequestScenario,
)
from bloomerp.tests.views.communication.voip.admin_fixtures import (
    VoIPAdministrationFixtures,
)


class TestActionsExecuteComponent(
    VoIPAdministrationFixtures, BloomerpComponentTestCase
):
    """Tests function `actions_execute` from `bloomerp/components/objects/actions.py`."""

    view_name = "components_objects_actions"

    def get_test_scenarios(self) -> list[RequestScenario]:
        """Verify configured execution and direct file previews retain authorization."""
        file = FileNode.objects.create(
            content=SimpleUploadedFile("preview.png", b"image"), kind="FILE"
        )
        kwargs = {
            "content_type_id": ContentType.objects.get_for_model(FileNode).pk,
            "object_id": file.pk,
            "action_id": "view_file",
        }
        form_kwargs = {**kwargs, "action_id": "record-form"}
        confirm_kwargs = {**kwargs, "action_id": "confirm-file"}
        picker_kwargs = {**kwargs, "action_id": "pick-file"}
        download_kwargs = {**kwargs, "action_id": "download-file"}
        return [
            RequestScenario(
                name="Native download streams the attachment with its filename",
                user=self.admin_user, view_kwargs=download_kwargs, prepare=self.prepare_file_download,
                expected=ExpectedResult(response_validators=self.check_file_download),
            ),
            RequestScenario(
                name="Direct download rechecks action visibility",
                user=self.admin_user, view_kwargs=download_kwargs, prepare=self.prepare_file_download,
                headers={"X-Hide-Action": "true"}, expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="File picker handles a record upload and shows a success notice",
                method="POST", user=self.admin_user, view_kwargs=picker_kwargs,
                data={"file": SimpleUploadedFile("report.txt", b"record upload")},
                prepare=self.prepare_file_picker,
                expected=ExpectedResult(response_validators=self.check_file_picker_success),
            ),
            RequestScenario(
                name="File picker requires a file",
                method="POST", user=self.admin_user, view_kwargs=picker_kwargs,
                prepare=self.prepare_file_picker,
                expected=ExpectedResult(status_code=400, response_validators=self.check_file_picker_not_called),
            ),
            RequestScenario(
                name="Single-file picker rejects a multipart batch before running the handler",
                method="POST", user=self.admin_user, view_kwargs=picker_kwargs,
                data={"file": [SimpleUploadedFile("one.txt", b"one"), SimpleUploadedFile("two.txt", b"two")]},
                prepare=self.prepare_file_picker,
                expected=ExpectedResult(status_code=400, response_validators=self.check_file_picker_not_called),
            ),
            RequestScenario(
                name="Object confirmation returns the handler's custom response",
                method="POST", user=self.admin_user, view_kwargs=confirm_kwargs,
                prepare=self.prepare_file_confirmation,
                expected=ExpectedResult(status_code=202, response_validators=self.contains_text(str(file.pk))),
            ),
            RequestScenario(
                name="Direct confirmation POST rechecks visibility",
                method="POST", user=self.admin_user, view_kwargs=confirm_kwargs, headers={"X-Hide-Action": "true"},
                prepare=self.prepare_file_confirmation, expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="Object form GET opens a modal form that submits to its record route",
                user=self.admin_user,
                view_kwargs=form_kwargs,
                prepare=self.prepare_object_form_action,
                expected=ExpectedResult(response_validators=[
                    self.contains_text(f'hx-post="{reverse(self.view_name, kwargs=form_kwargs)}"'),
                    self.contains_text('value="Existing note"'),
                ]),
            ),
            RequestScenario(
                name="Object form POST closes the modal and refreshes the detail record",
                method="POST",
                user=self.admin_user,
                view_kwargs=form_kwargs,
                data={"note": "Updated note"},
                prepare=self.prepare_object_form_action,
                expected=ExpectedResult(status_code=204, response_validators=self.check_object_form_success),
            ),
            RequestScenario(
                name="Form actions advertise GET and POST",
                method="PUT",
                user=self.admin_user,
                view_kwargs=form_kwargs,
                prepare=self.prepare_object_form_action,
                expected=ExpectedResult(
                    status_code=405, response_validators=self.header_equals("Allow", "GET, POST"),
                ),
            ),
            RequestScenario(
                name="Queue VoIP sync with connection change policy",
                method="POST",
                user=self.normal_user,
                prepare=[self.prepare_voip_action, self.grant_connection_access],
                expected=ExpectedResult(response_validators=[self.verify_queued]),
            ),
            RequestScenario(
                name="Connection owner without change policy cannot sync",
                method="POST",
                user=self.normal_user,
                prepare=self.prepare_denied_action,
                expected=ExpectedResult(
                    status_code=404, response_validators=[self.verify_not_queued]
                ),
            ),
            RequestScenario(
                name="GET cannot synchronize carrier numbers",
                user=self.admin_user,
                prepare=self.prepare_voip_action,
                expected=ExpectedResult(
                    status_code=405, response_validators=[self.verify_not_queued]
                ),
            ),
            RequestScenario(
                name="View action loads the preview endpoint",
                view_name="components_preview_file",
                user=self.admin_user,
                view_kwargs={"file_id": file.pk},
                expected=ExpectedResult(response_validators=[self.contains_text("<img")]),
            ),
            RequestScenario(
                name="View action denies a user without file access",
                view_name="components_preview_file",
                user=self.normal_user,
                view_kwargs={"file_id": file.pk},
                expected=ExpectedResult(status_code=403),
            ),
            RequestScenario(
                name="GET executes an explicitly configured action inside a group",
                user=self.admin_user,
                view_kwargs=kwargs,
                prepare=self.prepare_get_action,
                expected=ExpectedResult(response_validators=[self.contains_text("<img")]),
            ),
            RequestScenario(
                name="GET object actions reject POST",
                method="POST",
                user=self.admin_user,
                view_kwargs=kwargs,
                prepare=self.prepare_get_action,
                expected=ExpectedResult(status_code=405, response_validators=[
                    self.header_equals("Allow", "GET"),
                ]),
            ),
            RequestScenario(
                name="An explicitly configured action cannot execute outside its model scope",
                user=self.admin_user,
                view_kwargs=kwargs,
                prepare=[self.prepare_get_action, self.scope_preview_to_user_model],
                expected=ExpectedResult(status_code=404),
            ),
        ]

    def prepare_file_download(self, scenario: RequestScenario) -> None:
        """Register a native download and check its link and preview component controls."""
        def can_download(context: ObjectActionContext) -> bool:
            """Let the denial scenario change visibility between rendering and execution."""
            return "X-Hide-Action" not in context.request.headers

        def preview_url(context: ObjectActionContext) -> str:
            """Resolve the file preview component for the source record."""
            return reverse("components_preview_file", kwargs={"file_id": context.object.pk})

        action = download_action_factory(
            "download-file", models=FileNode, handler=self.download_file,
            is_visible=can_download,
        )
        self.enterContext(patch.dict(OBJECT_ACTION_REGISTRY._registry, {action.id: action}))
        self.enterContext(patch.object(
            FileNode.bloomerp_config, "detail_view_settings", DetailViewSettings(actions=[action.id]),
        ))
        request = RequestFactory().get("/")
        request.user = self.admin_user
        file = FileNode.objects.get(pk=scenario.view_kwargs["object_id"])
        link = BeautifulSoup(render_object_action(action, file, request), "html.parser").find("a")
        self.assertEqual(link["href"], reverse(self.view_name, kwargs=scenario.view_kwargs))
        self.assertTrue(link.has_attr("download"))
        self.assertEqual(link["hx-boost"], "false")
        self.assertFalse(link.has_attr("hx-get"))
        for target in ("modal", "drawer"):
            preview = component_action_factory(
                "preview", target=target, size="lg", title="Preview file",
                url_resolver=preview_url,
            )
            button = BeautifulSoup(render_object_action(preview, file, request), "html.parser").button
            self.assertEqual(button["hx-get"], reverse("components_preview_file", kwargs={"file_id": file.pk}))
            self.assertEqual(button["hx-target"], f"#bloomerp-general-use-{target}-body")
            self.assertEqual(button[f"bloomerp-set-{target}-title-to"], "Preview file")
            self.assertEqual(button[f"bloomerp-set-{target}-size-to"], "lg")

    @staticmethod
    def download_file(context: ObjectActionContext) -> FileResponse:
        """Stream the authorized file with an explicit browser filename."""
        return FileResponse(context.object.content.open("rb"), filename="preview.png")

    def check_file_download(self, response: FileResponse) -> bool:
        """Check the attachment disposition and the actual streamed bytes."""
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="preview.png"')
        self.assertEqual(b"".join(response.streaming_content), b"image")
        return True

    def prepare_file_picker(self, scenario: RequestScenario) -> None:
        """Install the picker as an object action and verify the rendered upload control."""
        self.file_picker_object_id = str(scenario.view_kwargs["object_id"])
        self.file_picker_calls: list[tuple[str, str, bytes]] = []
        action = file_picker_action_factory(
            id="pick-file", action_type="object",
            handler=self.handle_file_picker, success_message="File received",
        )
        self.enterContext(patch.dict(OBJECT_ACTION_REGISTRY._registry, {action.id: action}))
        self.enterContext(patch.object(
            FileNode.bloomerp_config, "detail_view_settings", DetailViewSettings(actions=[action.id]),
        ))
        request = RequestFactory().get("/")
        request.user = self.admin_user
        markup = render_object_action(action, FileNode.objects.get(pk=self.file_picker_object_id), request)
        button = BeautifulSoup(markup, "html.parser").button
        self.assertEqual(button["hx-post"], reverse(self.view_name, kwargs=scenario.view_kwargs))
        self.assertEqual(button["hx-trigger"], "bloomerp:files-selected")
        self.assertEqual(button["hx-encoding"], "multipart/form-data")
        self.assertEqual(button["hx-target"], "#main-content")
        self.assertEqual(button.get_text(strip=True), "Choose file")

    def handle_file_picker(self, context: ObjectActionContext, file: File) -> None:
        """Capture the authorized record and uploaded bytes supplied to the handler."""
        self.file_picker_calls.append((str(context.object.pk), file.name, file.read()))

    def check_file_picker_success(self, response: HttpResponse) -> bool:
        """Check that the receipt appears without replacing the main panel."""
        self.assertEqual(self.file_picker_calls, [(self.file_picker_object_id, "report.txt", b"record upload")])
        self.assertEqual(response["HX-Retarget"], "#object-actions-target")
        return self.contains_text('data-message-text="File received"')(response)

    def check_file_picker_not_called(self, _response: HttpResponse) -> bool:
        """Confirm an invalid upload never reaches the handler."""
        return self.file_picker_calls == []

    def prepare_file_confirmation(self, _scenario: RequestScenario) -> None:
        """Register a file confirmation whose handler owns the HTTP response."""
        action = confirm_action_factory(
            id="confirm-file", action_type="object", models=FileNode, label="Confirm file",
            on_confirm=lambda context: HttpResponse(str(context.object.pk), status=202),
            is_visible=lambda context: "X-Hide-Action" not in context.request.headers,
        )
        self.enterContext(patch.dict(OBJECT_ACTION_REGISTRY._registry, {action.id: action}))
        self.enterContext(patch.object(
            FileNode.bloomerp_config, "detail_view_settings", DetailViewSettings(actions=[action.id]),
        ))

    def prepare_object_form_action(self, scenario: RequestScenario) -> None:
        """Register a model-scoped modal form action on the example file."""
        self.form_object_id = str(scenario.view_kwargs["object_id"])
        action = form_action_factory(
            id="record-form",
            action_type="object",
            form_factory=self.make_object_action_form,
            handler=self.handle_object_action_form,
            models=FileNode,
            label="Review file",
        )
        self.enterContext(patch.dict(OBJECT_ACTION_REGISTRY._registry, {action.id: action}))
        self.enterContext(patch.object(
            FileNode.bloomerp_config, "detail_view_settings", DetailViewSettings(actions=[action.id]),
        ))
        request = RequestFactory().get("/")
        request.user = self.admin_user
        markup = render_object_action(action, FileNode.objects.get(pk=self.form_object_id), request)
        self.assertIn('hx-animation="skeleton"', markup)
        self.assertIn('hx-target="#bloomerp-general-use-modal-body"', markup)

    @staticmethod
    def make_object_action_form(_context: FormActionContext) -> forms.Form:
        """Supply an initialized form instance to exercise contextual form binding."""
        form = forms.Form(initial={"note": "Existing note"})
        form.fields["note"] = forms.CharField()
        return form

    def handle_object_action_form(self, form: forms.Form, context: FormActionContext) -> None:
        """Capture the validated note and the authorized record received by the handler."""
        assert isinstance(context, ObjectActionContext)
        self.form_submission = (form.cleaned_data["note"], str(context.object.pk))

    def check_object_form_success(self, response: HttpResponse) -> bool:
        """Require a modal close and a record-specific refresh event."""
        self.assertEqual(self.form_submission, ("Updated note", self.form_object_id))
        self.assertEqual(json.loads(response["HX-Trigger"]), {
            "bloomerp:close-modal": {"modalId": "bloomerp-general-use-modal", "result": "saved"},
            "bloomerp:dataview-record-refresh": {
                "contentTypeId": ContentType.objects.get_for_model(FileNode).pk,
                "objectId": self.form_object_id,
                "detailOnly": True,
            },
        })
        return True

    def scope_preview_to_user_model(self, _scenario: RequestScenario) -> None:
        """Place a FileNode action in the layout while declaring a different allowed model."""
        preview = OBJECT_ACTION_REGISTRY.get("view_file")
        scoped_preview = preview.model_copy(update={"models": get_user_model()})
        self.enterContext(patch.dict(OBJECT_ACTION_REGISTRY._registry, {"view_file": scoped_preview}))

    def prepare_get_action(self, scenario: RequestScenario) -> None:
        """Install an executable GET action under a nested dropdown."""
        settings = DetailViewSettings(actions=[
            ObjectActionGroup(id="more", actions=[ObjectActionGroup(id="previews", actions=["view_file"])]),
        ])
        self.enterContext(patch.object(FileNode.bloomerp_config, "detail_view_settings", settings))

    @staticmethod
    def empty_action(context: ObjectActionContext) -> HttpResponse | None:
        """Supply a harmless callable for inspecting action button rendering."""
        return None

    def test_action_button_target_and_attributes(self) -> None:
        """
        Use case: An action specifies a response target and additional button attributes.
        Expected result: Rendering preserves the default and safely emits overrides.
        """
        # 1. Render an ordinary action with its existing default target.
        request = RequestFactory().get("/")
        request.user = self.admin_user
        object = self.create_customer("Action", "Target", 30)
        action = ObjectActionDefinition(
            id="example", label="Example", method="POST", execute=self.empty_action
        )
        self.assertEqual(action.method, "POST")
        self.assertIn('hx-post="', render_object_action(action, object, request))
        self.assertIn(
            'hx-target="#object-actions-target"',
            render_object_action(action, object, request),
        )
        # 2. Custom attributes are escaped and the explicit target is rendered.
        action.get_button_attrs = lambda context: {
            "hx-target": "#drawer-body",
            "bloomerp-open-drawer": "drawer",
            "title": 'A "quoted" title',
        }
        markup = render_object_action(action, object, request)
        self.assertIn('hx-target="#drawer-body"', markup)
        self.assertIn('bloomerp-open-drawer="drawer"', markup)
        self.assertIn('title="A &quot;quoted&quot; title"', markup)
        action.method = "GET"
        markup = render_object_action(action, object, request)
        self.assertIn('hx-get="', markup)
        self.assertNotIn('hx-post="', markup)
        self.assertNotIn("csrfmiddlewaretoken", markup)
        # 3. The file action uses the preview component directly.
        preview = OBJECT_ACTION_REGISTRY.get("view_file")
        file = FileNode.objects.create(
            content=SimpleUploadedFile("preview.png", b"image"), kind="FILE",
        )
        markup = render_object_action(preview, file, request)
        url = reverse("components_objects_actions", kwargs={
            "content_type_id": ContentType.objects.get_for_model(FileNode).pk,
            "object_id": file.pk, "action_id": "view_file",
        })
        self.assertIn(f'hx-get="{url}"', markup)
        self.assertIn('hx-target="#bloomerp-general-use-drawer-body"', markup)
        self.assertIn('hx-push-url="false"', markup)
        self.assertIn('bloomerp-open-drawer="bloomerp-general-use-drawer"', markup)
        self.assertIn('bloomerp-set-drawer-title-to="File preview"', markup)
        self.assertIn('bloomerp-set-drawer-size-to="xl"', markup)

    @staticmethod
    def review_query_params(context: ObjectActionContext) -> dict[str, str]:
        """Pass the record ID and override the destination's review mode."""
        return {"record": str(context.object.pk), "mode": "full"}

    def test_modal_and_icon_only_buttons_render_in_dropdown(self) -> None:
        """Render a secondary group trigger and honor button attributes inside the menu."""
        request = RequestFactory().get("/")
        request.user = self.admin_user
        obj = self.create_customer("Grouped", "Action", 30)
        action = ObjectActionDefinition(
            id="review", icon="fa fa-eye",
            get_query_params=self.review_query_params,
            get_button_attrs=lambda context: {
                **modal_action_attrs("/review/?mode=compact&source=detail#summary", "Review", size="xl"),
                "aria-label": "Review record", "hx-target": "#custom-modal-body",
            },
        )
        self.enterContext(patch.dict(OBJECT_ACTION_REGISTRY._registry, {action.id: action}))
        html = render_object_action(ObjectActionGroup(id="more", actions=[action.id]), obj, request)
        trigger = BeautifulSoup(html, "html.parser").select_one('button[aria-label="More actions"]')
        self.assertIsNotNone(trigger)
        self.assertIn("btn-secondary", trigger.get("class", []))
        self.assertIn('aria-label="Review record"', html)
        self.assertIn('role="menuitem"', html)
        button = BeautifulSoup(html, "html.parser").select_one('[role="menuitem"]')
        url = urlsplit(button["hx-get"])
        self.assertEqual(url.path, "/review/")
        self.assertEqual(url.fragment, "summary")
        self.assertEqual(parse_qs(url.query), {"mode": ["full"], "record": [str(obj.pk)], "source": ["detail"]})
        self.assertIn('hx-target="#custom-modal-body"', html)
        self.assertIn('bloomerp-open-modal="bloomerp-general-use-modal"', html)
        self.assertIn('bloomerp-set-modal-title-to="Review"', html)
        self.assertIn('bloomerp-set-modal-size-to="xl"', html)

    def prepare_voip_action(self, scenario: RequestScenario) -> None:
        """Use the real generic action endpoint with a deterministic async dispatcher."""
        self.prepare_account(scenario)
        scenario.view_kwargs = {
            "content_type_id": ContentType.objects.get_for_model(self.connection).pk,
            "object_id": self.connection.pk,
            "action_id": "synchronize_numbers",
        }
        self.dispatch_job = self.enterContext(
            patch(
                "bloomerp.communication.builtins.voip.actions.run_async_or_sync",
                return_value=(True, None),
            )
        )

    def prepare_denied_action(self, scenario: RequestScenario) -> None:
        """Make an unprivileged user the creator to test the new permission contract."""
        self.prepare_voip_action(scenario)
        self.connection.created_by = self.normal_user
        self.connection.save()

    def verify_queued(self, response: HttpResponse) -> bool:
        """Verify only serializable identifiers cross the async boundary."""
        from bloomerp.communication.builtins.voip.actions import (
            synchronize_connection_job,
        )

        self.dispatch_job.assert_called_once_with(
            synchronize_connection_job, self.connection.pk, self.normal_user.pk
        )
        return "queued" in response.content.decode()

    def verify_not_queued(self, response: HttpResponse) -> bool:
        """Ensure denied actions never dispatch carrier work."""
        self.dispatch_job.assert_not_called()
        return True
