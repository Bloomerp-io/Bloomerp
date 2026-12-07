from django.http import HttpRequest
from django.template import engines
from django.utils.html import escape, format_html
from django.utils.translation import gettext_lazy as _

from bloomerp.services.sql_services import SqlExecutor
from bloomerp.workspaces.base import BaseTileRenderer
from bloomerp.workspaces.html_tile.model import HtmlTileConfig


class HtmlTileRenderer(BaseTileRenderer):
    """Render the author's markup in a sandboxed frame inside the workspace."""

    @classmethod
    def render(cls, config: HtmlTileConfig, request: HttpRequest) -> str:
        """Render all rows returned by the viewer's query, or an empty list for static HTML."""
        template = engines["django"].from_string(config.html)
        rows = []
        if config.query and config.query.strip():
            rows = SqlExecutor(request.user).execute_query(config.query, paginate=False).rows
        document = template.render({"rows": rows, "current_user": request.user})
        return format_html(
            '<iframe sandbox referrerpolicy="no-referrer" class="w-full h-full" title="{}" srcdoc="{}"></iframe>',
            config.name or _("HTML tile"),
            escape(document),
        )
