from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any
from uuid import uuid4

from django.contrib.contenttypes.models import ContentType
from django.db.models import Model, Prefetch, Q, QuerySet
from django.http import HttpRequest
from rest_framework import serializers, viewsets
from rest_framework.request import Request

from bloomerp.models.definition import BloomerpModelConfig
from bloomerp.permissions.compilers.base import BasePermissionCompiler
from bloomerp.permissions.compilers.django_q_permission_compiler import (
    DjangoQPermissionCompiler,
)
from bloomerp.permissions.compilers.python_permission_compiler import PythonPermissionCompiler
from bloomerp.permissions.definition import PermissionMatch
from bloomerp.permissions.manager import UserPolicyManager, create_permission_str
from bloomerp.models.application_field import ApplicationField
from bloomerp.filters.backend import ModelFilterBackend
from django_filters.rest_framework import DjangoFilterBackend



def _normalize_api_choice_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _normalize_api_choices(choices):
    if isinstance(choices, Mapping):
        choice_items = choices.items()
    else:
        choice_items = choices

    normalized_choices = []
    for choice in choice_items:
        if not isinstance(choice, (list, tuple)) or len(choice) != 2:
            normalized_choices.append(choice)
            continue

        value, label = choice
        if isinstance(label, (list, tuple)):
            normalized_choices.append((value, _normalize_api_choices(label)))
        else:
            normalized_choices.append((_normalize_api_choice_value(value), label))

    return normalized_choices


@dataclass
class NestingNode:
    relation_name: str
    fields: set[str] | None = field(default_factory=set)
    auto_pk: bool = True
    children: dict[str, "NestingNode"] = field(default_factory=dict)

    def merge_fields(self, incoming_fields: set[str] | None) -> None:
        if incoming_fields is None:
            self.fields = None
            return
        if self.fields is None:
            return
        self.fields.update(incoming_fields)


