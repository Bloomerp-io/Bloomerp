from __future__ import annotations

from typing import TYPE_CHECKING

from django import forms
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from pydantic import Field

from bloomerp.widgets.code_editor_widget import CodeEditorWidget
from bloomerp.workspaces.base import BaseTileConfig

if TYPE_CHECKING:
    from bloomerp.views.mixins.wizard_mixin import WizardStep


class HtmlTileConfig(BaseTileConfig):
    """Display an HTML template with optional SQL result rows."""

    builder_template_name = "components/workspaces/tiles/builders/html.html"

    html: str = Field(default="", description="HTML template with rows available by column name.")
    query: str | None = Field(default=None, description="Optional read-only SQL query supplying rows.")

    @classmethod
    def get_builder_steps(cls) -> list[WizardStep]:
        """Allow static HTML or a query that supplies template rows."""
        from bloomerp.forms.workspaces import sql_query_step

        return [sql_query_step(cls, required=False, description=_("Leave the query blank for static HTML."))]

    def get_form_fields(self, request: HttpRequest) -> dict[str, forms.Field]:
        """Expose the HTML source while keeping the SQL in its own step."""
        return {
            "html": forms.CharField(
                label=_("HTML template"),
                required=False,
                strip=False,
                widget=CodeEditorWidget(language="html"),
                help_text=_("Use column aliases in a loop, e.g. {% for row in rows %}{{ row.name }}{% endfor %}."),
            ),
        }
