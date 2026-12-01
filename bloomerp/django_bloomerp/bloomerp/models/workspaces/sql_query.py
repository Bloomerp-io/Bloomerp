from copy import copy

from django.db import models
from django.http import HttpResponse
from django.utils.translation import gettext, gettext_noop
from django.utils.translation import gettext_lazy as _

from bloomerp.actions import OBJECT_ACTION_REGISTRY, ObjectActionDefinition
from bloomerp.actions.definition import ObjectActionContext
from bloomerp.dataviews.table.config import TableDataView
from bloomerp.model_fields.code_field import CodeField
from bloomerp.models import BloomerpModel
from bloomerp.models.definition import (
    ApiSettings,
    BloomerpModelConfig,
    DetailViewSettings,
    FieldLayout,
    LayoutItem,
    LayoutRow,
    ModelViewSettings,
)
from bloomerp.utils.sql import SqlQueryExecutor


class SqlQuery(BloomerpModel):
    """
    A model to store SQL queries that can be used in Widgets
    """
    class Meta(BloomerpModel.Meta):
        managed = True
        db_table = 'sql_query'
        verbose_name = _('SQL Query')
        verbose_name_plural = _('SQL Queries')
        permissions = [
            ('execute_sql_query', 'Can execute SQL queries')
            # Maybe add more permissions here corresponding to the actions that can be performed on the query
        ]
    
    bloomerp_config = BloomerpModelConfig(
        model_view_settings=ModelViewSettings(
            default_dataviews=[
                TableDataView(
                    name=gettext_noop("SQL queries"),
                    display_fields=["name", "datetime_updated"],
                    sort_field="name",
                )
            ]
        ),
        detail_view_settings=DetailViewSettings(
            layouts=[
                FieldLayout(
                    rows=[
                        LayoutRow(
                            columns=1,
                            title=gettext_noop("Query"),
                            items=[LayoutItem(id="name"), LayoutItem(id="query")],
                        )
                    ]
                )
            ]
        ),
        api_settings=ApiSettings(
            enable_auto_generation=True,
        ),
    )
    
    
    name = models.CharField(max_length=255, verbose_name=_("Name"))
    query = CodeField(language='sql', help_text=_("SQL Query to execute"), verbose_name=_("Query"))

    # String fields
    search_fields = ['name']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Initialize the query executor
        if self.pk is not None:
            self.executor = SqlQueryExecutor(
                cache_time=60,
                cache_id= str(self.pk) + self.name 
            )
        else:
            self.executor = SqlQueryExecutor()
    
    def is_safe(self):
        '''
        Check if the query is a SELECT statement
        '''
        return self.executor.is_safe(self.query)
    
    def __str__(self):
        return self.name


def can_execute_saved_query(context: ObjectActionContext) -> bool:
    """Show Execute to users who can run SQL and read this record's query field."""
    from bloomerp.permissions.definition import BloomerpPermission
    from bloomerp.permissions.manager import UserPolicyManager

    user = context.request.user
    return (
        context.model is SqlQuery
        and user.has_perm("bloomerp.execute_sql_query")
        and UserPolicyManager(user).has_access_to_object(
            context.object, BloomerpPermission.VIEW, fields=["query"],
        )
    )


def execute_saved_query(context: ObjectActionContext) -> HttpResponse:
    """Return the existing SQL results component for the selected saved query."""
    from bloomerp.components.workspaces.tiles.execute_sql_query import execute_sql_query

    request = copy(context.request)
    request.GET = request.GET.copy()
    request.GET["query_id"] = str(context.object.pk)
    return execute_sql_query(request)


OBJECT_ACTION_REGISTRY.register(
    "execute_sql_query",
    ObjectActionDefinition(
        models=SqlQuery,
        id="execute_sql_query",
        label=gettext_noop("Execute"),
        icon="fa-solid fa-play",
        description="Execute the saved SQL query and show its results.",
        method="GET",
        is_visible=can_execute_saved_query,
        execute=execute_saved_query,
        get_button_attrs=lambda context: {
            "hx-target": "#bloomerp-general-use-modal-body",
            "hx-push-url": "false",
            "bloomerp-open-modal": "bloomerp-general-use-modal",
            "bloomerp-set-modal-title-for": "bloomerp-general-use-modal",
            "bloomerp-set-modal-title-to": gettext("Query results"),
            "bloomerp-set-modal-size-to": "xl",
        },
    ),
)
