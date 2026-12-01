from collections.abc import Sequence
from functools import cached_property
from typing import Optional, Type

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import (
    BooleanField,
    Exists,
    OuterRef,
    Q,
    Value,
)
from django.db.models.query import QuerySet
from pydantic import ValidationError as SchemaValidationError

from bloomerp.filters.definition import Filters
from bloomerp.models import BloomerpModel
from bloomerp.models.access_control.policy import Policy
from bloomerp.models.application_field import ApplicationField
from bloomerp.models.users.user import AbstractBloomerpUser
from bloomerp.modules.definition import ModuleConfig
from bloomerp.permissions.compilers.django_q_permission_compiler import (
    CompiledDjangoAccess,
    DjangoQPermissionCompiler,
)
from bloomerp.permissions.compilers.python_permission_compiler import (
    PythonPermissionCompiler,
)
from bloomerp.permissions.compilers.sql_permission_compiler import (
    CompiledSqlAccess,
    SqlPermissionCompiler,
)
from bloomerp.permissions.definition import (
    AccessRule,
    BloomerpPermission,
    PermissionMatch,
    PermissionScope,
    PolicyContent,
    RowPolicyRuleContent,
    validate_row_rule,
)
from bloomerp.tokens import PermissionToken, get_token
from bloomerp.utils.models import resolve_model_and_content_type

FIELD_ACCESS_ANNOTATION_PREFIX = "_bloomerp_can_view_field_"
FIELD_ACCESS_CONTROLLED_ANNOTATION = "_bloomerp_field_access_controlled"


def field_access_annotation_name(field_or_id: ApplicationField | int | str) -> str:
    field_id = getattr(field_or_id, "pk", field_or_id)
    return f"{FIELD_ACCESS_ANNOTATION_PREFIX}{field_id}"


def resolve_permission_codenames(
    permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission
) -> list[str]:
    """
    Resolves a list of permission codenames from various input types.
    
    Input can be:
        - A list of permission codenames as strings. (e.g., "add_user", "change_user", "delete_user", "view_user")
        - A list of BloomerpPermission enums.
        - A list of strings refering to a codename (e.g., "add", "change", "delete", "view").
        - A single permission codename as a string.
        - A single BloomerpPermission enum.
        - A single string refering to a codename (e.g., "add", "change", "delete", "view").
    
    Args:
        permissions: A list of permission codenames, BloomerpPermission enums, or a single codename/enum.

    Returns:
        A list of permission codenames as strings. (e.g., ["add_user", "change_user", "delete_user", "view_user"])
    """
    if isinstance(permissions, (str, BloomerpPermission)):
        permissions = [permissions]

    if not isinstance(permissions, (list, tuple, set)):
        raise TypeError("permissions must be a permission or an iterable of permissions")

    codenames: list[str] = []
    for permission in permissions:
        if isinstance(permission, BloomerpPermission):
            codename = permission.value.codename
        elif isinstance(permission, str):
            codename = permission.strip()
            if "." in codename:
                codename = codename.rsplit(".", 1)[-1]
        else:
            raise TypeError("permissions must contain only strings or BloomerpPermission values")

        if not codename:
            raise ValueError("permission codenames cannot be empty")
        if codename not in codenames:
            codenames.append(codename)

    return codenames


def create_permission_str(obj_or_model: models.Model | Type[models.Model], permission: str) -> str:
    """Creates a permission string using an object or model.

    Args:
        obj_or_model (Model) : an object or model
        permission (str) : the permission
    """
    return f"{permission}_{obj_or_model._meta.model_name}"


def get_access_rules_from_model(model:Type[models.Model]) -> list[AccessRule]:
    """Returns specific access rules for a model.
        - Can be based on UserAccess
        - Can be based on public access

    Args:
        model (Type[models.Model]): The model for which to check certain access rules

    Returns:
        list[AccessRule]: list of access rules
    """
    # Public and model-level user access will be normalized to AccessRule here
    # when those legacy definitions are migrated. The user-policy manager must
    # not interpret those separate rule formats in the meantime.
    return []


