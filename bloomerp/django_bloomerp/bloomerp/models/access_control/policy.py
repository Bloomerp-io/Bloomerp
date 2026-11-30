from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from pydantic import ValidationError as SchemaValidationError

from bloomerp.actions import DATAVIEW_ACTION_REGISTRY, form_action_factory
from bloomerp.actions.registry import DEFAULT_DATAVIEW_ACTION_LAYOUT
from bloomerp.actions.shortcuts import FormActionContext
from bloomerp.dataviews.table.config import TableDataView
from bloomerp.field_types.utils.form_field_factories import form
from bloomerp.field_types.utils.widget_factories import widget
from bloomerp.form_fields.policy_content import PolicyContentField
from bloomerp.models.definition import (
    BloomerpModelConfig,
    DetailViewSettings,
    FieldLayout,
    FieldSettings,
    LayoutItem,
    LayoutRow,
    ModelViewSettings,
)
from bloomerp.models.mixins import TimestampModelMixin, absolute_url_model_mixin
from bloomerp.models.mixins.user_stamp_model_mixin import UserStampModelMixin
from bloomerp.models.users.user import AbstractBloomerpUser
from bloomerp.permissions.definition import (
    AccessRule,
    BloomerpPermission,
    PermissionScope,
    PolicyContent,
    RowPolicyRuleContent,
)
from bloomerp.widgets.foreign_field_widget import ForeignFieldWidget
from bloomerp.widgets.policy_content_widget import PolicyContentWidget

class Policy(
    TimestampModelMixin,
    UserStampModelMixin,
    absolute_url_model_mixin.AbsoluteUrlModelMixin,
    models.Model):
    """
    Assigns model, row and field grants to users and groups.
    """
    class Meta:
        db_table = "bloomerp_access_control_policy"
        verbose_name = _("Access Control Policy")
        verbose_name_plural = _("Access Control Policies")
    
    bloomerp_config = BloomerpModelConfig(
        field_settings=[
            FieldSettings(
                field="content",
                form_factory=form(PolicyContentField),
                widget_factory=widget(PolicyContentWidget),
            ),
        ],
        model_view_settings=ModelViewSettings(
            dataview_actions=["create-all-access-policy", *DEFAULT_DATAVIEW_ACTION_LAYOUT],
            default_dataviews=[
                TableDataView(
                    name=gettext_noop("Access control policies"),
                    display_fields=["name", "content_type", "datetime_updated"],
                    sort_field="name",
                )
            ]
        ),
        detail_view_settings=DetailViewSettings(
            layouts=[FieldLayout(
                rows=[
                LayoutRow(
                    title=gettext_noop("Policy Details"),
                    columns=4,
                    items=[
                        LayoutItem(id="name", colspan=2),
                        LayoutItem(id="users", colspan=1),
                        LayoutItem(id="groups", colspan=1),
                        LayoutItem(id="description", colspan=4),
                    ],
                ),
                LayoutRow(
                    title=gettext_noop("Policy Scope"),
                    columns=4,
                    items=[
                        LayoutItem(id="content_type", colspan=4),
                        LayoutItem(id="content", colspan=4),
                    ],
                ),
                LayoutRow(
                    title=gettext_noop("Statistics"),
                    columns=4,
                    items=[
                        LayoutItem(id="number_of_users", colspan=2),
                    ],
                ),
                ]
            )],
        )
    )


    name = models.CharField(
            max_length=255,
            help_text=_("The name of the access control policy."),
        verbose_name=_("Name"),
        )

    description = models.TextField(
        blank=True,
        help_text=_("A description of the access control policy."),
        verbose_name=_("Description"),
    )

    system_created = models.BooleanField(default=False, editable=False)
    default_policy_key = models.CharField(
        max_length=512, unique=True, null=True, blank=True, editable=False,
    )
    default_policy_hash = models.CharField(
        max_length=64, blank=True, default="", editable=False,
    )
    

    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        verbose_name=_("Content type"),
        help_text=_("The model whose access this policy grants."),
    )

    content = models.JSONField(
        default=dict,
        verbose_name=_("Policy content"),
        help_text=_("Model permissions and the row and field grants for this policy."),
    )

    users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name='access_control_policies',
        blank=True,
        help_text=_("Users assigned to this access control policy."),
        verbose_name=_("Users"),
    )

    groups = models.ManyToManyField(
        Group,
        related_name='access_control_policies',
        blank=True,
        help_text=_("Groups assigned to this access control policy."),
        verbose_name=_("Groups"),
    )

    def __str__(self):
        return f"{self.name}"

    @property
    def number_of_users(self) -> int:
        """Returns the total number of users assigned to this policy, including those in groups."""
        return self.get_users().count()
    
    @staticmethod
    def get_policies_for_model(model: type[models.Model] | models.Model) -> QuerySet["Policy"]:
        """Retrieve all policies associated with a specific model."""
        return Policy.objects.filter(
            content_type_id=ContentType.objects.get_for_model(model).id
        )
        
    def assign_user(self, user: AbstractBloomerpUser):
        """Assigns a single user to this policy.

        Raises:
            TypeError: if `user` is not an instance of the project's user model.
        """
        if not isinstance(user, AbstractBloomerpUser):
            raise TypeError("user must be an AbstractBloomerpUser instance")
        if not self.pk:
            self.save()
        self.users.add(user)

    def assign_users(self, users: QuerySet[AbstractBloomerpUser]):
        """Assign multiple users to this policy. Accepts a QuerySet or any iterable of users."""
        if users is None:
            return
        if not self.pk:
            self.save()
        # Allow passing a QuerySet or an iterable/list of user instances
        try:
            self.users.add(*users)
        except TypeError:
            # Fallback: iterate and validate individual items
            for user in users:
                if not isinstance(user, AbstractBloomerpUser):
                    raise TypeError("all elements must be AbstractBloomerpUser instances")
                self.users.add(user)

    def assign_group(self, group: Group):
        """Assign a single group to this policy.

        Raises:
            TypeError: if `group` is not a django `Group` instance.
        """
        if not isinstance(group, Group):
            raise TypeError("group must be a django.contrib.auth.models.Group instance")
        if not self.pk:
            self.save()
        self.groups.add(group)

    def assign_groups(self, groups: QuerySet[Group]):
        """Assign multiple groups to this policy. Accepts a QuerySet or any iterable of groups."""
        if groups is None:
            return
        if not self.pk:
            self.save()
        try:
            self.groups.add(*groups)
        except TypeError:
            for group in groups:
                if not isinstance(group, Group):
                    raise TypeError("all elements must be django.contrib.auth.models.Group instances")
                self.groups.add(group)
                
    def get_users(self) -> QuerySet[AbstractBloomerpUser]:
        """Return users assigned directly or through a group."""
        User = get_user_model()
        if self.pk is None:
            return User.objects.none()
        # IDs of users directly assigned
        direct_user_ids = self.users.values_list('pk', flat=True)
        # Users who are members of any of the assigned groups
        group_qs = self.groups.all()
        return User.objects.filter(models.Q(pk__in=direct_user_ids) | models.Q(groups__in=group_qs)).distinct()
    

    def get_content(self) -> PolicyContent:
        """Parse the stored model, row and field grants for this policy."""
        return PolicyContent.model_validate(self.content)

    def validate_definition(self, actor: AbstractBloomerpUser | None = None) -> None:
        """Validate the model scope and normalize the grants before saving."""
        from bloomerp.permissions.manager import PolicyManager, UserPolicyManager

        if self.content_type_id is None:
            return
        if not self._state.adding and not Policy.objects.filter(
            pk=self.pk, content_type_id=self.content_type_id,
        ).exists():
            raise ValidationError({"content_type": _("An existing policy must keep its content type.")})

        try:
            content = self.get_content()
            normalized = PolicyManager.build_content(
                self.content_type, content.access_rules, content.global_permissions,
            )
            if actor is not None:
                manager = UserPolicyManager(actor)
                for rule in normalized.access_rules:
                    manager.validate_filters(self.content_type, rule.row_permissions)
        except (SchemaValidationError, ValueError) as exc:
            raise ValidationError({"content": str(exc)}) from exc
        self.content = normalized.model_dump(mode="json")

    def clean(self) -> None:
        """Enforce the policy editor's authority and validate its model form data."""
        from bloomerp.middleware import current_request

        super().clean()
        request = current_request()
        actor = getattr(request, "user", None)
        if actor is not None and not actor.is_superuser:
            raise ValidationError(_("Only superusers can edit policies in the model form."))
        self.validate_definition(actor)


