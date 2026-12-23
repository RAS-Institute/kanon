# Architecture and rules

What Kanon must always do, how it is built, and the rules its code follows. Comments in the code
refer to the sections and constraints here by number, so the numbers do not change.

## 1. Hard constraints

These are not style preferences. A change that breaks one is not merged, whatever else it does
well. If something seems to need an exception, open an issue before writing code.

1. **Kanon never states that an organisation is compliant.** No screen, export, log line, API
   field or variable name says or implies "compliant", "non-compliant", "pass" or "fail" about an
   organisation. The only statuses are the four in `matching/coverage.py` (section 4). Every
   report carries the disclaimer in `reports/disclaimer.py`.
2. **A person decides.** Only a match a human reviewer accepted counts as evidence. Nothing
   auto-accepts: no score threshold, no model output, no bulk default. A bulk action is allowed
   only as an explicit human action over items the human can see.
3. **No model produces a finding.** Embedding and reranking models order candidate passages. A
   chat model, when enabled, writes a short rationale for a proposal and nothing else: its output
   never changes a status, a score, a rank or a report. It has no tools and starts no action.
4. **Passages leave the machine only under the residency policy.** With
   `KANON_AI_RESIDENCY=eu_only` (the default) a provider whose declared region is not `local` or
   `eu` cannot be activated or called. Every outbound model call goes through `kanon.ai.gateway`,
   which enforces this; no other module opens a connection to a model endpoint.
5. **Organisations are isolated.** Every row that belongs to an organisation carries
   `organisation_id`, and every read or write of such a row goes through an organisation-scoped
   queryset (section 5). A view, task or API handler that touches organisation data without a
   resolved organisation is a defect. Vector search always filters by organisation first.
6. **The catalogue is data, not code.** Requirements, evidence examples and national provisions
   live in versioned files and database rows. Code never branches on a requirement identifier, an
   article number or a Member State code. Adding a Member State or a framework is a data change.
7. **Published versions are immutable, and every report says what produced it.** A published
   catalogue version or national-layer version is never edited: a correction is a new version. A
   report records the catalogue version and hash, each national-layer version and hash, the
   embedding and reranking model names, the Kanon version and the run parameters.
8. **Legal text is verbatim and sourced.** Every requirement, evidence example and national
   provision carries the exact source text, the source URL or official identifier, the fetch date
   and the hash of the fetched snapshot. Summaries and translations are stored in separate fields
   marked as machine- or human-written. A record is `unvalidated` until a human validator signs
   it off, and reports show the validation state of what they cite.
9. **Same inputs, same output.** Ranking breaks ties by a stable key. No result depends on wall
   clock, dict order, worker count or task interleaving. Derived data (embeddings, proposals,
   coverage, reports) can be rebuilt from the records of origin.
10. **No telemetry.** Kanon sends nothing anywhere except to the model providers the operator
    configured. No analytics, no update check, no error-reporting service, no fonts or scripts
    loaded from a CDN.
11. **Public-repository hygiene.** Never commit: secrets, tokens or keys; real client or company
    documents; personal data; hostnames, IP addresses or any other description of a private
    network; code whose licence or ownership does not allow it. An operator's own deployment
    notes live outside this repository.
12. **Ask before adding a dependency, a data store or a service.** The approved set is in
    section 3. "A library does this" is a proposal for the maintainers, not a refactor.

## 2. What is in scope

Release 0.1 is the eight capabilities below.

| # | Capability |
|---|---|
| K1 | Ingest PDF (text layer), DOCX and Markdown; split into passages that keep source file and page or heading |
| K2 | Requirement catalogue as versioned data: NIS2 Art. 21(2)(a)-(j) and Art. 23, with ENISA's examples of evidence |
| K3 | National layers as data: Bulgaria and Italy, each requirement linked to the provision that implements it |
| K4 | Propose matches: rank passages per requirement by multilingual semantic similarity, on local or EU-hosted models |
| K5 | Coverage per requirement, with the passages quoted and linked to their source |
| K6 | Human in the loop: accept or reject each proposal; only accepted matches count |
| K7 | Gap report per requirement and Member State: Markdown, PDF and JSON |
| K8 | Every report records catalogue version, national-layer version and model names |

Not in 0.1, and not to be built before the maintainers have agreed to it: change alerts, automatic
import of an external transposition dataset, requirement profiles for tender or supplier clauses,
interface languages other than English, OCR, single sign-on, self-service sign-up, public internet
exposure.