class UserPolicyManager:
    policies: QuerySet[Policy]
    is_anonymous: bool

    def __init__(
        self, user: AbstractBloomerpUser | None, *, token: str | None = None,
        use_request_token: bool = True,
    ) -> None:
        """Combine stored grants with a capability, optionally ignoring inherited request grants."""
        self.user = user
        self.is_anonymous = not user or user.is_anonymous
        self.token = PermissionToken.verify(token, user=user) if token is not None else None
        from bloomerp.middleware import current_request

        request = current_request() if token is None and use_request_token else None
        self.request_token = (
            get_token(request) if request is not None and getattr(request, "user", None) == user else None
        )
        self._policies: QuerySet[Policy] | None = None
        self.policies = self.get_user_policies()

    def _permission_token_rule(self, model: type[models.Model]) -> AccessRule | None:
        """Return the standalone permission token's rule for its signed model."""
        from django.core.exceptions import PermissionDenied
        from django.utils import timezone

        if self.token is not None and self.token.model._meta.label_lower == model._meta.label_lower:
            if self.token.expiry <= timezone.now():
                raise PermissionDenied("Permission token expired")
            return self.token.rule
        return None

    def _request_policy(self, model: type[models.Model]) -> PolicyContent | None:
        """Return the policy content delegated to this model in the request context."""
        return self.request_token.policies.get(model) if self.request_token is not None else None

    def _token_access_rules(self, model: type[models.Model]) -> list[AccessRule]:
        """Return the access rules from the manager's matching token."""
        rule = self._permission_token_rule(model)
        if rule is not None:
            return [rule]
        policy = self._request_policy(model)
        return policy.access_rules if policy is not None else []

    def get_user_policies(self) -> QuerySet[Policy]:
        """Retrieve all policies associated with the user.

        Returns:
            QuerySet[Policy]: queryset of policies linked to the user.
        """
        if self._policies is not None:
            return self._policies

        if self.is_anonymous:
            self._policies = Policy.objects.none()
            return self._policies

        self._policies = (
            Policy.objects.filter(
                models.Q(users=self.user) | models.Q(groups__in=self.user.groups.all())
            )
            .select_related("content_type")
            .distinct()
        )
        return self._policies

    def get_access_rules(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> list[AccessRule]:
        """Return compiler-ready access rules for a model and permissions.

        Args:
            model_or_content_type (Type[models.Model] | ContentType): The model for which to retrieve access rules.
            permissions (list[str] | list[BloomerpPermission] | str | BloomerpPermission): The requested permissions.
            match (PermissionMatch, optional): Whether all or any requested permissions must match. Defaults to PermissionMatch.ANY.

        Returns:
            list[AccessRule]: Access rules applicable to the model and requested permissions.
        """
        model, content_type = resolve_model_and_content_type(model_or_content_type)
        requested = PolicyManager._qualify_permission_codenames(model, permissions)
        access_rules: list[AccessRule] = []

        for rule in self._stored_access_rules(content_type):
            row_permissions = [
                row_rule for row_rule in rule.row_permissions
                if self._permission_matches(set(row_rule.permissions), requested, match)
            ]
            if row_permissions:
                access_rules.append(rule.model_copy(update={"row_permissions": row_permissions}))

        access_rules.extend(get_access_rules_from_model(model))
        access_rules.extend(self._token_access_rules(model))
        return access_rules

    @cached_property
    def _stored_policies(self) -> dict[ContentType, list[PolicyContent]]:
        """Parse assigned policies once and group their grants by model."""
        policies: dict[ContentType, list[PolicyContent]] = {}
        for policy in self.get_user_policies():
            try:
                content = policy.get_content()
            except SchemaValidationError:
                continue
            policies.setdefault(policy.content_type, []).append(content)
        return policies

    @cached_property
    def _existing_permission_codenames(self) -> dict[int, set[str]]:
        """Load the live registry so removed codenames stop granting access."""
        codenames: dict[int, set[str]] = {}
        for content_type_id, codename in Permission.objects.filter(
            content_type__in=list(self._stored_policies),
        ).values_list("content_type_id", "codename"):
            codenames.setdefault(content_type_id, set()).add(codename)
        return codenames

    def _stored_access_rules(self, content_type: ContentType) -> list[AccessRule]:
        """Return the stored rules with grants limited to live permission codenames."""
        available = self._existing_permission_codenames.get(content_type.pk, set())
        return [
            AccessRule(
                row_permissions=[
                    row.model_copy(update={"permissions": [p for p in row.permissions if p in available]})
                    for row in rule.row_permissions
                ],
                field_permissions={
                    field: [permission for permission in permissions if permission in available]
                    for field, permissions in rule.field_permissions.items()
                },
            )
            for policy in self._stored_policies.get(content_type, [])
            for rule in policy.access_rules
        ]

    @staticmethod
    def _permission_matches(
        granted: set[str],
        requested: list[str],
        match: PermissionMatch,
    ) -> bool:
        checks = [permission in granted for permission in requested]
        if not checks:
            return bool(granted)
        return all(checks) if match == PermissionMatch.ALL else any(checks)

    @staticmethod
    def _field_queryset(content_type: ContentType) -> QuerySet[ApplicationField]:
        return ApplicationField.objects.filter(content_type=content_type).select_related(
            "content_type",
            "related_model",
        )

    def get_accessible_fields(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        permissions: Optional[list[str] | list[BloomerpPermission] | str | BloomerpPermission],
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[ApplicationField]:
        """Union model field grants from stored policies and the matching capability."""
        model, content_type = resolve_model_and_content_type(model_or_content_type)
        fields = self._field_queryset(content_type)
        if getattr(self.user, "is_superuser", False):
            return fields
        if self.is_anonymous and not self._token_access_rules(model):
            return fields.none()

        requested = (
            PolicyManager._qualify_permission_codenames(model, permissions)
            if permissions is not None
            else []
        )
        if permissions is not None and not self.has_global_permission(
            content_type,
            permissions,
            match,
        ):
            return fields.none()

        allowed_ids: set[str] = set()
        allowed_names: set[str] = set()
        for rule in self._stored_access_rules(content_type):
            for field, permissions in rule.field_permissions.items():
                if not self._permission_matches(set(permissions), requested, match):
                    continue
                if field == "__all__":
                    return fields
                if field.isdecimal():
                    allowed_ids.add(field)
                else:
                    allowed_names.add(field)

        for rule in self._token_access_rules(model):
            for field, values in rule.field_permissions.items():
                granted = set(PolicyManager._qualify_permission_codenames(model, values))
                if self._permission_matches(granted, requested, match):
                    if field == "__all__":
                        return fields
                    if field.isdecimal():
                        allowed_ids.add(field)
                    else:
                        allowed_names.add(field.strip())
        return fields.filter(Q(pk__in=allowed_ids) | Q(field__in=allowed_names))

    def has_field_permission(
        self,
        field: ApplicationField,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> bool:
        """Checks whether a user has a field permission

        Args:
            field (ApplicationField): the application field
            permissions (list[str] | list[BloomerpPermission] | str | BloomerpPermission): the permissions
            match (PermissionMatch, optional): Whether to resolve for all or any permission. Defaults to PermissionMatch.ANY.

        Returns:
            bool
        """
        if not isinstance(field, ApplicationField):
            return False
        return self.get_accessible_fields(
            field.content_type,
            permissions,
            match,
        ).filter(pk=field.pk).exists()

    def get_accessible_content_types(
        self,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[ContentType]:
        """Returns a queryset of content types for which the user has access.

        Args:
            permissions (list[str] | list[BloomerpPermission] | str | BloomerpPermission): the permissions
            match (PermissionMatch, optional): Whether to resolve for all or any permission. Defaults to PermissionMatch.ANY.
        Returns:
            QuerySet[ContentType]: queryset of content types
        """
        if getattr(self.user, "is_superuser", False):
            return ContentType.objects.all()
        if self.is_anonymous:
            return ContentType.objects.none()

        candidate_models: dict[int, Type[models.Model]] = {}
        for content_type, policies in self._stored_policies.items():
            model = content_type.model_class()
            if model is None:
                continue
            available = self._existing_permission_codenames.get(content_type.pk, set())
            requested = PolicyManager._qualify_permission_codenames(model, permissions)
            for policy in policies:
                granted = {
                    permission
                    for rule in policy.access_rules
                    for row in rule.row_permissions
                    for permission in row.permissions
                    if permission in available
                }
                if self._permission_matches(granted, requested, match):
                    candidate_models[content_type.pk] = model
                    break

        content_type_ids = {
            content_type_id
            for content_type_id, model in candidate_models.items()
            if self.has_global_permission(model, permissions, match)
        }

        return ContentType.objects.filter(pk__in=content_type_ids)
    
    def get_accessible_queryset(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[models.Model]:
        """Filter rows through the same stored and request-scoped rules used for fields."""
        model, content_type = resolve_model_and_content_type(model_or_content_type)
        if getattr(self.user, "is_superuser", False):
            return model.objects.all()
        if self.is_anonymous and not self._token_access_rules(model):
            return model.objects.none()

        requested = PolicyManager._qualify_permission_codenames(model, permissions)
        access_rules = self.get_access_rules(model, permissions, match)
        return self.get_queryset_for_access_rules(
            model,
            access_rules,
            requested,
            match,
        )

    def get_queryset_for_access_rules(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        access_rules: list[AccessRule],
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[models.Model]:
        """Apply supplied access rules for this manager's user.

        Unlike :meth:`get_accessible_queryset`, this method does not load the
        user's stored policies. It supports callers that need to evaluate a
        draft or model-configured set of access rules.
        """
        model, _ = resolve_model_and_content_type(model_or_content_type)
        compilation = self._compile_access_rules(
            model,
            access_rules,
            permissions,
            match,
        )
        return model.objects.filter(compilation.row_filter).distinct()

    def _compile_access_rules(
        self,
        model: Type[models.Model],
        access_rules: list[AccessRule],
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch,
    ) -> CompiledDjangoAccess:
        requested = PolicyManager._qualify_permission_codenames(model, permissions)
        return DjangoQPermissionCompiler(
            access_rules,
            user=self.user,
            model=model,
        ).compile(requested, match)

    def get_queryset(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[models.Model]:
        """Compatibility alias for the established permission-manager API."""
        return self.get_accessible_queryset(
            model_or_content_type,
            permissions,
            match,
        )

    def has_row_level_access(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> bool:
        """Whether the user user has any row level access

        Args:
            model_or_content_type (Type[models.Model] | ContentType): _description_
            permissions (list[str] | list[BloomerpPermission] | str | BloomerpPermission): _description_
            match (PermissionMatch, optional): _description_. Defaults to PermissionMatch.ANY.

        Returns:
            bool: _description_
        """
        if getattr(self.user, "is_superuser", False):
            return True
        model, content_type = resolve_model_and_content_type(model_or_content_type)
        requested = PolicyManager._qualify_permission_codenames(model, permissions)
        if any(
            self._permission_matches(
                set(PolicyManager._qualify_permission_codenames(model, row.permissions)), requested, match,
            )
            for rule in self._token_access_rules(model)
            for row in rule.row_permissions
        ):
            return True
        if self.is_anonymous:
            return False
        return any(
            self._permission_matches(set(row.permissions), requested, match)
            for rule in self._stored_access_rules(content_type)
            for row in rule.row_permissions
        )

    def has_access_to_object(
        self,
        obj: models.Model,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        fields:Optional[list[str|ApplicationField]]=None,
        match: PermissionMatch = PermissionMatch.ANY,
        check_global: bool = True,
    ) -> bool:
        """Checks whether a user has access to a particular object.

        Args:
            obj (models.Model): the object
            permissions (list[str] | list[BloomerpPermission] | str | BloomerpPermission): the permissions
            match (PermissionMatch, optional): Match type. Defaults to PermissionMatch.ANY.
            check_global (bool, optional): Whether to check for global permissions first. Defaults to True.

        Returns:
            bool: The response
        """
        if not isinstance(obj, models.Model) or obj.pk is None:
            return False
        model = obj._meta.model
        if check_global and not self.has_global_permission(model, permissions, match):
            return False

        has_row_permission = self.get_accessible_queryset(
            model,
            permissions,
            match,
        ).filter(pk=obj.pk).exists()

        if fields:
            accessible_fields = self.get_accessible_fields_for_object(obj, permissions, match)
            _, content_type = resolve_model_and_content_type(model)
            try:
                requested_field_ids = {
                    ApplicationField.resolve_for_content_type(content_type, field).pk
                    for field in fields
                }
            except (TypeError, ValueError):
                return False

            if not requested_field_ids.issubset(
                set(accessible_fields.values_list("pk", flat=True))
            ):
                return False

        return has_row_permission

    def has_minimum_policy_access(self, obj: models.Model, required: PolicyContent) -> bool:
        """Check whether effective access to a record satisfies validated policy requirements."""
        if obj.pk is None:
            return False
        queryset = obj._meta.model._base_manager.filter(pk=obj.pk)
        return self.filter_for_minimum_policy_access(queryset, required).exists()

    def filter_for_minimum_policy_access(self, queryset: QuerySet, required: PolicyContent) -> QuerySet:
        """Intersect a caller's queryset with the row and field requirements of a validated policy."""
        matches = self.minimum_policy_filter(queryset.model, required)
        return queryset.filter(matches) if matches else queryset

    def minimum_policy_filter(self, model: type[models.Model], required: PolicyContent) -> models.Q:
        """Compile a validated policy's access requirements for reuse on querysets of this model."""
        if required.global_permissions and not self.has_global_permission(
            model, required.global_permissions, PermissionMatch.ALL,
        ):
            return models.Q(pk__in=[])
        rules = [rule for rule in required.access_rules if rule.row_permissions or rule.field_permissions]
        if not rules:
            return models.Q()
        matches = models.Q(pk__in=[])
        for rule in rules:
            matches |= self._minimum_policy_rule_filter(model, rule)
        return matches

    def _minimum_policy_rule_filter(self, model: type[models.Model], rule: AccessRule) -> models.Q:
        """Compile alternative row matches and their required field access into SQL predicates."""
        matches = models.Q()
        if rule.row_permissions:
            matches = models.Q(pk__in=[])
            for row in rule.row_permissions:
                required_rows = self.get_queryset_for_access_rules(
                    model, [AccessRule(row_permissions=[row])], row.permissions, PermissionMatch.ALL,
                )
                row_matches = models.Q(models.Exists(required_rows.filter(pk=models.OuterRef("pk"))))
                for permission in row.permissions:
                    rows = self.get_accessible_queryset(model, permission)
                    row_matches &= models.Q(models.Exists(rows.filter(pk=models.OuterRef("pk"))))
                matches |= row_matches

        if not rule.field_permissions:
            return matches
        _, content_type = resolve_model_and_content_type(model)
        application_fields = list(self._field_queryset(content_type))
        fields_by_key = {key: field for field in application_fields for key in (str(field.pk), field.field)}
        fields_by_permission: dict[str | BloomerpPermission, list[ApplicationField]] = {}
        for field, permissions in rule.field_permissions.items():
            if field == "__all__":
                fields = application_fields
            elif field in fields_by_key:
                fields = [fields_by_key[field]]
            else:
                return models.Q(pk__in=[])
            for permission in permissions:
                fields_by_permission.setdefault(permission, []).extend(fields)

        for permission, fields in fields_by_permission.items():
            field_rows = self.annotate_field_permissions(
                model._base_manager.filter(pk=models.OuterRef("pk")), fields, permission,
            ).filter(**{field_access_annotation_name(field): True for field in fields})
            matches &= models.Q(models.Exists(field_rows))
        return matches

    def has_global_permission(
        self,
        model_or_content_type: Type[models.Model] | ContentType,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> bool:
        """Check model operations from stored permissions and the scoped capability."""
        model, content_type = resolve_model_and_content_type(model_or_content_type)
        if getattr(self.user, "is_superuser", False):
            return True
        standalone_rule = self._permission_token_rule(model)
        if self.is_anonymous and standalone_rule is None:
            return False

        requested = PolicyManager._qualify_permission_codenames(model, permissions)
        available = self._existing_permission_codenames.get(content_type.pk, set())
        policy_grants = {
            permission
            for policy in self._stored_policies.get(content_type, [])
            for permission in policy.global_permissions
            if permission in available
        }
        request_policy = self._request_policy(model)
        if request_policy is not None:
            policy_grants.update(PolicyManager._qualify_permission_codenames(model, request_policy.global_permissions))
        if standalone_rule is not None:
            for row in standalone_rule.row_permissions:
                policy_grants.update(PolicyManager._qualify_permission_codenames(model, row.permissions))
        checks = [
            (not self.is_anonymous and self.user.has_perm(f"{content_type.app_label}.{codename}"))
            or codename in policy_grants
            for codename in requested
        ]
        return all(checks) if match == PermissionMatch.ALL else any(checks)

    def get_accessible_fields_for_object(
        self,
        obj: models.Model,
        permissions: Optional[list[str] | list[BloomerpPermission] | str | BloomerpPermission],
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[ApplicationField]:
        """Return fields accessible on a persisted object, including lazy model wrappers."""
        model, content_type = resolve_model_and_content_type(obj._meta.model)
        fields = self._field_queryset(content_type)
        if obj.pk is None or (self.is_anonymous and not self._token_access_rules(model)):
            return fields.none()
        if getattr(self.user, "is_superuser", False):
            return fields
        if permissions is not None and not self.has_global_permission(
            model,
            permissions,
            match,
        ):
            return fields.none()

        requested = (
            PolicyManager._qualify_permission_codenames(model, permissions)
            if permissions is not None
            else []
        )
        access_rules = self.get_access_rules(model, permissions or [], match)
        compilation = DjangoQPermissionCompiler(
            access_rules,
            user=self.user,
            model=model,
        ).compile(requested, match)
        return fields.filter(pk__in={field.pk for field in compilation.fields_for_object(obj)})

    def annotate_field_permissions(
        self,
        queryset: QuerySet[models.Model],
        application_fields: list[ApplicationField],
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> QuerySet[models.Model]:
        """Annotate per-object field access without issuing queries while rendering.

        Each requested field becomes a correlated ``EXISTS`` expression in the
        queryset that already loads the dataview page.  The number of database
        round trips therefore does not grow with either the number of rows or
        the number of rendered cells.
        """
        requested_fields = list(dict.fromkeys(application_fields))
        if not requested_fields:
            return queryset

        if getattr(self.user, "is_superuser", False):
            annotations = {
                field_access_annotation_name(field): Value(
                    True,
                    output_field=BooleanField(),
                )
                for field in requested_fields
            }
            return queryset.annotate(**annotations)

        annotations = {
            FIELD_ACCESS_CONTROLLED_ANNOTATION: Value(
                True,
                output_field=BooleanField(),
            )
        }
        model = queryset.model
        requested = PolicyManager._qualify_permission_codenames(model, permissions)
        compilation = self._compile_access_rules(
            model,
            self.get_access_rules(model, permissions, match),
            requested,
            match,
        )

        predicates_by_field_id: dict[int, Q] = {}
        requested_field_ids = {field.pk for field in requested_fields}
        for row_filter, allowed_fields in compilation.field_filters.items():
            for field in allowed_fields:
                if field.pk not in requested_field_ids:
                    continue
                existing = predicates_by_field_id.get(field.pk)
                predicates_by_field_id[field.pk] = (
                    row_filter if existing is None else existing | row_filter
                )

        for field in requested_fields:
            predicate = predicates_by_field_id.get(field.pk)
            if predicate is None:
                access_expression = Value(False, output_field=BooleanField())
            elif not predicate.children:
                access_expression = Value(True, output_field=BooleanField())
            else:
                access_expression = Exists(
                    model._base_manager.filter(pk=OuterRef("pk")).filter(predicate)
                )
            annotations[field_access_annotation_name(field)] = access_expression

        return queryset.annotate(**annotations)

    def get_accessible_models_and_fields(
        self, 
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission, 
        match: PermissionMatch = PermissionMatch.ANY
        ) -> dict[Type[models.Model], QuerySet[ApplicationField]]:
        """Map models with assigned policies to the user's accessible fields.

        Returns:
            dict[Type[models.Model], QuerySet[ApplicationField]]: A dictionary where keys are models and values are querysets of accessible fields.
        """
        if getattr(self.user, "is_superuser", False):
            return {
                model: ApplicationField.objects.filter(content_type=ContentType.objects.get_for_model(model))
                for model in apps.get_models()
            }
        
        
        
        tables_and_fields: dict[Type[models.Model], QuerySet[ApplicationField]] = {}
        for content_type in self._stored_policies:
            model: Type[models.Model] | None = content_type.model_class()
            if model is None:
                continue
            
            accessible_fields = self.get_accessible_fields(model, permissions=permissions, match=match)
            tables_and_fields[model] = accessible_fields

        return tables_and_fields
    
    def get_accessible_models(self, permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission, match: PermissionMatch = PermissionMatch.ANY) -> list[Type[models.Model]]:
        """List assigned policy models that grant the requested global permissions.

        Args:
            permissions (list[str] | list[BloomerpPermission] | str | BloomerpPermission): The permissions to check.
            match (PermissionMatch, optional): Whether all or any requested permissions must match. Defaults to PermissionMatch.ANY.
        """
        if getattr(self.user, "is_superuser", False):
            return list(apps.get_models())
        
        accessible_models: list[Type[models.Model]] = []
        for content_type in self._stored_policies:
            model: Type[models.Model] | None = content_type.model_class()
            if model is None:
                continue
            
            if self.has_global_permission(model, permissions=permissions, match=match):
                accessible_models.append(model)
                
        return accessible_models
        
    def validate_filters(self, model_or_content_type: type[models.Model] | ContentType, filters: Filters) -> None:
        """Authorize filter dependencies without modifying filters or querysets.

        A direct foreign-key equality can use view access to the selected row.
        Traversals require unconditional related-row grants. Field access must
        cover every row that can influence the predicate.
        """
        from django.core.exceptions import PermissionDenied, ValidationError

        from bloomerp.filters.compiler import resolve_condition
        from bloomerp.filters.resolver import FilterFieldResolver
        from bloomerp.lookups.builtins.equals import EQUALS
        from bloomerp.permissions.compilers.base import BasePermissionCompiler

        model, _ = resolve_model_and_content_type(model_or_content_type)
        if not self.has_global_permission(model, BloomerpPermission.VIEW):
            raise PermissionDenied("Model view permission is required for filtering")
        resolver = FilterFieldResolver.for_model(model)
        superuser = getattr(self.user, "is_superuser", False)
        grants_by_model = {}
        checked_fields = set()
        checked_relations = set()

        def grants(source_model):
            if source_model not in grants_by_model:
                if not self.has_global_permission(source_model, BloomerpPermission.VIEW):
                    raise PermissionDenied("Filtering references an inaccessible model")
                requested = PolicyManager._qualify_permission_codenames(source_model, BloomerpPermission.VIEW)
                grants_by_model[source_model] = [
                    (rule, row_rule)
                    for rule in self.get_access_rules(source_model, BloomerpPermission.VIEW)
                    for row_rule in rule.row_permissions
                    if BasePermissionCompiler.matches_requested_permissions(row_rule.permissions, requested, PermissionMatch.ANY)
                    and not (row_rule.connector == "OR" and not row_rule.conditions)
                ]
            return grants_by_model[source_model]

        def unconditional(row_rule):
            return row_rule.connector == "AND" and not row_rule.conditions

        def require_field(application_field, related):
            key = (application_field.pk, related)
            if key in checked_fields:
                return
            source_model = application_field.get_model()
            requested = PolicyManager._qualify_permission_codenames(source_model, BloomerpPermission.VIEW)
            coverage = []
            for rule, row_rule in grants(source_model):
                allowed = any(
                    BasePermissionCompiler.matches_requested_permissions(
                        rule.field_permissions.get(key, []), requested, PermissionMatch.ANY,
                    )
                    for key in (str(application_field.pk), application_field.field, "__all__")
                )
                if allowed and unconditional(row_rule):
                    checked_fields.add(key)
                    return
                coverage.append(allowed)
            if related or not coverage or not all(coverage):
                raise PermissionDenied("Filtering requires field access across all rows that can influence the result")
            checked_fields.add(key)

        token_view_rows = [
            row
            for rule in self._token_access_rules(model)
            for row in rule.row_permissions
            if BasePermissionCompiler.matches_requested_permissions(row.permissions, ["view"], PermissionMatch.ANY)
            and not (row.connector == "OR" and not row.conditions)
        ]
        for group in filters:
            for condition in group.conditions:
                # The frozen predicate must already hold across every token view grant.
                if token_view_rows and all(
                    row.connector == "AND" and condition in row.conditions for row in token_view_rows
                ):
                    continue
                traversed_relation = False
                for dependency in resolver.resolve_dependencies(condition.field_path):
                    if superuser:
                        continue
                    application_field = dependency.context.application_field
                    if application_field is None:
                        raise PermissionDenied("Filter field dependencies cannot be authorized")
                    require_field(application_field, related=traversed_relation)
                    model_field = application_field._get_model_field()
                    related_model = getattr(model_field, "related_model", None)
                    if related_model is not None and related_model not in checked_relations:
                        if any(unconditional(row_rule) for _, row_rule in grants(related_model)):
                            checked_relations.add(related_model)
                        elif (
                            not traversed_relation
                            and dependency.field == condition.field_path
                            and condition.lookup_id == EQUALS.id
                            and isinstance(model_field, models.ForeignKey)
                            and model_field.target_field.primary_key
                        ):
                            try:
                                _, _, lookup, related_pk = resolve_condition(condition, resolver=resolver)
                            except (TypeError, ValueError, ValidationError) as error:
                                raise PermissionDenied("Filtering requires access to the selected related record") from error
                            if lookup.get_q_factory() is not EQUALS.q_factory:
                                raise PermissionDenied("Related-row filtering requires an unconditional view grant")
                            related_rows = self.get_queryset(related_model, BloomerpPermission.VIEW)
                            if not related_rows.filter(pk=related_pk).exists():
                                raise PermissionDenied("Filtering requires access to the selected related record")
                        else:
                            raise PermissionDenied("Related-row filtering requires an unconditional view grant until scoped execution is supported")
                    if related_model is not None:
                        traversed_relation = True

    def can_execute_filters(self, model_or_content_type, filters: Filters) -> bool:
        """Compatibility boolean wrapper; malformed filters still raise errors."""
        from django.core.exceptions import PermissionDenied
        try:
            self.validate_filters(model_or_content_type, filters)
        except PermissionDenied:
            return False
        return True

    def get_accessible_sql_query(
        self,
        sql: str,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission = BloomerpPermission.VIEW,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> CompiledSqlAccess:
        """Compile user SQL against the grants in assigned model policies."""
        if getattr(self.user, "is_superuser", False):
            return CompiledSqlAccess(query=sql)
        if self.is_anonymous:
            raise PermissionError("Anonymous users cannot execute SQL queries")

        rules: dict[Type[models.Model], list[AccessRule]] = {}
        for content_type in self._stored_policies:
            model = content_type.model_class()
            if model is None or model in rules:
                continue
            if not self.has_global_permission(model, permissions, match):
                continue
            rules[model] = self.get_access_rules(model, permissions, match)

        return SqlPermissionCompiler(rules, user=self.user).compile(
            sql,
            permissions,
            match,
        )

    def candidate_matches_row_policies(
        self,
        candidate: models.Model,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> bool:
        """Evaluate row rules against a complete, possibly unsaved candidate."""
        if not isinstance(candidate, models.Model):
            return False
        if getattr(self.user, "is_superuser", False):
            return True
        if self.is_anonymous and not self._token_access_rules(type(candidate)):
            return False

        requested = PolicyManager._qualify_permission_codenames(type(candidate), permissions)
        rules = self.get_access_rules(
            type(candidate),
            permissions,
            match,
        )
        evaluator = PythonPermissionCompiler(
            rules,
            user=self.user,
            model=type(candidate),
        ).compile(
            requested,
            match,
        )
        return evaluator.matches(candidate)

    def get_accessible_modules(
        self,
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        match: PermissionMatch = PermissionMatch.ANY,
    ) -> list[ModuleConfig]:
        """Return enabled, visible modules with access to a direct or descendant model."""
        from bloomerp.modules.definition import MODULE_REGISTRY

        if self.is_anonymous:
            return []
        accessible = set(self.get_accessible_models(permissions, match))
        return [
            module
            for module in MODULE_REGISTRY.get_enabled().values()
            if module.visible
            and (
                getattr(self.user, "is_superuser", False)
                or any(
                    model in accessible
                    for model in MODULE_REGISTRY.get_models_for_module(
                        module.full_id or module.id, include_descendants=True
                    )
                )
            )
        ]


class PolicyManager:
    @staticmethod
    def _qualify_permission_codenames(
        model: Type[models.Model],
        permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        *,
        required_scope: PermissionScope | None = None,
    ) -> list[str]:
        """Normalize each codename and enforce any scope declared for its action."""
        model_name = model._meta.model_name
        model_suffix = f"_{model_name}"
        qualified: list[str] = []
        for codename in resolve_permission_codenames(permissions):
            if not codename.endswith(model_suffix):
                codename = create_permission_str(model, codename)
            if required_scope is not None and required_scope not in BloomerpPermission.scopes_for_model_codename(
                codename, model_name,
            ):
                raise ValueError(
                    f"Permission '{codename.removesuffix(model_suffix)}' does not support "
                    f"the '{required_scope.value}' scope"
                )
            if codename not in qualified:
                qualified.append(codename)
        return qualified

    @staticmethod
    def _get_permissions(
        content_type: ContentType,
        codenames: list[str],
    ) -> list[Permission]:
        permissions_by_codename = {
            permission.codename: permission
            for permission in Permission.objects.filter(
                content_type=content_type,
                codename__in=codenames,
            )
        }
        missing = [codename for codename in codenames if codename not in permissions_by_codename]
        if missing:
            raise ValueError(
                "Unknown permissions for "
                f"'{content_type.app_label}.{content_type.model}': {', '.join(missing)}"
            )
        return [permissions_by_codename[codename] for codename in codenames]

    @classmethod
    def build_content(
        cls,
        content_type: ContentType,
        access_rules: Sequence[AccessRule],
        global_permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission | None,
    ) -> PolicyContent:
        """Validate and normalize policy grants for storage under one content type."""
        model = content_type.model_class()
        if model is None:
            raise ValueError("Policy content type has no installed model")

        inferred: set[str] = set()
        normalized_rules: list[AccessRule] = []
        for rule in access_rules:
            fields: dict[str, list[str]] = {}
            for field, permissions in rule.field_permissions.items():
                if field == "__all__":
                    key = field
                elif field.isdecimal():
                    if not ApplicationField.objects.filter(content_type=content_type, pk=field).exists():
                        raise ValueError(f"Unknown field '{field}' for '{content_type}'")
                    key = field
                else:
                    key = str(ApplicationField.resolve_for_content_type(content_type, field).pk)
                codenames = cls._qualify_permission_codenames(
                    model, permissions, required_scope=PermissionScope.FIELD,
                )
                if not codenames:
                    raise ValueError(f"At least one permission is required for field '{field}'")
                fields[key] = codenames
                inferred.update(codenames)

            rows: list[RowPolicyRuleContent] = []
            for row in rule.row_permissions:
                codenames = cls._qualify_permission_codenames(
                    model, row.permissions, required_scope=PermissionScope.ROW,
                )
                if not codenames:
                    raise ValueError("Each row policy rule requires at least one permission")
                try:
                    validate_row_rule(content_type, row)
                except ValidationError as exc:
                    raise ValueError(" ".join(exc.messages)) from exc
                rows.append(row.model_copy(update={"permissions": codenames}))
                inferred.update(codenames)

            normalized_rules.append(AccessRule(row_permissions=rows, field_permissions=fields))

        global_codenames = cls._qualify_permission_codenames(
            model,
            sorted(inferred) if global_permissions is None else global_permissions,
            required_scope=PermissionScope.GLOBAL,
        )
        missing = sorted(inferred.difference(global_codenames))
        if missing:
            raise ValueError(
                "Row and field permissions must also be global permissions: " + ", ".join(missing)
            )
        cls._get_permissions(content_type, global_codenames)
        return PolicyContent(global_permissions=global_codenames, access_rules=normalized_rules)

    @classmethod
    @transaction.atomic
    def create_policy(
        cls,
        model_or_content_type: Type[models.Model] | models.Model | ContentType,
        access_rule: AccessRule | None = None,
        global_permissions: list[str] | list[BloomerpPermission] | str | BloomerpPermission | None = None,
        *,
        access_rules: Sequence[AccessRule] | None = None,
        rule: AccessRule | None = None,
        field_permissions: dict[
            str | ApplicationField,
            list[str] | list[BloomerpPermission] | str | BloomerpPermission,
        ] | None = None,
        row_permissions: list[RowPolicyRuleContent] | None = None,
    ) -> Policy:
        """Create an assignable policy from one or more row and field grants."""
        selected = [value is not None for value in (access_rule, access_rules, rule)]
        if sum(selected) > 1:
            raise TypeError("Pass only one of access_rule, access_rules and rule")
        model, content_type = resolve_model_and_content_type(model_or_content_type)
        if any(selected):
            if field_permissions is not None or row_permissions is not None:
                raise TypeError("Access rules cannot be combined with field_permissions or row_permissions")
            if access_rules is None:
                access_rules = [access_rule if access_rule is not None else rule]
        else:
            if not isinstance(field_permissions, dict) or not isinstance(row_permissions, (list, tuple)):
                raise TypeError("Pass access rules or both field_permissions and row_permissions")
            fields = {
                str(ApplicationField.resolve_for_content_type(content_type, field).pk)
                if isinstance(field, ApplicationField) else field:
                cls._qualify_permission_codenames(model, permissions, required_scope=PermissionScope.FIELD)
                for field, permissions in field_permissions.items()
            }
            access_rules = [AccessRule(row_permissions=row_permissions, field_permissions=fields)]

        content = cls.build_content(content_type, access_rules, global_permissions)
        return Policy.objects.create(
            name=f"{str(model._meta.verbose_name).title()} policy",
            content_type=content_type,
            content=content.model_dump(mode="json"),
        )

    @staticmethod
    def assign(
        policy: Policy,
        user_or_group: AbstractBloomerpUser | Group
    ) -> None:
        """Provides a simple interface to assign certain users or groups to a policy

        Args:
            policy (Policy): the policy
            user_or_group (AbstractBloomerpUser | Group): The user or group object
        """
        if not isinstance(policy, Policy):
            raise TypeError("policy must be a Policy instance")
        if isinstance(user_or_group, Group):
            policy.assign_group(user_or_group)
        elif isinstance(user_or_group, AbstractBloomerpUser):
            policy.assign_user(user_or_group)
        else:
            raise TypeError("user_or_group must be an AbstractBloomerpUser or Group instance")
    
    @staticmethod
    def users_assigned_to_policy(
        policy: Policy
    ) -> QuerySet[AbstractBloomerpUser]:
        """Provides a simple interface to get all users assigned to a particular policy. This includes users assigned directly to the policy and users assigned to groups that are assigned to the policy.

        Args:
            policy (Policy): The policy

        Returns:
            QuerySet[AbstractBloomerpUser]: The users assigned to the policy
        """
        if not isinstance(policy, Policy):
            raise TypeError("policy must be a Policy instance")
        return policy.get_users()


def get_bloomerp_model_default_permissions(model: type[models.Model]) -> tuple[str, ...]:
    """Returns the default permissions for a model

    Args:
        model (type[models.Model]): the model

    Returns:
        tuple[str, ...]: the default permissions for the model
    """
    default_permissions = tuple(getattr(model._meta, "default_permissions", ()))
    if issubclass(model, BloomerpModel):
        return tuple(dict.fromkeys((*default_permissions, *BloomerpPermission.to_tuple())))
    return default_permissions


def ensure_model_permissions(model: type[models.Model]) -> int:
    """Ensures permissions the default permissions are created for models

    Args:
        model (type[models.Model]): the model

    Returns:
        int: the number of permissions created
    """
    if model._meta.abstract or model._meta.proxy:
        return 0

    default_permissions = get_bloomerp_model_default_permissions(model)
    if not default_permissions:
        return 0

    content_type = ContentType.objects.get_for_model(model)
    created_count = 0

    for permission in default_permissions:
        _, created = Permission.objects.get_or_create(
            codename=f"{permission}_{model._meta.model_name}",
            content_type=content_type,
            defaults={"name": f"Can {permission} {model._meta.verbose_name}"},
        )
        if created:
            created_count += 1

    return created_count


def ensure_bloomerp_model_permissions(**kwargs) -> int:
    """Ensures permissions for all Bloomerp models.

    Returns:
        int: the number of permissions created
    """
    created_count = 0
    for model in apps.get_models():
        created_count += ensure_model_permissions(model)
    return created_count
    
    
