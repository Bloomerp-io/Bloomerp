"""Common model settings for server-managed integration records."""

from collections.abc import Iterable
from typing import Any, ClassVar

from django.db import models, router

from bloomerp.models.base_bloomerp_model import BloomerpModel
from bloomerp.models.definition import (
    ActivityLogSettings,
    ApiSettings,
    BloomerpModelConfig,
    SearchSettings,
)


class IntegrationOwnershipQuerySet(models.QuerySet):
    """Keep grant ownership and the connection uniqueness columns consistent on writes."""

    ownership_fields: ClassVar[frozenset[str]] = frozenset(
        {"integration_id", "owner", "owner_id", "grant", "grant_id"}
    )

    def update(self, **kwargs: Any) -> int:
        """Allow ordinary column updates while reserving ownership changes for validated saves."""
        if self.ownership_fields & kwargs.keys():
            raise TypeError(
                "Integration ownership fields require an individual save()."
            )
        return super().update(**kwargs)

    def bulk_create(
        self,
        objs: Iterable[models.Model],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: list[str] | None = None,
        unique_fields: list[str] | None = None,
    ) -> list[models.Model]:
        """Prepare ownership for every insert and keep an upsert from transferring ownership."""
        if update_conflicts and self.ownership_fields.intersection(update_fields or ()):
            raise TypeError(
                "Integration ownership fields require an individual save()."
            )
        rows = list(objs)
        database = self._db or router.db_for_write(self.model, **self._hints)
        for row in rows:
            row.prepare_ownership(database)
        return super().bulk_create(
            rows,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=update_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )


class IntegrationModel(BloomerpModel):
    """Keep authorization records outside generated APIs, search and activity logs."""

    avatar = None
    bloomerp_config = BloomerpModelConfig(
        is_internal=True,
        api_settings=ApiSettings(enable_auto_generation=False),
        activity_log_settings=ActivityLogSettings(enabled=False),
        string_search_settings=SearchSettings(
            allow_global_search=False, include_search_routes=False
        ),
    )

    class Meta(BloomerpModel.Meta):
        abstract = True
        default_permissions = ()
