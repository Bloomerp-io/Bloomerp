import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from django.forms import ModelChoiceField
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext, gettext_noop
from pydantic import BaseModel

from bloomerp.actions import OBJECT_ACTION_REGISTRY, ObjectActionDefinition
from bloomerp.actions.builtins import modal_action_attrs
from bloomerp.actions.definition import ObjectActionContext
from bloomerp.dataviews.table.config import TableDataView
from bloomerp.model_fields.code_field import CodeField
from bloomerp.model_fields.text_editor_field import TextEditorField
from bloomerp.models import BloomerpModel, FieldLayout, LayoutItem, LayoutRow
from bloomerp.models.application_field import ApplicationField
from bloomerp.models.definition import (
    BloomerpModelConfig,
    DetailViewSettings,
    ModelViewSettings,
)
from bloomerp.models.document_templates.document_template_header import (
    DocumentTemplateHeader,
)
from bloomerp.models.document_templates.document_template_styling import (
    DocumentTemplateStyling,
)
from bloomerp.modules.file_management import FileManagement

if TYPE_CHECKING:
    from bloomerp.models.files.file_node import FileNode
    from bloomerp.models.users.user import AbstractBloomerpUser


def can_generate_document(context: ObjectActionContext) -> bool:
    """Expose generation in dataviews embedded on a source record."""
    if not isinstance(context.object, DocumentTemplate) or context.dataview is None:
        return False
    return bool(
        context.dataview.component_args.get("document_content_type_id")
        and context.dataview.component_args.get("document_object_id")
    )


def generate_document_url(context: ObjectActionContext) -> str:
    """Open the selected template with the embedding record already selected."""
    url = reverse("components_generate_document_template", kwargs={"id": context.object.pk})
    args = context.dataview.component_args if context.dataview is not None else {}
    params = urlencode({field: args[f"document_{field}"] for field in ("content_type_id", "object_id")})
    return f"{url}?{params}"


class PageSize(models.TextChoices):
    A4 = "A4", _("A4")
    LETTER = "Letter", _("Letter")
    A3 = "A3", _("A3")


class Orientation(models.TextChoices):
    PORTRAIT = "portrait", _("Portrait")
    LANDSCAPE = "landscape", _("Landscape")


class FreeVariableChoice(BaseModel):
    value: str
    label: str


DEFAULT_CSS = """
p {
    font-size: 11pt;
    line-height: 1.5;
    margin: 0 0 8pt 0;
}
p:last-child {
    margin-bottom: 0;
}
h1 {
    font-size: 24px;
    font-weight: bold;
}
h2 {
    font-size: 20px;
    font-weight: bold;
}
h3 {
    font-size: 18px;
    font-weight: bold;
}
ul {
    list-style-type: disc;
    margin-left: 20px;
}
ol {
    list-style-type: decimal;
    margin-left: 20px;
}
table {
    border-collapse: collapse;
    width: 100%;
}
th, td {
    border: 1px solid black;
    padding: 8px;
    text-align: left;
}

"""


class FreeVariableConfig(BaseModel):
    slug: str
    label: str
    type: str
    required: bool = False
    help_text: str | None = None
    default: Any = None
    choices: list[FreeVariableChoice] = []

    @property
    def normalized_slug(self) -> str:
        return re.sub(r"[^a-zA-Z0-9_]", "_", self.slug.strip()).strip("_").lower()

    def as_json(self) -> dict[str, Any]:
        data = self.model_dump()
        data["slug"] = self.normalized_slug
        return data


