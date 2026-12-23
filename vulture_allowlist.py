# Names vulture reports as unused that are used in a way it cannot see.
#
# Every entry needs a reason on its own line: what uses the name, and why vulture cannot see
# that use. An entry without a reason is a review finding. Prefer deleting the dead code.

from kanon.accounts import admin, login_throttle, managers, middleware, models, scoping
from kanon.accounts import apps as accounts_apps
from kanon.accounts import forms as accounts_forms
from kanon.accounts import tasks as accounts_tasks
from kanon.accounts import views as accounts_views
from kanon.ai import apps as ai_apps
from kanon.ai import forms as ai_forms
from kanon.ai import gateway, residency, testing
from kanon.ai import models as ai_models
from kanon.audit import apps as audit_apps
from kanon.audit import middleware as audit_middleware
from kanon.catalogue import apps as catalogue_apps
from kanon.catalogue import context_processors as catalogue_context_processors
from kanon.catalogue import forms as catalogue_forms
from kanon.catalogue import models as catalogue_models
from kanon.catalogue import selectors
from kanon.catalogue import views as catalogue_views
from kanon.cli import main
from kanon.config import env, errors, log
from kanon.documents import apps as documents_apps
from kanon.documents import forms as document_forms
from kanon.documents import models as document_models
from kanon.evaluation import agreement as evaluation_agreement
from kanon.evaluation import apps as evaluation_apps
from kanon.evaluation import selectors as evaluation_selectors
from kanon.evaluation import views as evaluation_views
from kanon.matching import apps as matching_apps
from kanon.matching import models as matching_models
from kanon.matching import selectors as matching_selectors
from kanon.matching import tasks as matching_tasks
from kanon.reports import apps as reports_apps
from kanon.reports import models as report_models
from kanon.reports import schema as report_schema
from kanon.reports.exporters import pdf as report_pdf
from kanon.web import apps as web_apps
from kanon.web import context_processors as web_context_processors
from kanon.web import middleware as web_middleware
from kanon_catalogue import schema, wire

# Each app's AppConfig: its app module is named in settings.INSTALLED_APPS, and Django loads the
# one AppConfig subclass it finds there. Listed by name, so that no other *Config class is hidden.
accounts_apps.AccountsConfig  # found by Django in kanon.accounts.apps, named in INSTALLED_APPS
ai_apps.AiConfig  # found by Django in kanon.ai.apps, named in INSTALLED_APPS
audit_apps.AuditConfig  # found by Django in kanon.audit.apps, named in INSTALLED_APPS
catalogue_apps.CatalogueConfig  # found by Django in kanon.catalogue.apps, named in INSTALLED_APPS
documents_apps.DocumentsConfig  # found by Django in kanon.documents.apps, named in INSTALLED_APPS
evaluation_apps.EvaluationConfig  # found by Django in its apps module, named in INSTALLED_APPS
matching_apps.MatchingConfig  # found by Django in kanon.matching.apps, named in INSTALLED_APPS
reports_apps.ReportsConfig  # found by Django in kanon.reports.apps, named in INSTALLED_APPS
web_apps.WebConfig  # found by Django in kanon.web.apps, named in INSTALLED_APPS

log.BannedKeysFilter  # named by dotted path in settings.LOGGING; logging.config builds it
log.JsonFormatter.format  # overrides logging.Formatter.format, which the log handler calls

# The settings module is excluded from vulture (see pyproject.toml); these are what it calls.

env.env_optional_str  # called by kanon.config.settings, which vulture does not scan
env.env_bool  # called by kanon.config.settings, which vulture does not scan
env.env_list  # called by kanon.config.settings, which vulture does not scan
env.env_database  # called by kanon.config.settings, which vulture does not scan
env.env_int  # called by kanon.config.settings, which vulture does not scan
env.env_secret_key  # called by kanon.config.settings, which vulture does not scan
env.env_fernet_key  # called by kanon.config.settings, which vulture does not scan
errors.DebugInProductionError  # raised by kanon.config.settings, which vulture does not scan
web_context_processors.navigation  # named by dotted path in settings.TEMPLATES
catalogue_context_processors.catalogue_navigation  # named by dotted path in settings.TEMPLATES

# kanon.accounts

