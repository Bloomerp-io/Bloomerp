from abc import ABC, abstractmethod
from functools import cached_property
from typing import Any, Type

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404

from bloomerp.form_fields.files_relation_field import FilesCleanedData
from bloomerp.form_fields.one_to_many_field import (
    ROW_ID_KEY,
    ROW_INSERT_KEY,
    OneToManyField,
)
from bloomerp.forms.model_form import (
    BloomerpModelForm,
    bloomerp_modelform_factory,
    get_model_form_application_fields,
)
from bloomerp.models.application_field import ApplicationField
from bloomerp.models.definition import FieldLayout
from bloomerp.models.users.user_object_layout_preference import (
    UserObjectLayoutPreference,
)
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.services.activity_log_services import ActivityLogManager
from bloomerp.services.crud_reference_services import prepare_reference_submission
from bloomerp.services.object_reference_services import Reference, reconcile_references
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.services.sectioned_layout_services import create_default_layout
from bloomerp.tokens import (
    REQUEST_TOKEN_QUERY_KEYS,
    DetailViewToken,
    get_detail_token,
)
from bloomerp.views.mixins.application_field_layout_form_mixin import (
    ApplicationFieldLayoutFormMixin,
)
from bloomerp.views.mixins.layout_mixin import ChangeContext, LayoutBinding