class DocumentTemplate(BloomerpModel):
    class Meta(BloomerpModel.Meta):
        verbose_name = _("Document Template")
        verbose_name_plural = _("Document Templates")
        managed = True
        db_table = "bloomerp_document_template"

    bloomerp_config = BloomerpModelConfig(
        module=FileManagement,
        icon="fa fa-lines",
        description=gettext_noop("A text based template that can be re-used to generate PDF's, Emails, ..."),
        model_view_settings=ModelViewSettings(
            create_redirect_url_name="document_templates_detail_builder",
            default_dataviews=[
                TableDataView(
                    name=gettext_noop("Document templates"),
                    display_fields=[
                        "name",
                        "page_size",
                        "page_orientation",
                        "include_page_numbers",
                        "datetime_updated",
                    ],
                    sort_field="name",
                )
            ],
        ),
        detail_view_settings=DetailViewSettings(
            layouts=[
                FieldLayout(
                    rows=[
                        LayoutRow(
                            columns=2,
                            title=gettext_noop("Core Details"),
                            items=[
                                LayoutItem(id="name"),
                                LayoutItem(id="include_page_numbers"),
                                LayoutItem(id="page_orientation"),
                                LayoutItem(id="page_size"),
                                LayoutItem(id="page_margin"),
                            ],
                        )
                    ]
                )
            ],
        ),
    )
    avatar = None

    default_signature_layout = models.ForeignKey(
        "bloomerp.SignatureLayout",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_for_document_templates",
        verbose_name=_("Default signature layout"),
        help_text=_("Optional reusable placements for PDFs generated from this template."),
    )

    name = models.CharField(
        max_length=100,
        help_text=_("Name of the document template."),
        verbose_name=_("Name"),
    )  # Name of the document template
    template = TextEditorField(
        default="Hello world",
        help_text=_("Content of the template, including the variables."),
        blank=True,
        null=False,
        verbose_name=_("Template"),
    )  # Content of the template, including the variables
    content_types = models.ManyToManyField(
        ContentType,
        blank=True,
        help_text=_(
            "Root object types that can be used as variables in the document template."
        ),
        related_name="document_templates",
        verbose_name=_("Content Types"),
    )
    free_variables = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("Free Variables"),
    )
    template_header: DocumentTemplateHeader = models.ForeignKey(
        "DocumentTemplateHeader",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text=_("Header of the document template."),
        verbose_name=_("Template Header"),
    )  # Foreign key to the document template header
    footer = models.TextField(
        help_text=_("Footer content of the document template."),
        blank=True,
        null=True,
        verbose_name=_("Footer"),
    )
    page_orientation = models.CharField(
        max_length=10,
        default="portrait",
        help_text=_("Orientation of the document template."),
        choices=Orientation.choices,
        verbose_name=_("Page Orientation"),
    )  # Orientation of the document template
    page_size = models.CharField(
        max_length=10,
        default="A4",
        help_text=_("Size of the document template."),
        choices=PageSize.choices,
        verbose_name=_("Page Size"),
    )
    page_margin = models.FloatField(
        default=1.0,
        help_text=_("Margin of the document template in inches."),
        verbose_name=_("Page Margin"),
    )  # Margin of the document template in inches
    include_page_numbers = models.BooleanField(
        default=True,
        help_text=_("Signifies whether the page numbers are included or not."),
        verbose_name=_("Include Page Numbers"),
    )

    # STYLING
    style_sets = models.ManyToManyField(
        DocumentTemplateStyling,
        blank=True,
        help_text=_("Styling sets that can be applied to the document template."),
        related_name="document_templates",
        verbose_name=_("Style Sets"),
    )
    custom_styling = CodeField(
        language="css",
        default=DEFAULT_CSS,
        blank=True,
        help_text=_("Custom CSS styling for the document template."),
        verbose_name=_("Custom Styling"),
    )

    def __str__(self):
        return self.name

    def get_combined_styling(self) -> str:
        styles = [self.custom_styling or ""]
        if self.pk:
            styles.extend(
                style_set.styling or ""
                for style_set in self.style_sets.all().order_by("name", "pk")
            )
        return "\n\n".join(style.strip() for style in styles if style and style.strip())

    def get_related_content_types(model):
        related_content_types = [ContentType.objects.get_for_model(model)]
        return related_content_types

    @property
    def model_variable(self):
        """
        Backwards-compatible primary content type for older generation paths.
        New builder logic should use content_types instead.
        """
        if self._state.adding:
            return getattr(self, "_unsaved_model_variable", None)
        return self.content_types.order_by("app_label", "model").first()

    @model_variable.setter
    def model_variable(self, value):
        if not self._state.adding:
            self.content_types.set([value] if value else [])
        else:
            self._unsaved_model_variable = value

    @property
    def model_variable_id(self):
        content_type = self.model_variable
        return content_type.pk if content_type else None

    def get_template_content_types(self):
        if not self._state.adding:
            return self.content_types.all().order_by("app_label", "model")
        content_types = getattr(self, "_unsaved_content_types", None)
        if content_types is not None:
            content_type_ids = [
                content_type.pk
                for content_type in content_types
                if content_type is not None
            ]
            return ContentType.objects.filter(pk__in=content_type_ids).order_by(
                "app_label", "model"
            )
        content_type = getattr(self, "_unsaved_model_variable", None)
        if content_type is not None:
            return ContentType.objects.filter(pk=content_type.pk)
        return ContentType.objects.none()

    @property
    def application_fields(self):
        """
        Returns a queryset of ApplicationField that are related to the content types of the document template.
        """
        content_types = self.get_template_content_types()
        if not content_types.exists():
            return ApplicationField.objects.none()
        return ApplicationField.objects.filter(content_type__in=content_types)

    def get_free_variable_configs(self) -> list[FreeVariableConfig]:
        configs: list[FreeVariableConfig] = []
        for raw_config in self.free_variables or []:
            if not isinstance(raw_config, dict):
                continue
            try:
                config = FreeVariableConfig(**raw_config)
            except Exception:
                continue
            if not config.normalized_slug:
                continue
            configs.append(config)
        return configs

    def set_free_variable_configs(self, configs: list[FreeVariableConfig]) -> None:
        self.free_variables = [config.as_json() for config in configs]

    def get_free_variable_slugs(self) -> set[str]:
        return {config.normalized_slug for config in self.get_free_variable_configs()}

    def generate(
        self,
        objects: Iterable[models.Model] = (),
        *,
        values: Mapping[str, Any] | None = None,
        persist_file: bool = False,
        user: "AbstractBloomerpUser | None" = None,
    ) -> "bytes | FileNode":
        """Render PDF bytes or persist a FileNode linked to the template and its source records.

        Pass one saved record per configured content type in objects.
        The generation form sets {{ object }} to its first root record in
        content-type order. Supply free variables by slug in values.
        Omitted free variables use their defaults.
        Set persist_file=True to save the PDF, optionally attributing it to user.
        Invalid inputs raise ValidationError with errors keyed by field name.
        """
        from bloomerp.services.document_services import DocumentTemplateService

        if persist_file and self._state.adding:
            raise ValidationError("Save the template before persisting a document.")
        service = DocumentTemplateService(self, user)
        form_class = service.get_form()
        if values and values.keys() & set(form_class.variable_field_names):
            raise ValidationError({"values": "Pass source records in objects."})
        data = {
            name: field.initial for name, field in form_class.base_fields.items()
            if field.initial is not None
        }
        data.update(values or {})
        for obj in objects:
            content_type = ContentType.objects.get_for_model(obj)
            name = content_type.model
            field = form_class.base_fields.get(name)
            if not isinstance(field, ModelChoiceField) or field.queryset.model is not content_type.model_class():
                raise ValidationError({"objects": f"No available template input for {content_type}."})
            if name in data or obj._state.adding:
                raise ValidationError({name: "Supply one saved record for this content type."})
            data[name] = obj.pk
        form = form_class(data=data, allow_persist=False)
        if not form.is_valid():
            raise ValidationError(form.errors.as_data())
        pdf = service.generate(form)
        if persist_file:
            return service.create_file(pdf, objects=form.objects)
        return pdf

OBJECT_ACTION_REGISTRY.register(
    "generate-document",
    ObjectActionDefinition(
        models=DocumentTemplate,
        id="generate-document",
        label=gettext_noop("Generate document"),
        icon="fa-solid fa-file",
        description="Open generation with the embedding record selected.",
        is_visible=can_generate_document,
        get_button_attrs=lambda context: modal_action_attrs(
            generate_document_url(context), gettext("Generate template"), size="full",
        ),
    ),
)