middleware.CurrentOrganisationMiddleware  # named by dotted path in settings.MIDDLEWARE
audit_middleware.AuditOriginMiddleware  # named by dotted path in settings.MIDDLEWARE
web_middleware.RequestBodyLimitMiddleware  # named by dotted path in settings.MIDDLEWARE
web_middleware.SecurityHeadersMiddleware  # named by dotted path in settings.MIDDLEWARE
login_throttle.account_name  # named by dotted path in settings.AXES_USERNAME_CALLABLE
login_throttle.lockout_parameters  # named by dotted path in settings.AXES_LOCKOUT_PARAMETERS
accounts_views.locked_out  # named by dotted path in settings.AXES_LOCKOUT_CALLABLE
accounts_forms.LiftLockoutForm.kind  # a declared form field; Django's form metaclass collects it
# Columns of axes' model that the signal handler empties; axes saves them.
login_throttle.AccessAttempt.get_data
login_throttle.AccessAttempt.post_data
login_throttle.AccessAttempt.http_accept
login_throttle.Lockout.ends_by  # read by accounts/lockouts.html; vulture scans no template
# The argument Procrastinate passes each periodic job; what has expired depends on the clock.
accounts_tasks.forget_expired_attempts_job.timestamp
accounts_tasks.delete_expired_sessions_job.timestamp
accounts_tasks.delete_ended_jobs_job.timestamp
accounts_apps.AccountsConfig.ready  # overrides AppConfig.ready, which Django calls at start
managers.UserManager.get_by_natural_key  # overrides Django's; ModelBackend calls it at login
managers.UserManager.aget_by_natural_key  # overrides Django's; ModelBackend.aauthenticate calls it
admin.UserAdmin.delete_model  # overrides ModelAdmin.delete_model, which the delete view calls
admin.UserAdmin.delete_queryset  # overrides ModelAdmin.delete_queryset, called by bulk delete
admin.SuperuserOnlyAdmin.has_module_permission  # overrides ModelAdmin's; the admin index asks it
admin.SuperuserOnlyAdmin.has_view_permission  # overrides ModelAdmin's; every admin view asks it
accounts_forms.OwnPasswordForm.clean_old_password  # overrides the form's; is_valid() calls it
# Read by Django's UserAdmin.user_change_password, on the per-request copy that sets it.
admin.UserAdmin.change_password_form
# The scoping API. No migration calls the helper: each holds the SQL it printed.
scoping.OrganisationScopedQuerySet.raw  # overrides QuerySet.raw to refuse it; no caller by design
scoping.same_organisation_foreign_key  # writes a migration's SQL; tests pin each migration to it
models.ApiToken.last_used_at  # written by tokens.authenticate through update(); read in templates
models.ApiToken.token_hash  # written and filtered on through keyword arguments in tokens.py
models.ApiToken.revoked_at  # filtered and written through keyword lookups; read in templates

# kanon_catalogue

wire.RecordValidation.decided_at  # set by keyword in kanon.catalogue.api; read by API clients
# Enumeration members are matched by value when pydantic reads a file, never named in code.
schema.Applicability.AS_PUBLISHED  # matched by value from evidence_examples[].applicability
schema.Applicability.INDICATIVE  # matched by value from evidence_examples[].applicability
schema.SummaryOrigin.MACHINE  # matched by value from provisions[].summary.origin
schema.SummaryOrigin.HUMAN  # matched by value from provisions[].summary.origin


# kanon.catalogue

selectors.Excerpt.cut_before  # read by catalogue/record.html to mark a cut excerpt
selectors.Excerpt.cut_after  # read by catalogue/record.html to mark a cut excerpt
catalogue_views.VersionRow.replaces  # read by catalogue/_publish.html; vulture scans no template
catalogue_views.VersionRow.withdraw_form  # rendered by catalogue/_withdraw.html; no template scan
catalogue_forms.WithdrawForm.confirm  # a declared form field; Django's form metaclass collects it
# Set by import_bundle and filtered by selectors.uploader_ids, both through ORM keywords.
catalogue_models.VersionUpload.layer_framework
catalogue_models.VersionUpload.layer_member_state
catalogue_models.VersionUpload.layer_label
# Columns written through ORM keywords or update_fields, which vulture does not read as uses.
catalogue_models.CatalogueVersion.published_by  # saved by publish; a check constraint needs it
catalogue_models.CatalogueVersion.published_at  # saved by publish; a check constraint needs it
catalogue_models.NationalProvision.summary_language  # set by import_bundle through update_or_create
catalogue_models.NationalProvision.summary_origin  # set by import_bundle through update_or_create
catalogue_models.ValidationDecision.Meta.indexes  # read by Django's migration framework

# kanon.cli

main.main  # the `kanon` console script, named in pyproject.toml [project.scripts]

# kanon.ai.