class ApiAccessResolver:
    action_permission_map = {
        "list": "view",
        "retrieve": "view",
        "read": "view",
        "create": "add",
        "update": "change",
        "partial_update": "change",
        "destroy": "delete",
        "bulk_create": "bulk_add",
    }

    def __init__(self, request):
        self.request = request
        self.permission_manager = UserPolicyManager(request.user)

    def _get_bloomerp_config(self, model: type[Model]) -> BloomerpModelConfig | None:
        config = getattr(model, "bloomerp_config", None)
        if isinstance(config, BloomerpModelConfig):
            return config
        return None

    def get_permission_action_name(self, action: str | None = None) -> str:
        action_name = str(action or "retrieve").strip().lower()
        return self.action_permission_map.get(action_name, "view")

    def get_public_action_name(self, action: str | None = None) -> str:
        """Return the legacy nesting action while access uses model permissions."""
        action_name = str(action or "retrieve").strip().lower()
        return "list" if action_name == "list" else "read"

    def get_permission_str(self, model: type[Model], action: str | None = None) -> str:
        return create_permission_str(model, self.get_permission_action_name(action))

    def get_config_access_rules(
        self,
        model: type[Model],
        *,
        authenticated: bool,
    ):
        config = self._get_bloomerp_config(model)
        if config is None:
            return []
        return config.get_api_access_rules(authenticated=authenticated)

    def get_anonymous_access_rules(self, model: type[Model]):
        config = self._get_bloomerp_config(model)
        if config is None or config.api_settings is None:
            return []
        return list(config.api_settings.access.anonymous)

    def _rule_grants_permission(self, rule, permission: str) -> bool:
        return any(
            BasePermissionCompiler.matches_requested_permissions(
                row_rule.permissions,
                [permission],
                match=PermissionMatch.ANY,
            )
            for row_rule in rule.row_permissions
        )

    def _filter_rules_for_action(self, rules, action: str | None = None):
        permission = self.get_permission_action_name(action)
        return [
            rule
            for rule in rules
            if self._rule_grants_permission(rule, permission)
        ]

    def get_applicable_access_rules(
        self,
        model: type[Model],
        action: str | None = None,
    ):
        authenticated = not self.permission_manager.is_anonymous
        rules = self.get_config_access_rules(
            model,
            authenticated=authenticated,
        )
        if authenticated:
            rules = [
                *self.permission_manager.get_access_rules(
                    model,
                    self.get_permission_action_name(action),
                ),
                *rules,
            ]
        return self._filter_rules_for_action(rules, action)

    def has_internal_access(self, model: type[Model], action: str | None = None) -> bool:
        if getattr(self.permission_manager.user, "is_superuser", False):
            return True
        if self.permission_manager.is_anonymous:
            return False
        permission_str = self.get_permission_str(model, action)
        return self.permission_manager.has_global_permission(
            model, permission_str
        ) or self.permission_manager.has_row_level_access(model, permission_str)

    def get_queryset(self, model: type[Model], action: str | None = None) -> QuerySet:
        queryset = model.objects.all()
        if getattr(self.permission_manager.user, "is_superuser", False):
            return queryset
        permission = self.get_permission_action_name(action)
        rules = self.get_applicable_access_rules(model, action)
        compilation = DjangoQPermissionCompiler(
            rules,
            user=self.request.user,
            model=model,
        ).compile(permission)
        return queryset.filter(compilation.row_filter).distinct()

    def get_accessible_field_names_for_object(
        self, obj: Model, action: str | None = None,
    ) -> set[str] | None:
        """Resolve field grants whose row predicates match the object being updated."""
        if getattr(self.permission_manager.user, "is_superuser", False):
            return None
        model = obj._meta.model
        compilation = DjangoQPermissionCompiler(
            self.get_applicable_access_rules(model, action),
            user=self.request.user,
            model=model,
        ).compile(self.get_permission_action_name(action))
        return {field.field for field in compilation.fields_for_object(obj)}

    def get_accessible_field_names(
        self, model: type[Model], action: str | None = None
    ) -> set[str] | None:
        if getattr(self.permission_manager.user, "is_superuser", False):
            return None

        permission = self.get_permission_action_name(action)
        allowed_fields: set[str] = set()
        config_rules = self._filter_rules_for_action(
            self.get_config_access_rules(
                model,
                authenticated=not self.permission_manager.is_anonymous,
            ),
            action,
        )
        for rule in config_rules:
            wildcard_permissions = rule.field_permissions.get("__all__", [])
            if BasePermissionCompiler.matches_requested_permissions(
                wildcard_permissions,
                [permission],
                PermissionMatch.ANY,
            ):
                return None
            allowed_fields.update(
                field_name
                for field_name, permissions in rule.field_permissions.items()
                if field_name != "__all__"
                and BasePermissionCompiler.matches_requested_permissions(
                    permissions,
                    [permission],
                    PermissionMatch.ANY,
                )
            )
        if not self.permission_manager.is_anonymous and self.permission_manager.has_global_permission(
            model,
            permission,
        ):
            allowed_fields.update(
                self.permission_manager.get_accessible_fields(
                    model,
                    permission,
                ).values_list("field", flat=True)
            )
        rules = self.get_applicable_access_rules(model, action)
        compilation = DjangoQPermissionCompiler(
            rules,
            user=self.request.user,
            model=model,
        ).compile(permission)
        allowed_fields.update({
            application_field.field
            for application_fields in compilation.field_filters.values()
            for application_field in application_fields
        })
        return allowed_fields

    def candidate_matches(
        self,
        candidate: Model,
        action: str | None = None,
    ) -> bool:
        if getattr(self.permission_manager.user, "is_superuser", False):
            return True
        permission = self.get_permission_action_name(action)
        if not self.permission_manager.is_anonymous and self.permission_manager.has_global_permission(
            type(candidate),
            permission,
        ):
            return True
        rules = self.get_applicable_access_rules(type(candidate), action)
        evaluator = PythonPermissionCompiler(
            rules,
            user=self.request.user,
            model=type(candidate),
        ).compile(permission)
        return evaluator.matches(candidate)

    def model_allows_anonymous(
        self,
        model: type[Model],
        action: str | None = None,
    ) -> bool:
        return bool(
            self._filter_rules_for_action(
                self.get_anonymous_access_rules(model),
                action,
            )
        )

    def has_config_access(
        self,
        model: type[Model],
        action: str | None = None,
    ) -> bool:
        authenticated = not self.permission_manager.is_anonymous
        return bool(
            self._filter_rules_for_action(
                self.get_config_access_rules(
                    model,
                    authenticated=authenticated,
                ),
                action,
            )
        )

    def has_action_access(
        self,
        model: type[Model],
        action: str | None = None,
    ) -> bool:
        if getattr(self.permission_manager.user, "is_superuser", False):
            return True
        if self.has_internal_access(model, action):
            return True
        return bool(self.get_applicable_access_rules(model, action))

    def has_read_contract(self, model: type[Model], action: str | None = None) -> bool:
        return self.has_action_access(model, action)