## 3. Stack (approved dependencies)

Verify every API you use against the installed version's documentation.

| Concern | Choice | Notes |
|---|---|---|
| Language | Python 3.13 | `uv` for environments and the lock file |
| Web | Django, latest LTS | Server-rendered templates + HTMX (vendored file, no CDN, no JS build) |
| JSON API | django-ninja | Typed schemas, OpenAPI at `/api/v1/docs` for authenticated staff |
| Database | PostgreSQL 17 + pgvector (`psycopg`, `pgvector` Python packages) | One store for rows and vectors. No Redis, no second database |
| Schemas, files | pydantic, PyYAML (`safe_load` only) | Catalogue file format, API schemas, report snapshot |
| Login throttling | django-axes | |
| Background jobs | Procrastinate | PostgreSQL-backed queue; one `worker` process |
| HTTP client | httpx | Only inside `kanon.ai.adapters` and the CLI |
| Parsing | pypdf, python-docx, markdown-it-py | PyMuPDF is AGPL and is not allowed |
| PDF export | WeasyPrint | HTML to PDF, no headless browser |
| Secrets at rest | cryptography (Fernet) | Provider API keys only |
| Passwords | argon2-cffi | Django's Argon2 hasher |
| Server | gunicorn + whitenoise | Behind the operator's reverse proxy |
| Tests | pytest, pytest-django, pytest-cov, respx | respx fakes HTTP providers |
| Quality | ruff, mypy + django-stubs, vulture, pylint (duplicate-code only), import-linter, deptry, pip-audit, gitleaks, djlint | Section 7 |

Default local embedding model: a compact multilingual model (multilingual-e5-small class, 384
dimensions) served by a CPU inference container next to the app. Any OpenAI-compatible endpoint
can replace it by configuration (section 6).

## 4. Architecture

```
upload ─► documents ─► passages ─┐
                                 ├─► embedding space ─► assessment run ─► proposals
catalogue files ─► catalogue ────┘                                           │
   (CLI push)      versions                                    human review (decisions)
                   + validation                                              │
                                                              coverage (derived) ─► gap report
```

Django apps under `src/kanon/`, each a bounded module:

| App | Owns | Must not |
|---|---|---|
| `accounts` | users, organisations, memberships, roles, API tokens, organisation scoping | know about documents or catalogue |
| `audit` | the append-only event log | be written to except through `audit.record()` |
| `catalogue` | catalogue and national-layer versions, records, sources, validation decisions | know about organisations' documents |
| `documents` | uploads, parsers, the chunker, passages | call a model |
| `ai` | provider and model configuration, residency policy, adapters, the gateway | know about requirements or passages as domain objects (it takes and returns text and vectors) |
| `matching` | embedding spaces, assessment runs, proposals, decisions, coverage | parse files or render reports |
| `reports` | the report snapshot, its builder and exporters | compute coverage itself (it reads `matching.coverage`) |
| `evaluation` | gold sets, labels, evaluation runs | be reachable from an ordinary organisation's screens |
| `web` | base templates, navigation, static files, shared view mixins | hold domain logic |

Plus `src/kanon_catalogue/`: a pure-Python package (no Django import) holding the catalogue file
format, its validator and hashing. The server and the `kanon` CLI both import it.

**Layers inside an app.** `models.py` (state and invariants) ← `services.py` or a `services/`
package (use cases; the only place that composes models, jobs and other apps) ← `views.py`,
`api.py`, `tasks.py` (thin: parse input, resolve the organisation, call one service, render).
`selectors.py` holds read queries used by more than one view. Views and API handlers contain no
business rules and no ORM writes. `import-linter` contracts in `pyproject.toml` enforce both the
app table above and this layering; a new cross-app import that needs a contract change is a
design decision for the maintainers.

**Records of origin and derived data.** Records of origin: uploaded files, catalogue bundles,
validation decisions, review decisions, provider configuration, the audit log. Everything else
is derived and rebuildable: passages (from files + chunker version), embeddings (from text +
embedding space), proposals (from an assessment run's inputs), coverage (from proposals +
decisions), reports (snapshots of derived state, kept because they were issued). When asked how
to keep two things in sync, the answer is almost always: derive one from the other.

**Decisions are events.** A review decision or a validation decision is a new row, never an
update. The current state of a proposal or a catalogue record is its latest decision. This gives
the audit trail for free and makes undo a new event.