class LayoutModelFormMixin(ApplicationFieldLayoutFormMixin, ABC):
    """Render and save an object through its configured model layout.

    Bloomerp's standard create and detail overview views already use this
    mixin. A custom implementation supplies its model, layout mode, and view
    and change permission names.
    """

    template_name = "mixins/bloomerp_layout_form_mixin.html"
    ts_container_component = "object-crud-view-container"
    ts_item_component = "detail-view-value"

    model: Type[models.Model]

    @abstractmethod
    def get_view_permission_str(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def get_change_permission_str(self) -> str:
        raise NotImplementedError

    def get_layout_binding(self) -> LayoutBinding:
        """Bind the token layout or the viewer's usual model layout to this form."""
        target_content_type = ContentType.objects.get_for_model(self.model)
        scope = {"content_type_id": target_content_type.pk}
        manager = PreferenceManager(self.get_user())
        token = self.field_layout_override
        if token is None:
            owner = manager.get_or_create_selected(UserObjectLayoutPreference, scope)
        elif token.field_layout is not None:
            layout = create_default_layout(self.model, layout=token.field_layout)
            owner = UserObjectLayoutPreference(
                user=self.get_user(), content_type=target_content_type,
                name=token.field_layout.name, layout=layout.model_dump(),
            )
        else:
            available = manager.get_available(UserObjectLayoutPreference, scope)
            owner = get_object_or_404(
                available,
                models.Q(pk=token.preference_id) | models.Q(source_object_id=token.preference_id),
            ).effective_preference
        return LayoutBinding(
            owner=owner,
            target_content_type=target_content_type,
            layout_mode=self.layout_mode,
        )

    def get_layout(self) -> FieldLayout:
        """Render surviving model fields without overwriting stale saved layouts.

        Field metadata may have been deleted or recreated since a preference
        was saved. Resolve against this model before form/widget rendering;
        the existing permission checks still decide which fields are usable.
        """
        cached_layout = getattr(self, "_resolved_model_layout", None)
        if cached_layout is not None:
            return cached_layout

        layout = super().get_layout().model_copy(deep=True)
        available_fields = list(
            ApplicationField.objects.filter(content_type=self.layout_content_type)
        )
        available_ids = {str(field.pk) for field in available_fields}
        had_items = any(row.items for row in self.layout_binding.layout.rows)
        for row in layout.rows:
            row.items = [item for item in row.items if str(item.id) in available_ids]

        if self.field_layout_override is None and had_items and not any(row.items for row in layout.rows):
            layout = create_default_layout(self.model, application_fields=available_fields)

        self._resolved_model_layout = layout
        return layout

    def get_can_change(self) -> bool:
        """Allow layout editing for manageable preferences when the view opts in."""
        token = self.field_layout_override
        if token is not None and not token.allow_layout_edit:
            return False
        return PreferenceManager(self.get_user()).can_manage(self.get_layout_object())

    def get_change_context(self) -> ChangeContext | None:
        """Omit layout mutation links when a token pins a read-only layout."""
        if self.field_layout_override is not None and not self.get_can_change():
            return None
        return super().get_change_context()

    def get_can_manage_attachments(self) -> bool:
        """Allow attachments for record creators or users who may change this record."""
        manager = UserPolicyManager(self.get_user())
        if self.is_create_layout():
            return manager.has_global_permission(self.model, BloomerpPermission.ADD)
        return manager.has_access_to_object(
            self.get_form_instance(), BloomerpPermission.CHANGE
        )

    def get_layout_container_extra_attrs(self) -> dict[str, object]:
        attrs = super().get_layout_container_extra_attrs()
        if self.layout_mode == "detail":
            attrs["data-object-id"] = self.get_form_instance().pk
        return attrs

    def is_create_layout(self) -> bool:
        return self.layout_mode == "create"

    def get_permission_object(self) -> models.Model | None:
        if self.is_create_layout():
            return None
        return self.get_form_instance()

    def get_form_hx_target(self) -> str:
        """Keep saves inside the detail content that originally loaded the form."""
        if self.is_create_layout():
            return "#main-content"

        htmx_target = getattr(getattr(self.request, "htmx", None), "target", None)
        if (htmx_target or "").startswith("drawer-detail-"):
            return "#" + htmx_target.replace("drawer-detail-pane-", "drawer-detail-content-", 1)
        if htmx_target == "data-table-detail-pane":
            return "#split-view-detail-content"
        if htmx_target == "split-view-detail-content":
            return "#split-view-detail-content"

        return "#detail-view-content"

    def get_form_hx_push_url(self) -> bool:
        return self.is_create_layout()

    def get_full_form_url(self) -> str | None:
        return None

    def get_hidden_initial_fields(self) -> list[tuple[str, str]]:
        """Carry create defaults that have no visible form control."""
        if not self.is_create_layout():
            return []

        form = self.get_form()
        layout_field_names = {
            self.resolve_form_key(item)
            for row in self.get_layout().rows
            for item in row.items
        }
        one_to_many_columns: dict[str, set[str]] = {}
        for field_name in layout_field_names:
            form_field = form.fields.get(field_name)
            get_columns = (
                getattr(form_field.widget, "get_columns", None)
                if form_field
                else None
            )
            if not callable(get_columns):
                continue
            one_to_many_columns[field_name] = {
                column.field for column in get_columns()
            }

        submitted_data = (
            self.request.POST
            if self.request.method.upper() == "POST"
            else self.request.GET
        )
        return [
            (field_name, value)
            for field_name, value in submitted_data.items()
            if field_name not in REQUEST_TOKEN_QUERY_KEYS and not self._is_rendered_initial_field(
                field_name,
                layout_field_names,
                one_to_many_columns,
            )
        ]

    @staticmethod
    def _is_rendered_initial_field(
        field_name: str,
        layout_field_names: set[str],
        one_to_many_columns: dict[str, set[str]],
    ) -> bool:
        """Return whether a query value already has a rendered form control."""
        if field_name in layout_field_names:
            return True

        for parent_name, column_names in one_to_many_columns.items():
            prefix = f"{parent_name}__"
            if not field_name.startswith(prefix):
                continue
            nested_parts = field_name[len(prefix):].split("__", 1)
            return len(nested_parts) == 2 and (
                nested_parts[1] in {ROW_ID_KEY, ROW_INSERT_KEY} or nested_parts[1] in column_names
            )

        return False

    def get_form_application_fields(self) -> models.QuerySet[ApplicationField]:
        """Return the application fields represented by the model form."""
        cached_fields = getattr(self, "_form_application_fields", None)
        if cached_fields is not None:
            return cached_fields
        if self.is_create_layout():
            fields = ApplicationField.get_for_model(self.model)
            if self.apply_permissions:
                accessible_fields = self.get_accessible_application_fields(
                    self.get_change_permission_str(),
                )
                fields = fields.filter(pk__in=accessible_fields.values("pk"))
            self._form_application_fields = get_model_form_application_fields(
                self.model,
                fields,
            )
            return self._form_application_fields
        if not self.is_create_layout():
            fields = self.get_application_fields()
            if self.apply_permissions:
                accessible_fields = self.get_accessible_application_fields(
                    self.get_view_permission_str(),
                )
                fields = fields.filter(pk__in=accessible_fields.values("pk"))
            self._form_application_fields = get_model_form_application_fields(
                self.model,
                fields,
            )
            return self._form_application_fields
        return super().get_form_application_fields()

    def get_create_access_errors(self) -> list[str]:
        if not self.is_create_layout():
            return []

        permitted_names = set(
            self.get_form_application_fields().values_list("field", flat=True)
        )
        missing_required_fields = []
        for model_field in self.model._meta.concrete_fields:
            if (
                getattr(model_field, "auto_created", False)
                or not getattr(model_field, "editable", True)
                or getattr(model_field, "null", False)
                or getattr(model_field, "blank", False)
                or getattr(model_field, "auto_now", False)
                or getattr(model_field, "auto_now_add", False)
                or model_field.has_default()
            ):
                continue
            application_field = ApplicationField.get_by_field(
                self.model,
                model_field.name,
            )
            if application_field is not None and model_field.name not in permitted_names:
                missing_required_fields.append(application_field)

        errors = []
        if missing_required_fields:
            field_titles = ", ".join(
                sorted(field.title for field in missing_required_fields)
            )
            errors.append(
                "You do not have permission to create this object because you do "
                f"not have access to the required fields: {field_titles}."
            )

        manager = UserPolicyManager(self.get_user())
        if not manager.has_row_level_access(
            self.model,
            self.get_change_permission_str(),
        ):
            errors.append(
                "You do not have permission to create this object because no "
                "create row policy applies to you."
            )
        return errors

    def get_form_instance(self) -> models.Model:
        if getattr(self, "object", None) is None:
            self.object = self.model() if self.is_create_layout() else self.get_object()
        return self.object

    def get_form(self) -> BloomerpModelForm:
        """Bind the layout form to submitted model fields."""
        cached_form = getattr(self, "_layout_form", None)
        if cached_form is not None:
            return cached_form

        application_fields = list(self.get_form_application_fields())
        avatar_field = ApplicationField.get_by_field(self.model, "avatar")
        if avatar_field is not None and avatar_field not in application_fields:
            model_field = self.model._meta.get_field("avatar")
            if isinstance(model_field, models.ImageField) and (
                not self.apply_permissions
                or avatar_field.pk in self.get_accessible_application_field_ids(self.get_change_permission_str())
            ):
                application_fields.append(avatar_field)
        form_class = bloomerp_modelform_factory(
            self.model,
            [field.field for field in application_fields],
        )
        is_post = (
            self.request.method.upper() == "POST"
            and not getattr(self, "_render_saved_form", False)
        )
        instance = self.get_form_instance()
        initial = super().get_initial()
        if self.is_create_layout():
            initial = form_class.prepare_initial_data(
                initial,
                self.request.GET,
                application_fields,
            )
        form_data = None
        if is_post:
            form_data = form_class.prepare_bound_data(
                self.request.POST,
                self.request.FILES,
                instance,
                partial=not self.is_create_layout(),
            )
        form = form_class(
            data=form_data,
            files=self.request.FILES if is_post else None,
            instance=instance,
            initial=initial,
        )

        for application_field in application_fields:
            form.fields[application_field.field].widget.attrs["data-application-field-id"] = application_field.pk

        if self.apply_permissions:
            change_permission = self.get_change_permission_str()
            changeable_field_ids = self.get_accessible_application_field_ids(
                change_permission
            )
            fields_by_name = {field.field: field for field in application_fields}
            for field_name, form_field in form.fields.items():
                application_field = fields_by_name.get(field_name)
                if application_field is not None:
                    form_field.disabled = (
                        form_field.disabled
                        or application_field.pk not in changeable_field_ids
                    )
        self.apply_layout_widget_config(form)
        for form_field in form.fields.values():
            if isinstance(form_field, OneToManyField) and not form_field.disabled:
                form_field.enable_existing_insertion(self.get_user())
        self._layout_form = form
        return form

    def get_submitted_application_field_names(self) -> set[str]:
        """Return parent layout field names represented in POST or FILES."""
        submitted_names: set[str] = set()
        for submitted_data in (self.request.POST, self.request.FILES):
            for key in submitted_data.keys():
                if key == "csrfmiddlewaretoken":
                    continue
                submitted_names.add(key.split("__", 1)[0])
        return submitted_names

    def get_denied_submitted_fields(self) -> list[str]:
        change_permission = self.get_change_permission_str()
        changeable_field_ids = self.get_accessible_application_field_ids(
            change_permission
        )
        application_fields = {
            field.field: field
            for field in ApplicationField.get_for_model(self.model).filter(
                field__in=self.get_submitted_application_field_names(),
            )
        }
        return sorted(
            field_name
            for field_name, application_field in application_fields.items()
            if application_field.pk not in changeable_field_ids
        )

    def validate_form_permissions(self, form: BloomerpModelForm) -> bool:
        """Check whether the user can submit the form's fields and record values."""
        if not self.apply_permissions:
            return True

        for error in self.get_create_access_errors():
            form.add_error(None, error)

        denied_fields = self.get_denied_submitted_fields()
        if denied_fields:
            form.add_error(
                None,
                f"Permission denied for fields: {', '.join(denied_fields)}",
            )

        manager = UserPolicyManager(self.get_user())
        instance = self.get_form_instance()
        change_permission = self.get_change_permission_str()

        # Check row level access
        if manager.has_row_level_access(self.model, change_permission):
            if self.is_create_layout() and instance._state.adding:
                # Use the same server-owned values that pre-save will apply.
                ActivityLogManager(instance, self.request).set_user_stamp()
            if not manager.candidate_matches_row_policies(
                instance,
                change_permission,
            ):
                form.add_error(
                    None,
                    "You do not have permission to create an object with these values.",
                )

        # Check object level access
        elif not manager.has_access_to_object(instance, change_permission):
            form.add_error(None, "You do not have permission to edit this object.")


        # Check one-to-many field access
        for _, o2m_data in form.get_cleaned_o2m_data().items():
            for instance in o2m_data:
                if instance.changed or instance.created:
                    permission = BloomerpPermission.CHANGE if instance.changed else BloomerpPermission.ADD
                    
                    if not manager.candidate_matches_row_policies(
                        candidate=instance.object,
                        permissions=permission,
                    ):
                        form.add_error(
                            None,
                            f"You do not have permission to {permission.value.name.lower()} '{instance.object}'.",
                        )
                if instance.deleted:
                    if not manager.has_access_to_object(
                        instance.object,
                        BloomerpPermission.DELETE,
                    ):
                        form.add_error(
                            None,
                            f"You do not have permission to {BloomerpPermission.DELETE.value.name.lower()} '{instance.object}'.",
                        )

        return not form.errors

    def form_valid(self, form: BloomerpModelForm) -> HttpResponse:
        """Save the object and its validated CRUD reference payload in one transaction."""
        operation = "add" if form.instance._state.adding else "change"
        try:
            with transaction.atomic():
                self.object = form.save()
                submission = getattr(self, "_reference_submission", None)
                if submission is not None:
                    manual = submission.manual
                    uploads = form.cleaned_data.get("files")
                    if manual is not None and isinstance(uploads, FilesCleanedData):
                        manual = [
                            *manual,
                            *(Reference("file", identity) for identity in uploads.saved_file_ids),
                        ]
                    reconcile_references(
                        self.object, submission.fields, manual, self.request,
                        source_operation=operation,
                    )
        except ValidationError as exc:
            for message in exc.messages:
                form.add_error(None, message)
            return self.form_invalid(form)
        self.object.refresh_from_db()
        self._layout_form = None
        self._render_saved_form = True
        return self.get_success_response(form)

    def form_invalid(self, form: BloomerpModelForm):
        self._layout_form = form
        return self.render_to_response(self.get_context_data())

    def get_success_response(self, form: BloomerpModelForm):
        return super().form_valid(form)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Validate model fields and the independent CRUD reference payload before saving."""
        self.object = self.get_form_instance()
        form = self.get_form()
        valid = form.is_valid()
        self._reference_submission = None
        try:
            self._reference_submission = prepare_reference_submission(
                request, form.instance,
                {name for name, field in form.fields.items() if not field.disabled},
            )
        except ValidationError as error:
            form.add_error(None, error)
        if valid and not form.errors and self.validate_form_permissions(form):
            return self.form_valid(form)
        return self.form_invalid(form)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Supply layout and visible reference state for the current CRUD form."""
        context = super().get_context_data(**kwargs)
        context["layout_preference_object"] = self.get_layout_object()
        context["content_type_id"] = self.layout_content_type.pk
        context["model_name"] = self.model._meta.verbose_name
        context["model_key"] = self.model._meta.model_name
        context["can_manage_attachments"] = self.get_can_manage_attachments()
        if self.request.method.upper() != "POST":
            context["layout_non_field_errors"] = [
                *context.get("layout_non_field_errors", []),
                *self.get_create_access_errors(),
            ]
        from bloomerp.services.object_reference_services import (
            manual_reference_state,
            object_reference_state,
        )
        context["object_reference_state"] = object_reference_state(self.request, self.get_form_instance())
        form = getattr(self, "_layout_form", None)
        context["attachment_avatar_hidden"] = bool(
            form is not None and "avatar" in form.fields and not form.fields["avatar"].disabled
            and not self.get_application_fields().filter(field="avatar").exists()
        )
        submission = getattr(self, "_reference_submission", None)
        if form is not None and form.is_bound and submission is not None and submission.manual is not None:
            inline_state = [entry for entry in context["object_reference_state"] if entry.get("field_id")]
            context["object_reference_state"] = inline_state + manual_reference_state(self.request, self.get_form_instance(), submission.manual)
        context["layout_is_create"] = self.is_create_layout()
        context["layout_mode"] = self.layout_mode
        context["form_hx_target"] = self.get_form_hx_target()
        context["form_hx_push_url"] = self.get_form_hx_push_url()
        context["full_form_url"] = self.get_full_form_url()
        context["show_layout_preferences"] = self.field_layout_override is None
        context["create_next_url"] = self.request.path if self.detail_view_token is None else self.request.get_full_path()
        context["hidden_initial_fields"] = self.get_hidden_initial_fields()
        return context

    @cached_property
    def detail_view_token(self) -> DetailViewToken | None:
        """Resolve the detail view token once for this view's lifetime."""
        return self.get_detail_view_token()

    @property
    def field_layout_override(self) -> DetailViewToken | None:
        """Return the token when it pins an inline or saved field layout."""
        token = self.detail_view_token
        return token if token is not None and token.has_layout_override else None

    def get_detail_view_token(self) -> DetailViewToken | None:
        """Verify the request token or let a custom form supply its own."""
        return get_detail_token(self.request, self.model, create=self.is_create_layout())
