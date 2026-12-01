"""Parse the rule document submitted by the policy editor."""

from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from pydantic import ValidationError as SchemaValidationError

from bloomerp.permissions.definition import PolicyContent


class PolicyContentField(forms.JSONField):
    """Accept a policy document for a form that supplies its model scope separately."""

    def to_python(self, value: Any) -> dict[str, Any]:
        """Parse JSON and verify its model, row and field grant structure."""
        document = super().to_python(value)
        try:
            content = PolicyContent.model_validate(document if document is not None else {})
        except SchemaValidationError as exc:
            raise ValidationError(str(exc), code="invalid") from exc
        if not content.global_permissions and (self.required or content.access_rules):
            raise ValidationError("Select at least one global permission.", code="required")
        return document if document is not None else {}
