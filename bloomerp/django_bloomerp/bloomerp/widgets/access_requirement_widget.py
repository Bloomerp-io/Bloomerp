"""Edit portable access requirements in a single JSON form field."""

import json
from collections.abc import Mapping
from typing import Any

from django import forms


class AccessRequirementWidget(forms.Textarea):
    """Display model, global, row, and field requirements together."""

    template_name = "widgets/access_requirement_widget.html"

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        """Configure a compact editor that uses the layout form's input events."""
        super().__init__({"rows": 8, "spellcheck": "false", **(attrs or {})})
        self.attrs["class"] = f"{self.attrs.get('class', '')} font-mono".strip()

    def format_value(self, value: Any) -> str:
        """Pretty-print JSON and leave invalid input available for correction."""
        if value is None or value == "":
            return "{}"
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return value
        return json.dumps(value, indent=2, ensure_ascii=False)

    def value_from_datadict(
        self,
        data: Mapping[str, Any],
        files: Mapping[str, Any],
        name: str,
    ) -> Any:
        """Treat an explicitly cleared editor as an empty prerequisite object."""
        value = super().value_from_datadict(data, files, name)
        return "{}" if value == "" else value