def build_nesting_tree(model: type[Model], rules: list) -> dict[str, NestingNode]:
    tree: dict[str, NestingNode] = {}

    for rule in rules:
        path = str(getattr(rule, "for_field", "") or "").strip()
        if not path:
            continue

        parts = [part for part in path.split(".") if part]
        if not parts:
            continue

        current_model = model
        current_tree = tree
        node: NestingNode | None = None

        for index, part in enumerate(parts):
            relation = resolve_relation(current_model, part)
            if relation is None:
                node = None
                break

            node = current_tree.get(part)
            if node is None:
                node = NestingNode(relation_name=part)
                current_tree[part] = node

            if index == len(parts) - 1:
                configured_fields = getattr(rule, "fields", ["__all__"])
                if "__all__" in configured_fields:
                    node.merge_fields(None)
                else:
                    node.merge_fields(
                        {
                            field_name
                            for field_name in configured_fields
                            if field_name != "__all__"
                        }
                    )
                node.auto_pk = node.auto_pk or bool(getattr(rule, "auto_pk", True))

            current_model = relation.related_model
            current_tree = node.children

        if node is None:
            continue

    return tree


def resolve_relation(model: type[Model], relation_name: str):
    for field in model._meta.get_fields():
        accessor_name = getattr(field, "get_accessor_name", lambda: None)()
        if field.name == relation_name or accessor_name == relation_name:
            if not getattr(field, "is_relation", False):
                return None
            return field
    return None


def _prefetch_name(request: Request | HttpRequest, relation: str) -> str:
    """Keep filtered results separate from ORM caches and other requests' grants."""
    if not hasattr(request, "_bloomerp_nesting_key"):
        request._bloomerp_nesting_key = uuid4().hex
    return f"_api_{request._bloomerp_nesting_key}_{relation}"


def _prefetch_tree(
    queryset: QuerySet, tree: dict[str, NestingNode], resolver: ApiAccessResolver,
) -> QuerySet:
    """Load each configured edge in one query restricted to readable related rows."""
    for name, node in tree.items():
        relation = resolve_relation(queryset.model, name)
        related = relation.related_model if relation is not None else None
        if related is None or not resolver.has_read_contract(related, "retrieve"):
            continue
        children = _prefetch_tree(resolver.get_queryset(related, "retrieve"), node.children, resolver)
        attr = _prefetch_name(resolver.request, name)
        if relation.one_to_one and not relation.concrete:
            # Distinguish a missing reverse link from a filtered one without a per-row lookup.
            queryset = queryset.annotate(**{f"{attr}_missing": Q(**{f"{name}__isnull": True})})
        queryset = queryset.prefetch_related(Prefetch(name, queryset=children, to_attr=attr))
    return queryset


def apply_queryset_nesting(
    queryset: QuerySet,
    model: type[Model],
    request: Request | HttpRequest,
    action: str | None = None,
) -> QuerySet:
    """Prepare permission-scoped relations only for read responses, never before a write."""
    resolver = ApiAccessResolver(request)
    config = resolver._get_bloomerp_config(model)
    if not config or not config.api_settings or action not in (None, "list", "read", "retrieve"):
        return queryset
    rules = config.api_settings.get_nesting_rules(resolver.get_public_action_name(action))
    return _prefetch_tree(queryset, build_nesting_tree(model, rules), resolver)


