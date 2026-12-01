from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from bloomerp.filters.definition import Filter, FilterCondition

if TYPE_CHECKING:
    from django.contrib.contenttypes.models import ContentType


ROW_POLICY_DISALLOWED_FIELD_TYPE_IDS = {"Property"}


class PermissionMatch(Enum):
    """
    Enum representing the type of match for a permission.
    """
    ALL = "all"
    ANY = "any"


class PermissionScope(Enum):
    """
    Enum representing the scope of a permission.
    """
    GLOBAL = "global"
    FIELD = "field"
    ROW = "row"


@dataclass
class BloomerpPermissionDefinition:
    """
    A class to define a permission in the Bloomerp system.
    """
    name: str
    codename: str
    description: str
    scopes : list[PermissionScope] = None
    
    
class BloomerpPermission(Enum):
    """
    Enum representing the permissions in the Bloomerp system.
    Each permission is defined with a name, codename, description, and scopes.
    """
    ADD = BloomerpPermissionDefinition(
        name="Add",
        codename="add",
        description="Permission to add new records.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    CHANGE = BloomerpPermissionDefinition(
        name="Change",
        codename="change",
        description="Permission to change existing records.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    DELETE = BloomerpPermissionDefinition(
        name="Delete",
        codename="delete",
        description="Permission to delete records.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.ROW]
    )
    VIEW = BloomerpPermissionDefinition(
        name="View",
        codename="view",
        description="Permission to view records.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    EXPORT = BloomerpPermissionDefinition(
        name="Export",
        codename="export",
        description="Permission to export records.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    IMPORT = BloomerpPermissionDefinition(
        name="Import",
        codename="import",
        description="Permission to import records.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    BULK_ADD = BloomerpPermissionDefinition(
        name="Bulk Add",
        codename="bulk_add",
        description="Permission to add multiple records at once.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    BULK_CHANGE = BloomerpPermissionDefinition(
        name="Bulk Change",
        codename="bulk_change",
        description="Permission to change multiple records at once.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.FIELD, PermissionScope.ROW]
    )
    BULK_DELETE = BloomerpPermissionDefinition(
        name="Bulk Delete",
        codename="bulk_delete",
        description="Permission to delete multiple records at once.",
        scopes=[PermissionScope.GLOBAL, PermissionScope.ROW]
    )
    
    @classmethod
    def to_tuple(cls) -> tuple[str, ...]:
        """
        Returns a tuple of all permission codenames.
        """
        return tuple(permission.value.codename for permission in cls)

    @classmethod
    def scopes_for_model_codename(cls, codename: str, model_name: str) -> frozenset[PermissionScope]:
        """Resolve a model permission's declared scopes, retaining support for custom actions."""
        for permission in cls:
            if codename == f"{permission.value.codename}_{model_name}":
                return frozenset(permission.value.scopes)
        return frozenset(PermissionScope)


class RowPolicyRuleCondition(BaseModel):
    """Legacy input adapter; new code should construct FilterCondition instead."""
    application_field_id: Optional[int | str] = None
    operator: Optional[str] = None
    value: Optional[Any] = None
    field: Optional[str] = None

    @model_validator(mode="after")
    def validate_condition_shape(self):
        if self.field == "__all__" or self.application_field_id == "__all__":
            return self

        if self.application_field_id in (None, "") and self.field in (None, ""):
            raise ValueError("Missing application field id or field name in rule")
        if self.operator in (None, ""):
            raise ValueError("Missing operator")
        if self.value is None or self.value == "":
            raise ValueError("No value given")

        return self


class RowPolicyRuleContent(Filter):
    """A shared filter predicate with the grants that it enables.

    Empty AND/OR groups have exactly the same semantics as ordinary filters.
    Legacy condition objects are accepted only as migration input.
    """
    connector: Literal["AND", "OR"] = "AND"
    permissions: list[BloomerpPermission | str] = Field(default_factory=list)
    _legacy_content_type_ids: set[int] = PrivateAttr(default_factory=set)

    @model_validator(mode="wrap")
    @classmethod
    def normalize_legacy_conditions(cls, data, handler):
        from bloomerp.permissions.legacy import normalize_condition

        if isinstance(data, cls):
            return handler(data)
        normalized = dict(data)
        connector = normalized.get("connector", "AND")
        if connector not in {"AND", "OR"}:
            raise ValueError("Invalid filter connector")
        # Read rules saved during the earlier draft; never serialize this flag.
        old_match_all = normalized.pop("match_all", False)
        if not isinstance(old_match_all, bool):
            raise ValueError("Invalid legacy match_all flag")
        if old_match_all and normalized.get("conditions"):
            raise ValueError("An unconditional grant cannot also contain conditions")
        conditions, scopes, unconditional = [], set(), old_match_all
        for condition in normalized.get("conditions", []):
            condition, scope = normalize_condition(condition)
            if scope is not None:
                scopes.add(scope)
            if condition is None:
                unconditional = True
            else:
                conditions.append(condition)
        if unconditional:
            if connector == "OR" and conditions:
                raise ValueError("Rewrite mixed legacy __all__ OR rules as an explicit empty AND group")
            if not conditions:
                normalized["connector"] = "AND"
        normalized["conditions"] = conditions
        result = handler(normalized)
        result._legacy_content_type_ids = scopes
        return result


class AccessRule(BaseModel):
    row_permissions: list[RowPolicyRuleContent] = Field(default_factory=list)
    field_permissions: dict[str, list[BloomerpPermission | str]] = Field(default_factory=dict)


class PolicyContent(BaseModel):
    """Represent the grants stored together on an assignable model policy."""

    model_config = ConfigDict(extra="forbid")

    global_permissions: list[str] = Field(default_factory=list)
    access_rules: list[AccessRule] = Field(default_factory=list)


def validate_row_rule(content_type: "ContentType", rule: RowPolicyRuleContent) -> None:
    """Validate row filter paths, lookups and values against the policy model."""
    from django.core.exceptions import ValidationError

    from bloomerp.filters.compiler import resolve_condition
    from bloomerp.filters.resolver import FilterFieldResolver, resolve_lookup

    if rule._legacy_content_type_ids - {content_type.pk}:
        raise ValidationError("Field belongs to a different content type")
    model = content_type.model_class()
    if model is None:
        raise ValidationError("Policy content type has no installed model")
    resolver = FilterFieldResolver.for_model(model)
    for condition in rule.conditions:
        try:
            field, target = resolver.resolve(condition.field_path)
        except ValidationError as exc:
            raise ValidationError(f"Unknown field '{condition.field_path}'") from exc
        lookup = resolve_lookup(field, target, condition.lookup_id)
        if lookup.nested:
            raise ValidationError("A row condition requires a terminal lookup")
        if field.context.field_type.id in ROW_POLICY_DISALLOWED_FIELD_TYPE_IDS:
            raise ValidationError("Properties and one-to-many fields cannot be used in row policies")
        if condition.value != "$user" and condition.lookup_id != "equals_user":
            resolve_condition(condition, model=model)
