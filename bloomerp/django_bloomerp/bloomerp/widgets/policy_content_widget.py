"""Render the host and JSON form value for the policy rule editor."""

import json
from typing import Any

from django import forms
from django.urls import reverse


class PolicyContentWidget(forms.Widget):
    """Connect a policy document to the regular model form's content type field."""

    template_name = "widgets/policy_content_widget.html"

    def __init__(
        self,
        attrs: dict[str, Any] | None = None,
        *,
        field_name: str = "content",
        content_type_field: str = "content_type",
    ) -> None:
        """Set the policy and content type field names before applying any form prefix."""
        super().__init__(attrs)
        self.field_name = field_name
        self.content_type_field = content_type_field

    def format_value(self, value: Any) -> str:
        """Keep submitted JSON or serialize a stored policy document."""
        return value if isinstance(value, str) else json.dumps(value or {})

    def get_context(
        self, name: str, value: Any, attrs: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Provide the endpoint and sibling field name for loading the editor."""
        context = super().get_context(name, value, attrs)
        prefix = name.removesuffix(self.field_name)
        context["content_type_field"] = f"{prefix}{self.content_type_field}"
        context["editor_url"] = reverse("components_policy_content_editor")
        return context