def generate_serializer(model: type[Model]) -> type[serializers.ModelSerializer]:
    '''
    Dynamically generate a serializer class for a given model.
    '''

    # Dynamically create a Meta class
    meta_class = type('Meta', (object,), {
        'model': model,
        'fields': '__all__',
    })

    class GeneratedSerializer(serializers.ModelSerializer):
        Meta = meta_class

        def build_standard_field(self, field_name, model_field):
            field_class, field_kwargs = super().build_standard_field(
                field_name,
                model_field,
            )

            if "choices" in field_kwargs:
                field_kwargs["choices"] = _normalize_api_choices(
                    field_kwargs["choices"]
                )

            return field_class, field_kwargs

        def _get_serializer_action(self) -> str:
            view = self.context.get("view")
            return getattr(view, "action", None) or "retrieve"

        def _get_nesting_action(self) -> str:
            action_name = self._get_serializer_action()
            return ApiAccessResolver(self.context["request"]).get_public_action_name(
                action_name
            )

        @cached_property
        def _nesting_tree(self) -> dict[str, NestingNode]:
            """Build the response layout once per serializer, including inherited nesting."""
            if self.context.get("request") is None:
                return {}
            if "bloomerp_nesting_tree" in self.context:
                return self.context["bloomerp_nesting_tree"] or {}
            config = getattr(self.Meta.model, "bloomerp_config", None)
            settings = getattr(config, "api_settings", None)
            if settings is None:
                return {}
            return build_nesting_tree(
                self.Meta.model, settings.get_nesting_rules(self._get_nesting_action()),
            )

        @cached_property
        def _response_fields(self) -> set[str] | None:
            """Intersect the configured projection with the viewer's grants once per batch."""
            request = self.context.get("request")
            if request is None:
                return None
            allowed = ApiAccessResolver(request).get_accessible_field_names(
                self.Meta.model, self._get_serializer_action(),
            )
            requested = self.context.get("bloomerp_nested_fields")
            if requested is None:
                return allowed
            projection = set(requested)
            if self.context.get("bloomerp_auto_pk", True):
                projection.add(self.Meta.model._meta.pk.name)
            return projection if allowed is None else projection & allowed

        @property
        def _readable_fields(self) -> Iterator[serializers.Field]:
            """Skip denied descriptors and relations that will be represented by nested data."""
            for field in super()._readable_fields:
                if self._response_fields is not None and field.field_name not in self._response_fields:
                    continue
                if field.field_name not in self._nesting_tree:
                    yield field

        @cached_property
        def _nested_serializers(self) -> dict[str, tuple[Any, serializers.ModelSerializer]]:
            """Reuse each child serializer and its permission checks across sibling rows."""
            children = {}
            for name, node in self._nesting_tree.items():
                if self._response_fields is not None and name not in self._response_fields:
                    continue
                relation = resolve_relation(self.Meta.model, name)
                related = relation.related_model if relation is not None else None
                if related is None or not ApiAccessResolver(self.context["request"]).has_read_contract(
                    related, "retrieve",
                ):
                    continue
                context = {
                    **self.context,
                    "bloomerp_nesting_tree": node.children,
                    "bloomerp_nested_fields": node.fields,
                    "bloomerp_auto_pk": node.auto_pk,
                }
                children[name] = (relation, generate_serializer(related)(context=context))
            return children

        def to_representation(self, instance: Model) -> dict[str, Any]:
            """Serialize scoped prefetches or authorize standalone and post-write results directly."""
            data = super().to_representation(instance)
            for name, (relation, child) in self._nested_serializers.items():
                request = self.context["request"]
                attr = _prefetch_name(request, name)
                many = relation.one_to_many or relation.many_to_many
                if hasattr(instance, attr):
                    value = getattr(instance, attr)
                    if not many and value is None:
                        # Preserve null for a missing relation, omit an inaccessible target.
                        if relation.concrete:
                            if getattr(instance, relation.attname) is None:
                                data[name] = None
                        elif getattr(instance, f"{attr}_missing", False):
                            data[name] = None
                        continue
                else:
                    related = getattr(instance, name, None)
                    if related is None:
                        data[name] = [] if many else None
                        continue
                    readable = ApiAccessResolver(request).get_queryset(relation.related_model, "retrieve")
                    if many:
                        value = readable.filter(pk__in=related.all().values("pk"))
                    elif readable.filter(pk=related.pk).exists():
                        value = related
                    else:
                        continue
                if many:
                    data[name] = [child.to_representation(row) for row in value]
                elif nested := child.to_representation(value):
                    data[name] = nested
            return data

    GeneratedSerializer.__name__ = f"{model.__name__}Serializer"
    return GeneratedSerializer


def generate_model_viewset_class(
        model:Model,
        serializer:serializers.ModelSerializer,
        base_viewset:viewsets.ModelViewSet
        ):
    '''
    Dynamically generate a viewset class for a given
    model.
    '''

    Class = type(f'{model.__name__}ViewSet', (base_viewset,), {
        'model': model,
        'serializer_class': serializer,
        'filter_backends': (ModelFilterBackend, *tuple(
            backend for backend in getattr(base_viewset, 'filter_backends', ())
            if backend is not ModelFilterBackend
            and not issubclass(backend, DjangoFilterBackend)
        )),
    })
    
    return Class