**Coverage statuses** (the complete list; constraint 1):

| Status | Meaning |
|---|---|
| `no_evidence_found` | no match is accepted and no proposal awaits review |
| `evidence_proposed` | at least one proposal awaits review; none is accepted |
| `partial` | at least one match is accepted; at least one evidence example has no accepted match |
| `evidence_accepted` | at least one match is accepted and every evidence example has one |

Coverage is a pure function of (requirement, evidence examples, proposals, latest decisions).

## 5. Organisation scoping

- `accounts.scoping.OrganisationScoped` is the abstract base of every organisation-owned model.
  Its default manager raises if queried without `.for_organisation(org)`; the unscoped manager is
  named `all_organisations` so that a cross-organisation query is visible in a diff and in review.
- Views take the organisation from the session through `OrganisationRequiredMixin`; API handlers
  from the token; tasks receive `organisation_id` as an argument and re-resolve it. Never trust
  an organisation identifier from a form field, URL or request body without checking membership.
- Object lookups by primary key are always made on a scoped queryset, so another organisation's
  identifier returns 404, not 403.
- Every app with scoped models has a test that creates two organisations and proves each view,
  API route and task refuses or omits the other's data. `tests/test_scoping_coverage.py` fails if
  a scoped model has no such test registered.
- Catalogue data is shared and read-only to organisations. Evaluation data lives in organisations
  flagged `is_evaluation`.

## 6. Model providers

One layer serves three roles: `embed` (required), `rerank` (optional), `chat` (optional, off).

- `ai.protocols`: `Embedder`, `Reranker`, `ChatModel` are `typing.Protocol`s. Adapters are plain
  classes that inherit nothing.
- `ai.adapters`: `OpenAICompatibleEmbedder` and `OpenAICompatibleChat` cover OpenRouter, Mistral,
  Ollama, vLLM, llama.cpp server and the bundled inference container through `base_url` +
  `api_key` + `model`. Rerankers have no common wire format, so each format is its own adapter.
  Adding a provider that speaks an existing format is configuration, not code.
- `ai.registry`: a literal dict from adapter kind to factory, with a fail-closed lookup. No
  entry points, no plugin discovery.
- `ai.gateway`: the only caller of adapters. It resolves the active model profile for a role,
  applies the residency policy (constraint 4), batches, retries with backoff on 429 and 5xx,
  enforces timeouts, and records an audit event per call (provider, model, role, item count,
  duration; never the text).
- A provider's region (`local`, `eu`, `non_eu`, `unknown`) is declared by the operator, who is
  responsible for it; the interface says so. `unknown` is treated as `non_eu`.
- Base URLs are validated on save and again on use: `https` required unless the region is
  `local`; link-local and cloud-metadata addresses always refused; redirects not followed.
- Model text input is untrusted (it comes from uploaded documents). Chat output is displayed
  escaped, labelled machine-generated, and never parsed for instructions or structure.
- Tests never call a network. `ai.testing.HashEmbedder` gives deterministic vectors; `respx`
  fakes HTTP for adapter tests.

## 7. The gate

`make gate` (which runs `scripts/gate.sh`) must pass before every push, and CI runs the same
script. A red gate is fixed on the branch. It is never skipped, and a check is never loosened to
get a change through.

| Check | Tool | Bar |
|---|---|---|
| Format, lint | `ruff format --check`, `ruff check` | Rule set in `pyproject.toml`; line length 100 |
| Complexity | ruff `C901`, `PLR0911/0912/0913/0915` | Cyclomatic ≤ 8, branches ≤ 10, arguments ≤ 5, statements ≤ 40, returns ≤ 5 |
| Types | `mypy --strict` with django-stubs | No untyped definitions |
| Dead code | `vulture` (min confidence 60) + ruff `F401`, `F841`, `ARG`, `ERA` | Zero findings; `vulture_allowlist.py` entries each carry a reason |
| Repetition | `pylint --disable=all --enable=duplicate-code` | No block of 6+ similar lines in `src/`; 12+ in tests |
| Architecture | `lint-imports` | All contracts kept |
| Dependencies | `deptry`, `pip-audit` | No unused or undeclared dependency; no known vulnerability |
| Security lint | ruff `S` rules | Suppress only inline: `# noqa: S### -- reason` |
| Secrets | `gitleaks` | Zero findings |
| Templates | `djlint --check --lint` | Clean |
| Migrations | `manage.py makemigrations --check` | None missing |
| Tests | `pytest` | Green; coverage ≥ 90 % on `services`, `selectors`, `coverage`, `kanon_catalogue`; ≥ 85 % overall |