# Stored, constrained and shown by the provider pages; vulture matches by name, so these also
# cover the assignments in services._attest.
ai_models.Provider.region_attested_by  # set by services._attest, shown by ai/providers.html
ai_models.Provider.region_attested_at  # set by services._attest, shown by ai/providers.html
# Enum members reached through stored values and form choices, never by attribute name.
residency.Region.NON_EU  # a declared region, stored in Provider.region; refused by eu_only
residency.Region.UNKNOWN  # a declared region, stored in Provider.region; refused by eu_only
residency.ResidencyPolicy.EU_ONLY  # a value of KANON_AI_RESIDENCY, read by residency.policy

# kanon.ai.

# Assigned to seal the gateway package; the interpreter reads a module's class at every
# attribute set, which vulture cannot see.
gateway.__class__
testing.use_fake_models  # a test helper: only tests call it, and vulture scans src only

# A declared form field; Django's form metaclass collects it.
ai_forms._RegionDeclarationFields.declaration  # the region declaration checkbox
ai_forms.ModelProfileForm.clean_max_batch  # Django calls it by name when it cleans the field

# kanon.documents

document_forms.MultipleFileInput.allow_multiple_selected  # read by Django's FileInput
document_forms.UploadForm.chosen_files  # a declared form field; Django's form metaclass collects it
document_models.Document.has_failed  # read by documents/_ingestion.html; vulture scans no template

# kanon.matching

# Set through get_or_create's `defaults` in kanon.matching.spaces, a dict keyed by field name.
matching_models.EmbeddingSpace.model_profile
matching_selectors.DocumentProgress.selectable  # read by matching/start.html; no template scan
matching_selectors.RequirementCoverage.decided  # read by matching/run.html; no template scan
matching_selectors.RequirementCoverage.proposed  # read by matching/run.html; no template scan
matching_selectors.RequirementCoverage.status_wording  # read by matching/run.html; no template scan
# The argument Procrastinate passes each periodic job; the sweep looks at the present state.
matching_tasks.sweep_embeddings.timestamp
# Set through `objects.create` keyword arguments in kanon.matching.services.create_run.
matching_models.AssessmentRun.started_by

# kanon.reports

# Set through `objects.create` keyword arguments in kanon.reports.services.
report_models.GapReport.schema_version
report_models.GapReport.generated_by
# Fields of the report's snapshot: set by keyword in kanon.reports.builder and read by the
# templates of the Markdown and PDF exports; vulture scans no template.
report_schema.CatalogueProvenance.withdrawn
report_schema.NationalLayerProvenance.withdrawn
report_schema.EmbeddingModel.space_fingerprint
report_schema.RerankingModel.name_source
report_schema.Provenance.kanon_version
report_schema.Provenance.embedding_model
report_schema.Provenance.reranking_model
report_schema.Provenance.run_parameters
report_schema.AcceptedEvidence.document_title
report_schema.AcceptedEvidence.document_sha256
report_schema.ReportedRequirement.accepted_evidence
report_schema.ReportedRequirement.uncovered_evidence_examples
report_schema.ReportedRequirement.rejected_proposals
report_schema.ReportedRequirement.undecided_proposals
report_schema.GapReportSnapshot.provenance
report_schema.GapReportSnapshot.deleted_documents
report_schema.GapReportSnapshot.disclaimer
# Set by keyword in the builder and written to the JSON export; neither document shows it.
report_schema.GapReportSnapshot.schema_version
# Returns the text of schemas/gap-report-1.json; a test compares the two, and the command that
# test gives writes the file.
report_schema.json_schema_text
report_pdf.BundledFontFetcher.fetch  # overrides URLFetcher.fetch, which WeasyPrint calls

# kanon.evaluation

evaluation_agreement.Agreement.share  # read by evaluation/gold_set.html; no template scan
evaluation_agreement.Agreement.kappa  # read by evaluation/gold_set.html; no template scan
evaluation_selectors.PairProgress.read_by_viewer  # read by evaluation/gold_set.html
evaluation_selectors.PairProgress.readers  # read by evaluation/gold_set.html
evaluation_views.CreateGoldSetView.get_form_kwargs  # overrides FormView's; get_form() calls it
wire.FiguresAtK.reciprocal_rank  # read by evaluation/_figures.html; vulture scans no template
wire.FloorFigures.gold_pairs_cut  # read by evaluation/evaluation.html; no template scan
wire.FloorFigures.others_cut  # read by evaluation/evaluation.html; no template scan
wire.Calibration.gold_pairs_retrieved  # read by evaluation/evaluation.html; no template scan
wire.Calibration.others_retrieved  # read by evaluation/evaluation.html; no template scan
