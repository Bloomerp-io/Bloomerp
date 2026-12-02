from functools import cached_property
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView

from bloomerp.models.workspaces.workspace import Workspace
from bloomerp.modules.definition import MODULE_REGISTRY
from bloomerp.permissions.definition import BloomerpPermission
from bloomerp.permissions.manager import UserPolicyManager
from bloomerp.router import router
from bloomerp.services.preference_services import PreferenceManager
from bloomerp.views.workspaces.base import BaseWorkspaceView


@router.register(
    path="/",
    name='{module}',
    description='The homepage for the {module} module.',
    route_type='module',
    modules="__all__"
)
class BloomerpModuleHomeView(BaseWorkspaceView, TemplateView):
    def has_permission(self) -> bool:
        """Allow users who can view a model in this module or its descendants."""
        if self.request.user.is_superuser:
            return True
        
        manager = UserPolicyManager(self.request.user)
        accessible_models = manager.get_accessible_models(BloomerpPermission.VIEW)
        models = MODULE_REGISTRY.get_models_for_module(self.get_module_id(), include_descendants=True)
        return any(model in accessible_models for model in models)

    def get_visible_workspaces(self):
        module_id = self.get_module_id()
        return PreferenceManager(self.request.user).get_available(
            Workspace,
            {"module_id": module_id},
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Include the current workspace and whether the module provides defaults."""
        context = super().get_context_data(**kwargs)
        context.update(self.get_workspace_template_context())
        context["has_default_workspaces"] = self.has_default_workspaces()
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Create configured workspaces and render the selected one for HTMX."""
        if request.POST.get("action") == "create_default" and self.has_default_workspaces():
            self.get_workspace()
            if not request.htmx:
                return redirect(request.path)

        return self.get(request, *args, **kwargs)

    def has_default_workspaces(self) -> bool:
        """Return whether this module declares workspace layouts."""
        return bool(self.module and self.module.workspaces)

    def get_module_id(self) -> str | None:
        """Use the same qualified scope as the module and tile registries."""
        return (self.module.full_id or self.module.id) if self.module else None

    def get_workspace(self) -> Workspace | None:
        """Share the selected workspace across all layout and tile lookups in this request."""
        return self._selected_workspace

    @cached_property
    def _selected_workspace(self) -> Workspace | None:
        """Initialize declared layouts on first visit, preserving the user's selection."""
        user = self.request.user
        manager = PreferenceManager(user)
        scope = {"module_id": self.get_module_id()}
        workspace = manager.get_or_create_selected(Workspace, scope, force_create=False)
        if workspace is not None or not self.has_default_workspaces():
            return workspace

        # On simultaneous first visits there is no workspace row to lock yet.
        with transaction.atomic():
            get_user_model()._default_manager.select_for_update().only("pk").get(pk=user.pk)
            return manager.get_or_create_selected(Workspace, scope)