Ruff does not detect duplicated code blocks, which is why pylint's one checker is in the gate.

**Suppressions are reviewed, not free.** Every `# noqa`, `# type: ignore`, `# pragma: no cover`
and allowlist entry needs a reason on the same line. `scripts/suppressions.sh` prints the
suppressions a branch adds against its base; the reviewer reads that list in full.
Raising a threshold in `pyproject.toml` is a decision for the maintainers.

When a function trips the complexity bar, split it by responsibility. Do not move the same
branches into a helper called once, and do not suppress.

## 8. Code conventions

- **Names** say what a thing is in the domain's words: `Passage`, `Proposal`, `Decision`,
  `EvidenceExample`, `NationalProvision`, `EmbeddingSpace`, `AssessmentRun`. One word per
  concept across the codebase (`organisation`, never `tenant`/`org`/`company` in identifiers).
  British spelling in identifiers and user-facing text.
- **Functions** do one thing at one level of abstraction. No boolean flag arguments (ruff `FBT`).
- **`X | None`** is fine and checked by mypy. Use `None` for "not configured"; use an empty
  collection for "no results".
- **Errors.** Raise a specific exception from `<app>/errors.py` with context. Never catch
  `Exception` except at a task or request boundary, where it is logged and re-raised or turned
  into a failed state. No silent fallback: if a provider, a parser or a validation fails, the
  thing it was producing is marked failed with a reason a user can read.
  An exception carries an attribute only if code reads it or a test asserts it.
- **Comments** state a constraint, an invariant, a rejected alternative or a diagnosed failure.
  A comment that restates the code is deleted. Commented-out code is deleted (ruff `ERA`).
- **Patterns in use, and where.** Adapter: model providers and document parsers. Strategy:
  rerank step, report exporters. Builder: report assembly. Factory via literal registry:
  adapters and parsers by kind. Do not add a pattern that removes no present duplication or
  variation, and do not remove one of these.
- **Database.** Migrations are additive and reversible; a destructive change
  needs the maintainers' agreement. Constraints live in the database (unique, check, foreign key), not only in Python.
  Multi-row state changes run in `transaction.atomic`. Tasks are idempotent and take ids, never
  model instances. No `datetime.now()` for ordering; order by monotonic ids.
- **Templates.** Autoescape stays on. `|safe` and `mark_safe` are forbidden outside
  `web/safe.py`. Every form has CSRF. HTMX endpoints return fragments from `templates/<app>/_*.html`.
- **Text.** User-facing strings go through gettext (`_()`), English only for now.
- **Logging** is structured and never contains passage text, document names, API keys or
  personal data.

## 9. Tests

- Tests live in `tests/<app>/test_*.py`. A test builds its own data with the plain factory
  functions in `tests/factories.py`; no fixtures with hidden cross-test state.
- One behaviour per test, named for the behaviour: `test_reviewer_of_other_organisation_gets_404`.
- Test behaviour through the service or the HTTP client, not private functions. A test that
  would still pass with the implementation deleted is not a test.
- Each capability K1-K8 has at least one end-to-end test in `tests/acceptance/` driven through
  HTTP with the fake embedder.
- Parsers are tested against small committed fixture files written for the purpose (no real
  company documents; constraint 11).
- A bug fix starts with a test that fails for the reason the bug exists.

## 10. Security rules

- Uploads: extension and magic-byte allowlist, size limit, page and decompressed-size limits,
  parsing in the worker with a timeout. Files are stored outside the web root under a random
  name and served only through an authorising view with `Content-Disposition: attachment`.
- Authorisation is checked in the service layer as well as the view.
- API tokens are stored hashed, shown once, carry scopes, and can be revoked. The token that
  uploads a catalogue bundle cannot validate or publish it.
- Deleting a document deletes its file, passages, embeddings and proposals, and leaves an audit
  event with the hash only.
- Session cookies are `Secure`, `HttpOnly`, `SameSite=Lax`; a strict Content-Security-Policy
  with no inline script; login is rate-limited.
- Settings come from the environment. `DEBUG` cannot be true when `KANON_ENV=production`; the
  app refuses to start.