def handle_quick_create_policy(form: forms.Form, context: FormActionContext) -> None:
    """Save an unassigned policy granting every available permission in its valid scopes."""
    from bloomerp.permissions.manager import PolicyManager

    content_type = form.cleaned_data["content_type"]
    model = content_type.model_class()
    if model is None:
        raise ValidationError({"content_type": _("Choose a content type with an installed model.")})

    by_scope: dict[PermissionScope, list[str]] = {scope: [] for scope in PermissionScope}
    codenames = (
        Permission.objects.filter(content_type=content_type)
        .order_by("codename")
        .values_list("codename", flat=True)
    )
    for codename in codenames:
        for scope in BloomerpPermission.scopes_for_model_codename(codename, model._meta.model_name):
            by_scope[scope].append(codename)
    if not by_scope[PermissionScope.GLOBAL]:
        raise ValidationError({"content_type": _("Choose a content type with available permissions.")})

    row_permissions = by_scope[PermissionScope.ROW]
    field_permissions = by_scope[PermissionScope.FIELD]
    rule = AccessRule(
        row_permissions=[RowPolicyRuleContent(permissions=row_permissions)] if row_permissions else [],
        field_permissions={"__all__": field_permissions} if field_permissions else {},
    )
    try:
        content = PolicyManager.build_content(content_type, [rule], by_scope[PermissionScope.GLOBAL])
    except ValueError as error:
        raise ValidationError({"content_type": str(error)}) from error
    Policy.objects.create(
        name=form.cleaned_data["name"],
        content_type=content_type,
        content=content.model_dump(mode="json"),
        created_by=context.request.user,
        updated_by=context.request.user,
    )


DATAVIEW_ACTION_REGISTRY.register(
    "create-all-access-policy",
    form_action_factory(
        id="create-all-access-policy",
        action_type="dataview",
        label="Quick create",
        target="drawer",
        form_factory=lambda _: type("CreateAllAccess", (forms.Form,), {
            "name": forms.CharField(max_length=Policy._meta.get_field("name").max_length),
            "content_type": forms.ModelChoiceField(
                queryset=ContentType.objects.all(),
                widget=ForeignFieldWidget(ContentType, attrs={"is_m2m": False}),
            ),
        }),
        handler=handle_quick_create_policy,
        is_visible=lambda context: context.request.user.is_superuser,
        models=Policy,
        text=_("Create a policy that grants all available permissions for the selected content type."),
        icon="fa fa-bolt",
    ),
)
