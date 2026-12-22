from typing import Self

from django import forms
from django.http import HttpRequest
from pydantic import Field

from bloomerp.models.forms.form import Form
from bloomerp.workspaces.base import BaseTileConfig


class FormTileConfig(BaseTileConfig):
    form_id: str = Field(
        description=(
            "UUID of an existing BloomERP form as a string. "
            "For a saved `Form` instance, use `form_id=str(form.pk)`."
        ),
    )

    @classmethod
    def get_default(cls) -> Self:
        """Start the editor without a selected form."""
        return cls(form_id="")

    def get_form_fields(self, request: HttpRequest) -> dict[str, forms.Field]:
        """Offer a form picker in place of a raw UUID."""
        return {"form_id": forms.ModelChoiceField(queryset=Form.objects.all(), label=Form._meta.verbose_name)}

    def apply_form(self, form: forms.Form) -> Self:
        """Store the selected form's UUID alongside the existing settings."""
        return type(self).model_validate({**self.model_dump(), "form_id": str(form.cleaned_data["form_id"].pk)})
