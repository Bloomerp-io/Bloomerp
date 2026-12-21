from typing import Self

from django.http import HttpRequest
from pydantic import Field

from bloomerp.workspaces.base import BaseTileConfig
from bloomerp.workspaces.dataview_tile.form import DataViewTileForm


class DataViewTileConfig(BaseTileConfig):
    content_type_id: int | None = None
    list_view_preference_id: int | None = None
    actions: list[str] | None = None
    initial_query_params: dict[str, object] = Field(
        default_factory=dict,
        description="Query parameters applied when the data view tile is rendered.",
    )

    def get_form(self, request: HttpRequest, *, bound: bool = False) -> DataViewTileForm:
        """Build the dependent fields and limit choices to those available to the viewer."""
        return DataViewTileForm(
            user=request.user, initial=self.model_dump(),
            data=request.POST if bound else None, files=request.FILES if bound else None,
        )

    def apply_form(self, form: DataViewTileForm) -> Self:
        """Store selected objects by primary key and keep the serialized filters."""
        values = form.cleaned_data
        preference = values["list_view_preference_id"]
        return type(self).model_validate({
            **self.model_dump(),
            "content_type_id": values["content_type_id"].pk,
            "list_view_preference_id": preference.pk if preference else None,
            "actions": values["actions"],
            "initial_query_params": values["initial_query_params"],
        })


def dataview_tile_filter_fields_factory(config):
    from django.contrib.contenttypes.models import ContentType
    from bloomerp.filters.utils import application_fields_to_filter_field_groups
    from bloomerp.models.application_field import ApplicationField

    if config.content_type_id is None:
        return []
    content_type = ContentType.objects.get(pk=config.content_type_id)
    model = content_type.model_class()
    if model is None:
        return []
    return [field for group in application_fields_to_filter_field_groups(
        ApplicationField.get_for_model(model),
    ) for field in group.fields]
