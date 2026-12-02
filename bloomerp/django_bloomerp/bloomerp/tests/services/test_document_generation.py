"""Real PDF pagination through the current and legacy document services."""

from io import BytesIO

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from PyPDF2 import PdfReader

from bloomerp.models import DocumentTemplate, FileNode
from bloomerp.services.document_services import DocumentTemplateService
from bloomerp.tests.base import BaseBloomerpTestCaseWithModels
from bloomerp.utils.document_templates import DocumentController


class TestDocumentGeneration(BaseBloomerpTestCaseWithModels):
    """Ensure every document-generation entry point uses semantic pagination."""

    auto_create_customers = False

    def extendedSetup(self) -> None:
        """Persist a reusable template containing template variables and a break."""
        self.template = DocumentTemplate.objects.create(
            name="Page break integration",
            template=(
                '<p>Before {{ vars.reference }}</p>'
                '<div data-document-template-page-break="true"></div>'
                '<p>After {{ vars.reference }}</p>'
            ),
            free_variables=[{"slug": "reference", "label": "Reference", "type": "text"}],
            include_page_numbers=False,
        )

    def assert_page_break_pdf(self, pdf_bytes: bytes) -> None:
        """Check the final rendered PDF rather than HTML or a mocked renderer call."""
        self.assertEqual(
            [page.extract_text().strip() for page in PdfReader(BytesIO(pdf_bytes)).pages],
            ["Before Example", "After Example"],
        )

    def test_document_service_renders_variables_across_pages(self) -> None:
        """Generate a fresh document through the validated form-based service."""
        service = DocumentTemplateService(self.template, self.admin_user)
        form = service.get_form()(data={"reference": "Example"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assert_page_break_pdf(service.generate(form))

    def test_model_generates_pdf_with_records_and_defaults(self) -> None:
        """Render the primary and additional records together with a default variable."""
        template_type = ContentType.objects.get_for_model(DocumentTemplate)
        self.template.content_types.set([template_type, ContentType.objects.get_for_model(ContentType)])
        self.template.template = (
            "<p>{{ object.name }} / {{ document_template.name }} / "
            "{{ content_type.model }} / {{ vars.reference }}</p>"
        )
        self.template.free_variables[0]["default"] = "Example"
        pdf = self.template.generate(objects=[template_type, self.template])
        text = PdfReader(BytesIO(pdf)).pages[0].extract_text()
        self.assertEqual(" ".join(text.split()), "Page break integration / Page break integration / documenttemplate / Example")

    def test_model_validates_and_renders_free_variables(self) -> None:
        """Report missing required variables and render the supplied value across pages."""
        self.template.free_variables[0]["required"] = True
        with self.assertRaises(ValidationError) as error:
            self.template.generate()
        self.assertEqual(error.exception.error_dict["reference"][0].code, "required")
        self.assert_page_break_pdf(self.template.generate(values={"reference": "Example"}))

    def test_persist_file_links_template_and_each_content_type(self) -> None:
        """Read the stored PDF and verify that both rendered records have file references."""
        source = DocumentTemplate.objects.create(name="Source record")
        source_type = ContentType.objects.get_for_model(source)
        self.template.content_types.set([source_type, ContentType.objects.get_for_model(ContentType)])
        self.template.template = "<p>{{ content_type.model }} / {{ document_template.name }}</p>"
        file = self.template.generate(objects=[source_type, source], persist_file=True, user=self.admin_user)
        self.assertIsInstance(file, FileNode)
        self.addCleanup(file.content.storage.delete, file.content.name)
        self.assertEqual(file.created_by, self.admin_user)
        with file.content.open("rb") as stream:
            self.assertEqual(PdfReader(stream).pages[0].extract_text().strip(), "documenttemplate / Source record")
        self.assertCountEqual(
            file.references.values_list("content_type_id", "object_id"),
            [(ContentType.objects.get_for_model(obj).pk, str(obj.pk)) for obj in (self.template, source, source_type)],
        )

    def test_incomplete_or_duplicate_objects_cannot_persist(self) -> None:
        """Reject ambiguous or missing root records before writing any file."""
        source_type = ContentType.objects.get_for_model(self.template)
        self.template.content_types.set([source_type, ContentType.objects.get_for_model(ContentType)])
        for objects in ([source_type], [self.template, source_type, source_type]):
            with self.assertRaises(ValidationError):
                self.template.generate(objects=objects, persist_file=True)
        with self.assertRaises(ValidationError) as error:
            self.template.generate(objects=[self.template], values={"contenttype": source_type.pk}, persist_file=True)
        self.assertIn("values", error.exception.error_dict)
        self.assertFalse(DocumentTemplateService(self.template).get_files().exists())

    def test_legacy_controller_preview_renders_page_breaks(self) -> None:
        """Keep the legacy preview path aligned with service-generated PDFs."""
        controller = DocumentController(user=self.admin_user)
        preview = controller.create_preview_document(
            self.template, {"vars": {"reference": "Example"}}
        )
        self.assert_page_break_pdf(preview.read())

    def test_legacy_controller_generation_renders_page_breaks(self) -> None:
        """Generate a fresh legacy document with the same page boundaries."""
        controller = DocumentController(user=self.admin_user)
        document = controller.create_document(
            self.template, None, free_variables={"reference": "Example"}, persist=False
        )
        self.assert_page_break_pdf(document.read())
