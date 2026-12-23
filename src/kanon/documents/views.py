"""The current organisation's documents: list, upload, detail with passages, retry, download
and delete.

Every document is looked up by `public_id` on the organisation's own queryset, so another
organisation's identifier is a 404 (docs/ARCHITECTURE.md section 5). Changes go through
`kanon.documents.services`, which check the acting user's capability again.
"""

from typing import Any
from uuid import UUID

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from kanon.accounts.permissions import Capability, role_has_capability
from kanon.documents.errors import (
    DocumentsError,
    StoredFileAlteredError,
    StoredFileMissingError,
)
from kanon.documents.forms import UploadForm
from kanon.documents.models import Document
from kanon.documents.selectors import (
    can_be_read_again,
    documents_of_organisation,
    passages_of_document,
)
from kanon.documents.services.delete import delete
from kanon.documents.services.ingest import retry_ingestion
from kanon.documents.services.stored_file import open_intact
from kanon.documents.services.upload import upload
from kanon.web.mixins import RoleRequiredMixin
from kanon.web.posted_forms import posted_form_is_valid


class DocumentListView(RoleRequiredMixin, TemplateView):
    capability = Capability.READ
    template_name = "documents/list.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["documents"] = documents_of_organisation(self.organisation)
        context["can_upload"] = role_has_capability(self.role, Capability.UPLOAD)
        context["upload_form"] = UploadForm()
        return context


class UploadDocumentsView(RoleRequiredMixin, View):
    """Uploads each chosen file on its own: one refused file does not stop the others, and
    each outcome is reported as a message on the list."""

    capability = Capability.UPLOAD

    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        form = UploadForm(request.POST, request.FILES)
        if not posted_form_is_valid(request, form):
            return redirect("documents:list")
        for file in form.cleaned_data["chosen_files"]:
            try:
                document = upload(
                    self.organisation,
                    self.user,
                    file,
                    form.cleaned_data["title"],
                    form.cleaned_data["language"] or None,
                )
            except DocumentsError as error:
                messages.error(request, f"{file.name}: {error}")
            else:
                messages.success(request, _("Uploaded “%(title)s”.") % {"title": document.title})
        return redirect("documents:list")


class OrganisationDocumentMixin(RoleRequiredMixin):
    def document(self, document_id: UUID) -> Document:
        """A document of the current organisation; another organisation's is a 404."""
        return get_object_or_404(
            documents_of_organisation(self.organisation), public_id=document_id
        )


class DocumentIngestionView(OrganisationDocumentMixin, TemplateView):
    """The ingestion part of the detail page: the state, why it failed, and the passages.

    HTMX polls it while the document is queued or being read; the fragment it returns stops
    polling once the state is final. The retry action shows when the reading failed, or
    stopped without an outcome because the worker died.
    """

    capability = Capability.READ
    template_name = "documents/_ingestion.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        document = self.document(kwargs["document_id"])
        context["document"] = document
        context["passages"] = passages_of_document(document)
        context["can_upload"] = role_has_capability(self.role, Capability.UPLOAD)
        context["can_retry"] = context["can_upload"] and can_be_read_again(document)
        return context


class DocumentDetailView(DocumentIngestionView):
    """The whole page: the document's details around the ingestion part."""

    template_name = "documents/detail.html"


class RetryIngestionView(OrganisationDocumentMixin, View):
    capability = Capability.UPLOAD

    def post(self, request: HttpRequest, document_id: UUID) -> HttpResponseRedirect:
        document = self.document(document_id)
        try:
            retry_ingestion(document, self.user)
        except DocumentsError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("The document will be read again."))
        return redirect("documents:detail", document_id=document.public_id)


class DownloadDocumentView(OrganisationDocumentMixin, View):
    """The stored file, always as an attachment: the browser saves it and never renders it, so an
    uploaded file cannot run as a page of this site (docs/ARCHITECTURE.md section 10). A file that
    no longer has its upload hash is refused, with a message on the document's page."""

    capability = Capability.READ

    def get(self, request: HttpRequest, document_id: UUID) -> HttpResponseBase:
        document = self.document(document_id)
        try:
            stream = open_intact(document, self.user)
        except StoredFileMissingError as error:
            raise Http404(str(error)) from error
        except StoredFileAlteredError as error:
            messages.error(request, str(error))
            return redirect("documents:detail", document_id=document.public_id)
        response = FileResponse(
            stream,
            as_attachment=True,
            filename=document.original_filename,
            content_type=document.media_type,
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response


class DeleteDocumentView(OrganisationDocumentMixin, TemplateView):
    """A confirmation page on GET; the deletion on POST."""

    capability = Capability.UPLOAD
    template_name = "documents/confirm_delete.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context["document"] = self.document(kwargs["document_id"])
        return context

    def post(self, request: HttpRequest, document_id: UUID) -> HttpResponse:
        document = self.document(document_id)
        delete(document, self.user)
        messages.success(request, _("Deleted “%(title)s”.") % {"title": document.title})
        return redirect("documents:list")
