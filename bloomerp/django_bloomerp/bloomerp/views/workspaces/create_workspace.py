import json

from django import forms
from django.http import HttpResponse
from django.shortcuts import redirect
from django.views.generic.edit import FormView
from django_htmx.http import HttpResponseLocation

from bloomerp.models.workspaces.workspace import Workspace
from bloomerp.modules.definition import MODULE_REGISTRY
from bloomerp.router import router
from bloomerp.views.base import BaseBloomerpView


def _module_choice_label(module) -> str:
    lineage = MODULE_REGISTRY.get_lineage(module.full_id or module.id)
    return (
        " / ".join(item.localized_name for item in lineage)
        if lineage
        else module.localized_name
    )


def _build_module_choices():
    return [("", "General workspace")] + [
        (module.full_id or module.id, _module_choice_label(module))
        for module in sorted(MODULE_REGISTRY.get_all().values(), key=lambda item: (item.depth, item.route_path or item.id))
    ]


class CreateWorkspaceForm(forms.Form):
    name = forms.CharField(
        max_length=255,
        widget=forms.TextInput(attrs={"class": "input", "placeholder": "Workspace name"}),
    )
    module_id = forms.ChoiceField(
        required=False,
        choices=[],
        widget=forms.Select(attrs={"class": "input", "data-workspace-module-select": "true"}),
    )
    generate_default = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "checkbox"}),
    )

    def __init__(self, *args, fixed_module_id: str | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fixed_module_id = fixed_module_id or None
        self.fields["module_id"].choices = _build_module_choices()
        effective_module_id = self.fixed_module_id or self.data.get("module_id") or self.initial.get("module_id") or ""
        self.initial.setdefault("module_id", effective_module_id)

    def clean(self):
        cleaned_data = super().clean()
        module_id = self.fixed_module_id or cleaned_data.get("module_id") or None
        if module_id and MODULE_REGISTRY.get(module_id) is None:
            self.add_error("module_id", "Invalid module selection.")
        cleaned_data["module_id"] = module_id
        cleaned_data["generate_default"] = bool(cleaned_data.get("generate_default")) and bool(module_id)
        return cleaned_data


@router.register(
    path="create",
    name="Create {model}",
    url_name="add",
    description="Create a new object from {model}",
    route_type="model",
    models=[Workspace],
    override=True,
)
class CreateWorkspaceView(BaseBloomerpView, FormView):
    model = Workspace
    template_name = "views/workspaces/create_workspace_view.html"
    form_class = CreateWorkspaceForm

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        fixed_module_id = self.get_fixed_module_id()
        ctx["url"] = self.request.get_full_path()
        ctx["fixed_module_id"] = fixed_module_id or ""
        ctx["show_module_field"] = not fixed_module_id
        ctx["module_choices_json"] = json.dumps(
            [{"id": module.id, "label": _module_choice_label(module)} for module in MODULE_REGISTRY.get_all().values()]
        )
        return ctx

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["fixed_module_id"] = self.get_fixed_module_id()
        return kwargs

    def form_valid(self, form: CreateWorkspaceForm) -> HttpResponse:
        """Create the workspace and open it in the main content area."""
        module_id = form.cleaned_data.get("module_id") or None

        workspace = Workspace.objects.create(
            user=self.request.user,
            name=form.cleaned_data["name"],
            module_id=module_id,
            selected=False,
            layout={"rows": [{"title": None, "columns": 4, "items": []}]},
        )

        workspace_url = workspace.get_absolute_url()
        if self.request.htmx:
            return HttpResponseLocation(workspace_url, target=f"#{self.htmx_main_target}")
        return redirect(workspace_url)

    def get_htmx_include_addendum(self):
        if self.request.htmx and self.request.htmx.target != "main-content":
            return False
        return super().get_htmx_include_addendum()

    def has_permission(self):
        return True

    def get_fixed_module_id(self) -> str | None:
        return self.request.GET.get("module_id") or None
