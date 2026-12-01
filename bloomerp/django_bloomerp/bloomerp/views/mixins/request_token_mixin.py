from django.http import HttpRequest

from bloomerp.tokens import RequestToken, get_token, issue_token, request_token_id


class RequestTokenMixin:
    """Issue an optional context after a view has authorized its record.

    Override `build_request_token()` when a view needs a session-bound
    context for layouts or actions. The detail view propagates it to
    subsequent component requests.

    <!--START_BLOOMERP_EXAMPLE title="Using the RequestTokenMixin to control layouts and access" kind="usage"-->
    Register this subclass as a Todo detail route to display a compact layout.
    The inherited detail view checks access to the record and its fields.

    ```python
    from bloomerp.models.definition import FieldLayout, LayoutItem, LayoutRow
    from bloomerp.tokens import DetailViewToken, RequestToken
    from bloomerp.views.generic.detail.overview import BloomerpDetailOverviewView


    class CompactTodoView(BloomerpDetailOverviewView):
        '''Display the Todo title with a compact detail layout.'''

        def build_request_token(self) -> RequestToken:
            '''Apply the compact layout and expose Activity in the detail sidebar.'''
            layout = FieldLayout(rows=[LayoutRow(columns=1, items=[LayoutItem(id="title")])])
            return RequestToken(detail_views={
                self.model: DetailViewToken(field_layout=layout, object_actions=["activity"]),
            })
    ```
    <!--END_BLOOMERP_EXAMPLE-->
    """

    request: HttpRequest

    def build_request_token(self) -> RequestToken | None:
        """Supply context for a new view when its subclass needs overrides."""
        return None

    def get_request_context_id(self) -> str | None:
        """Reuse the current context or make a newly issued context available during rendering."""
        if get_token(self.request) is not None:
            return request_token_id(self.request)
        token = self.build_request_token()
        if token is None:
            return None
        return issue_token(token, self.request, activate=True)
    
