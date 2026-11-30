"""Manage access control policies through the generated model serializer."""

from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from rest_framework.exceptions import ValidationError as ApiValidationError
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.serializers import BaseSerializer

from bloomerp.models.access_control.policy import Policy
from bloomerp.router import router
from bloomerp.views.api.generic.base import BaseModelApiView


class PolicyViewSet(BaseModelApiView):
    """Keep the staff-only policy routes and use the normal model serialization."""

    model = Policy
    permission_classes = [IsAuthenticated, IsAdminUser]

    def get_queryset(self) -> QuerySet[Policy]:
        """Return the policy definitions for this staff-only endpoint."""
        return Policy.objects.select_related("content_type")

    def perform_create(self, serializer: BaseSerializer) -> None:
        """Validate and store a new policy with server-managed audit fields."""
        self._save_definition(serializer)

    def perform_update(self, serializer: BaseSerializer) -> None:
        """Validate the revised document and store its update audit stamp."""
        self._save_definition(serializer)

    def _save_definition(self, serializer: BaseSerializer) -> None:
        """Apply shared definition validation before saving through the generated serializer."""
        instance: Policy | None = serializer.instance
        data = serializer.validated_data
        for item in data if isinstance(data, list) else [data]:
            self._normalize_definition(item, instance)
        stamps = {"updated_by": self.request.user}
        if instance is None:
            stamps["created_by"] = self.request.user
        serializer.save(**stamps)

    def _normalize_definition(self, data: dict[str, Any], instance: Policy | None) -> None:
        """Validate one definition and keep assignments and audit fields server-managed."""
        policy = Policy(
            pk=instance.pk if instance else None,
            content_type=data.get("content_type", instance.content_type if instance else None),
            content=data.get("content", instance.content if instance else {}),
        )
        policy._state.adding = instance is None
        try:
            if policy.content_type_id is None:
                raise ValidationError({"content_type": "This field is required."})
            policy.validate_definition(self.request.user)
        except ValidationError as exc:
            raise ApiValidationError(exc.message_dict) from exc

        for field in ("users", "groups", "created_by", "updated_by"):
            data.pop(field, None)
        data["content"] = policy.content


@router.register(path="", route_type="api_model", models=Policy, override=True)
class PolicyListApiView(PolicyViewSet):
    """Expose listing and creation of assigned policy definitions."""

    actions = {"get": "list", "post": "create"}


@router.register(path="", route_type="api_detail", models=Policy, override=True)
class PolicyDetailApiView(PolicyViewSet):
    """Expose retrieval and modification of an assigned policy definition."""

    actions = {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
