"""Create a Todo linked to the current record."""

from django.http import HttpResponse, QueryDict
from django.urls import reverse
from django.utils.translation import gettext_noop

from bloomerp.actions.builtins import can_add_model, request_for_form_view
from bloomerp.actions.definition import ObjectActionContext, ObjectActionDefinition


def can_create_todo(context: ObjectActionContext) -> bool:
    """Offer the action where linked Todos are supported and the user can add them."""
    from bloomerp.models.project_management.todo import Todo

    return context.model._meta.model_name not in {"todo", "initiative"} and can_add_model(
        context.request, Todo,
    )


def open_todo_form(context: ObjectActionContext) -> HttpResponse:
    """Return the linked Todo form without mutating the action's request."""
    from bloomerp.components.todos.create_todo_for_object import create_todo_for_object

    if not can_create_todo(context):
        return HttpResponse(status=403)
    kwargs = {"content_type_id": context.content_type.pk, "object_id": str(context.object.pk)}
    path = reverse("components_create_todo_for_object", kwargs=kwargs)
    return create_todo_for_object(request_for_form_view(context.request, path, QueryDict()), **kwargs)


def todo_modal_attrs(_context: ObjectActionContext) -> dict[str, str | bool]:
    """Open the linked Todo form in the detail Todo modal."""
    return {
        "hx-target": "#detail-todo-modal-body",
        "hx-animation": True,
        "hx-push-url": "false",
        "bloomerp-open-modal": "detail-todo-modal",
    }


CREATE_TODO_ACTION = ObjectActionDefinition(
    id="create-todo",
    methods=("GET",),
    label=gettext_noop("Create Todo"),
    description="Open a Todo form with the current record as its linked object.",
    icon="fa fa-list-check",
    shortcut="d then t",
    is_visible=can_create_todo,
    execute=open_todo_form,
    get_button_attrs=todo_modal_attrs,
)
