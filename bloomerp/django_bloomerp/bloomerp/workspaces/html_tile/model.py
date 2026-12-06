from typing import Self

from django import forms
from django.utils.translation import gettext_lazy as _
from pydantic import Field

from bloomerp.widgets.code_editor_widget import CodeEditorWidget
from bloomerp.workspaces.base import (
    BaseTileConfig,
    TileOperationDefinition,
    TileOperationHandler,
    TileOperationHandlerRespone,
)


class HtmlTileForm(forms.Form):
    """Edit the HTML source used to display the query results."""

    html = forms.CharField(
        label=_("HTML template"),
        required=False,
        strip=False,
        widget=CodeEditorWidget(language="html"),
        help_text=_("Use column aliases in a loop, e.g. {% for row in rows %}{{ row.name }}{% endfor %}."),
    )


class HtmlTileConfig(BaseTileConfig):
    """Display an HTML template with optional SQL result rows."""

    html: str = Field(default="", description="HTML template with rows available by column name.")
    query: str | None = Field(default=None, description="Optional read-only SQL query supplying rows.")

    @classmethod
    def get_default(cls) -> Self:
        """Start the builder with a blank HTML tile."""
        return cls()

    @classmethod
    def get_operation(cls, operation: str) -> TileOperationDefinition:
        """Resolve the builder operation that updates the tile contents."""
        return {"set_form": TileOperationDefinition(HtmlTileForm, SetHtmlTileHandler)}[operation]


class SetHtmlTileHandler(TileOperationHandler):
    """Apply the HTML builder form to the current tile configuration."""

    @staticmethod
    def handle(config: HtmlTileConfig, data: HtmlTileForm) -> TileOperationHandlerRespone:
        """Save the HTML source while retaining the query selected in the wizard."""
        if not data.is_valid():
            return TileOperationHandlerRespone(config, data.errors.as_text(), "error")
        config.html = data.cleaned_data["html"]
        return TileOperationHandlerRespone(config)
