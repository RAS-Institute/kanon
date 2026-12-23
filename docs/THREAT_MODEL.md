# Threat model

What Kanon protects, from whom, by which control, and what remains. It describes release 0.1 as it
is in the code. Every control names a test that fails when the control is gone;
`tests/security/test_threat_model.py` checks that each test named here exists.

## Assets

| Asset | Why it matters |
|---|---|
| Uploaded documents and their passages | An organisation's security policies and procedures: confidential |
| Review decisions, coverage and reports | Say what an organisation has not shown yet; people rely on them |
| The catalogue and its validation decisions | A wrong quotation of the law misleads every organisation |
| Accounts, sessions, API tokens | Give access to all of the above |
| Model provider API keys | Cost money, and give access to what the provider keeps |
| The audit log | Says who did what |

## Actors

| Actor | Trusted to |
|---|---|
| Anonymous visitor | nothing; reaches the login pages, the start page and `/healthz` |
| Member: viewer, reviewer, owner | act in their own organisation, within their role |
| Member of another organisation | nothing in this one |
| Staff | run the installation: organisations, catalogue, model providers, lockouts |
| Validator (staff) | sign off catalogue records they did not upload |
| Superuser | manage users in the admin |
| Operator | everything: holds the server, the database, the settings and the keys |
| Model provider | receive the text sent to it, and answer with vectors, scores or text |

## Trust boundaries

1. **Browser to web.** The operator's reverse proxy ends TLS; Kanon listens where only that proxy
   can reach it. Everything in a request is untrusted, organisation identifiers included.
2. **API token to web.** A token acts for one user, within its scopes, and for one organisation or
   none.
3. **Uploaded file to worker.** A file is untrusted, and so is all text taken from it.
4. **Worker and web to model provider.** Passages leave the machine here, if the policy allows.
   What comes back is untrusted.
5. **Kanon to database and media directory.** Both are the operator's. Kanon trusts them, and the
   database trusts Kanon: `web` and the worker connect with every right (see the residual risks).

## Threats and controls

### Browser

| Threat | Control | Test |
|---|---|---|
| A route is left open by mistake | Every route is in one of three lists, and is asked for as each actor, with each method it accepts | `tests/security/test_routes.py::test_every_route_is_in_exactly_one_list`, `tests/security/test_routes.py::test_the_sweeps_ask_for_every_method_a_route_accepts`, `tests/security/test_routes.py::test_an_anonymous_visitor_reaches_the_public_routes_only`, `tests/security/test_routes.py::test_nobody_but_staff_reaches_a_staff_route` |
| A user reaches another organisation's data | Lookups on a scoped queryset; another organisation's object is a 404 | `tests/security/test_routes.py::test_an_owner_of_another_organisation_reaches_nothing_of_this_one`, `tests/reports/test_exporters.py::test_a_member_of_one_organisation_reaches_no_report_of_another` |
| A member does more than their role allows | Views and services both check the capability | `tests/security/test_routes.py::test_a_viewer_reads_and_does_no_more`, `tests/accounts/test_services.py::test_member_services_refuse_an_actor_without_manage_members` |
| Password guessing | The login throttle, below, wherever a password is checked | `tests/security/test_login_throttle.py::test_the_tenth_failure_locks_the_account_even_to_the_right_password`, `tests/security/test_login_throttle.py::test_the_admin_login_page_is_throttled`, `tests/security/test_login_throttle.py::test_the_own_password_page_is_throttled` |
| Session fixation, or a session left open | A new session key at login; a session ends 12 hours after the login, whatever is done in it | `tests/security/test_headers_and_sessions.py::test_logging_in_changes_the_session_key`, `tests/security/test_headers_and_sessions.py::test_a_login_lasts_twelve_hours_on_the_server_too`, `tests/security/test_headers_and_sessions.py::test_nothing_done_in_a_session_moves_its_end` |
| Another site makes a logged-in person's browser send a form (cross-site request forgery) | Every form carries a token that another site cannot read, and a request that changes something is refused without it; the session cookie is `SameSite=Lax`. The API takes its token from a header, never a cookie | `tests/security/test_routes.py::test_a_form_sent_by_another_site_is_refused_on_every_route` |
| A session cookie is read or sent elsewhere | `Secure`, `HttpOnly`, `SameSite=Lax`; HSTS in production | `tests/config/test_settings.py::test_production_sets_secure_cookies_hsts_and_the_proxy_header` |
| Script in a document's text or a model's reply runs | Templates escape; a content security policy allows only this server's own files, nothing inline | `tests/security/test_headers_and_sessions.py::test_every_answer_carries_the_security_headers`, `tests/security/test_routes.py::test_every_route_answers_the_person_it_is_for_and_no_page_needs_inline_code`, `tests/test_autoescape_check.py::test_each_way_of_switching_escaping_off_fails_the_check` |
| Another site frames a page | `frame-ancestors 'none'` and `X-Frame-Options: DENY` | `tests/security/test_headers_and_sessions.py::test_every_answer_carries_the_security_headers` |

### API token

| Threat | Control | Test |
|---|---|---|
| Guessing a token | A token holds 256 random bits, so there is nothing to throttle: guessing one is not feasible at any rate. Requests with a wrong token are not counted or limited | `tests/api/test_auth.py::test_a_request_without_a_valid_token_gets_401` |
| The database leaks | Only a SHA-256 of the token is stored; it is shown once | `tests/accounts/test_tokens.py::test_the_plaintext_token_is_not_in_the_database` |
| A token outlives its user's access | It is revoked for good on deactivation, removal or an administrator's password reset | `tests/accounts/test_token_revocation.py::test_deactivating_a_user_revokes_all_their_tokens_for_good`, `tests/accounts/test_token_revocation.py::test_removing_a_membership_revokes_that_organisations_tokens_for_good` |
| Restoring a backup brings back tokens and sessions that were ended since | The restore revokes every token and ends every session before Kanon can start on the restored data; if it cannot, it fails and Kanon has no database to start on. `scripts/stack_test.sh` shows it with a token and a session | `tests/accounts/test_endaccess.py::test_no_token_and_no_session_works_afterwards`, `tests/deploy/test_scripts.py::test_a_restore_gives_kanon_its_database_only_after_ending_all_access`, `tests/deploy/test_scripts.py::test_a_restore_that_cannot_end_all_access_fails_and_leaves_kanon_without_a_database` |
| A token does more than it was made for | Each route asks for a scope | `tests/api/test_auth.py::test_a_token_without_the_scope_gets_403` |
| A stolen upload token puts false law in the catalogue | An upload is a draft; the uploader cannot validate it, and every quotation is checked against its source | `tests/catalogue/test_validate.py::test_the_uploader_cannot_validate_their_own_upload`, `tests/catalogue/test_import.py::test_the_server_refuses_a_quotation_its_source_does_not_contain` |

### Uploaded file and worker

| Threat | Control | Test |
|---|---|---|
| A file that is not what it says | Allowlist of three types, by extension and content | `tests/documents/test_validation.py::test_a_file_whose_content_does_not_match_its_extension_is_refused` |
| A very large upload | Refused by its declared size before the body is read; a limit per file and per organisation | `tests/web/test_request_body_limit.py::test_an_oversized_upload_gets_413_and_nothing_is_written_to_the_temp_directory`, `tests/documents/test_validation.py::test_a_file_over_the_size_limit_is_refused`, `tests/documents/test_upload.py::test_an_organisation_at_its_document_limit_is_refused` |
| A file that hangs the parser or expands without end | Parsed in a child process, killed after 120 seconds, with a memory limit and limits on pages, blocks and expanded size | `tests/documents/parsing/test_timed.py::test_a_child_still_running_at_the_deadline_is_stopped`, `tests/documents/parsing/test_timed.py::test_a_docx_past_the_expanded_size_limit_is_refused_within_the_memory_bound` |
| A file name that leaves the media directory | Stored under a random name; the given name never becomes a path | `tests/documents/test_storage.py::test_a_name_store_could_not_have_produced_never_becomes_a_path`, `tests/documents/test_upload.py::test_the_stored_name_is_not_derived_from_the_filename` |
| A stored file runs in a reader's browser | Served only by an authorising view, as an attachment, never sniffed | `tests/documents/test_views.py::test_download_is_an_attachment_that_the_browser_must_not_sniff` |
| Document text ends up in the log | Banned log fields; a parser's error is logged by its type only | `tests/config/test_log.py::test_filter_drops_the_banned_extra_keys`, `tests/documents/parsing/test_timed.py::test_an_error_no_parser_expects_is_logged_without_its_message` |
| A deleted document stays | Its file, passages, embeddings and proposals go; the audit event keeps the hash and size | `tests/documents/test_delete.py::test_delete_removes_the_file_from_disk_and_the_row`, `tests/matching/test_review.py::test_deleting_a_document_deletes_its_proposals_and_their_decisions`, `tests/documents/test_delete.py::test_delete_records_an_event_with_the_hash_and_size_only` |

### Model provider

| Threat | Control | Test |
|---|---|---|
| Passages go to a provider outside the policy | The gateway checks the declared region at activation and again at every call | `tests/ai/test_services.py::test_under_eu_only_a_profile_of_a_provider_outside_the_eu_cannot_be_activated`, `tests/ai/test_gateway.py::test_a_provider_outside_the_eu_is_refused_at_call_time_after_the_policy_changed` |
| A base URL reaches a private or metadata address | The address is judged at every call, and the connection goes to the address judged | `tests/ai/test_urlcheck.py::test_metadata_link_local_multicast_and_unspecified_addresses_are_always_refused`, `tests/ai/test_gateway.py::test_the_request_goes_to_the_checked_address_under_the_provider_host_name` |
| A provider's API key leaks | Encrypted at rest; in no audit event; never sent to a new address | `tests/ai/test_services.py::test_no_audit_event_holds_the_api_key_plain_or_encrypted`, `tests/ai/test_services.py::test_a_moved_provider_is_never_sent_the_key_of_its_old_endpoint` |
| A reply without end | Bounds on its size and time | `tests/ai/test_reply_bounds.py::test_an_oversized_reply_is_refused_before_it_is_held`, `tests/ai/test_reply_bounds.py::test_a_trickled_reply_is_cut_off_at_the_deadline` |
| Instructions hidden in a document steer the chat model | Its text is shown escaped and labelled, and changes nothing else | `tests/matching/test_rationale.py::test_a_passage_holding_instructions_and_html_is_shown_escaped_and_changes_nothing` |

### Evaluation

| Threat | Control | Test |
|---|---|---|
| Imported labels put words in a colleague's mouth: the importer says which member stands for each labeller in the file | Only an owner of an evaluation organisation imports; the audit log and the gold set's page say who did, and whom they named | `tests/evaluation/test_transfer.py::test_only_an_owner_may_import_and_a_viewer_may_export`, `tests/evaluation/test_transfer.py::test_an_import_is_recorded_with_who_imported_and_whom_they_named` |
| An exported gold set carries personal data | It names no person | `tests/evaluation/test_transfer.py::test_the_file_names_no_person` |
| An evaluation reaches ordinary organisations' data | Export and import work in evaluation organisations only | `tests/evaluation/test_transfer.py::test_neither_export_nor_import_works_outside_an_evaluation_organisation` |

## The login throttle

Ten failed logins for one account, or from one address, refuse further ones for fifteen minutes
after the last failure. That allows about 40 guesses an hour at an account. The figures are in
`kanon.config.settings`.

- **Where.** The login page, the admin's login page and the own-password page all check passwords
  through Django's `authenticate()`, where the throttle is. The admin's own page for changing
  one's password checks it another way, so its address leads to Kanon's page instead
  (`tests/security/test_login_throttle.py::test_the_admins_own_password_change_leads_to_the_throttled_page`).
- **A stranger can lock an account.** Whoever knows an email address can keep its owner from
  logging in, by failing ten times every fifteen minutes. The alternative, counting per address
  only, lets one attacker with many addresses guess without limit. So the lockout is short, a
  refused login does not extend it
  (`tests/security/test_login_throttle.py::test_a_refused_login_does_not_extend_the_lockout`),
  sessions already open keep working, and staff can lift it, which is audited
  (`tests/security/test_login_throttle.py::test_staff_see_the_lockouts_and_lift_one_with_an_audit_event`).
- **People behind one address share its count.** Ten failures in one office lock that office's
  logins for fifteen minutes.
- **The answer says nothing about the account.** Names nobody has are locked in the same way
  (`tests/security/test_login_throttle.py::test_the_answer_does_not_say_whether_the_account_exists`),
  and two spellings share a count when the database would take them for the same account, whether or
  not there is one
  (`tests/security/test_login_throttle.py::test_two_spellings_share_a_count_exactly_when_they_find_the_same_account`).
- **What is kept.** For each failed login: the name, the address, the browser's description of
  itself, the page, the time and the count. No password, form or query string
  (`tests/security/test_login_throttle.py::test_what_was_typed_is_not_kept_and_the_log_names_nobody`).
  The worker deletes it within about 20 minutes of the last failure
  (`tests/security/test_login_throttle.py::test_the_worker_forgets_the_attempts_that_no_longer_count`).
  Successful logins are not recorded.

**What it assumes of the reverse proxy.** In production (`KANON_ENV=production`) the client's
address is the last entry of `X-Forwarded-For`; what a client puts before it is ignored
(`tests/security/test_login_throttle.py::test_behind_the_proxy_a_client_can_neither_forge_its_address_nor_lock_out_the_others`).
This is right only if all of these hold, and the operator must see to it:

1. There is exactly one proxy in front of Kanon. With two, the last entry is the inner proxy's
   view of the outer one, and all clients share one address.
2. That proxy sets `X-Forwarded-For` to the client's address, or appends it. It also sets
   `X-Forwarded-Proto`, replacing what the client sent.
3. Nothing else can reach Kanon: it listens on a unix socket or the loopback address.
   `deploy/docker-compose.yml` publishes it on the loopback address only and keeps the other
   containers from it; `scripts/stack_test.sh` checks both, the second from each of the other three.
   A program on the same machine can still
   connect to that address.

If the header is missing or holds no address, failures are counted per account only, and the log
says so
(`tests/security/test_login_throttle.py::test_a_proxy_that_states_no_address_locks_accounts_only_and_the_log_says_so`).

## Sessions and jobs: how long they are kept

The worker deletes these every hour, so none stays much longer than said here. A backup keeps what was
there when it was made.

- **A session,** which holds the user's id and their current organisation, until its end: 12 hours
  after the login, or earlier when the user logs out
  (`tests/accounts/test_tasks.py::test_the_worker_deletes_expired_sessions_and_leaves_the_others`).
- **A job that succeeded,** 7 days; **one that failed or was cancelled,** 90 days, so that an operator can
  look at it in the admin. A job holds ids and no text. One that waits or runs is never deleted
  (`tests/accounts/test_tasks.py::test_the_worker_deletes_old_ended_jobs_and_keeps_failed_ones_for_ninety_days`).

## The hard constraints

The twelve constraints of [ARCHITECTURE.md](ARCHITECTURE.md) section 1, what enforces each, and the
test of it.

| # | Constraint | Enforced by | Test |
|---|---|---|---|
| 1 | Kanon never states that an organisation is compliant | Four statuses and no other; no word of verdict in a template, a string or an export; the disclaimer in every report | `tests/matching/test_coverage.py::test_the_status_strings_are_exactly_the_four_allowed`, `tests/matching/test_coverage.py::test_no_template_and_no_user_facing_string_uses_a_word_of_verdict`, `tests/reports/test_exporters.py::test_no_export_uses_a_word_of_verdict`, `tests/reports/test_builder.py::test_the_report_carries_the_disclaimer` |
| 2 | A person decides | Coverage counts accepted proposals only; no route accepts more than one at once | `tests/acceptance/test_k5_k6.py::test_only_a_proposal_a_person_accepted_counts`, `tests/matching/test_review.py::test_no_route_accepts_more_than_one_proposal_per_request` |
| 3 | No model produces a finding | A rationale is stored apart; no status, rank or report reads it | `tests/matching/test_rationale.py::test_deleting_every_rationale_changes_no_status_and_no_ranking`, `tests/reports/test_builder.py::test_rationales_are_absent_from_the_report_and_deleting_them_changes_nothing` |
| 4 | Passages leave only under the residency policy | `kanon.ai.gateway` is the only way to a model, and applies the policy at every call | `tests/ai/test_residency.py::test_residency_matrix`, `tests/ai/test_gateway.py::test_a_provider_outside_the_eu_is_refused_at_call_time_after_the_policy_changed`, `tests/ai/test_gateway_boundary.py::test_no_module_outside_the_gateway_reaches_past_its_entries`, `tests/test_import_contracts.py::test_httpx_is_refused_to_every_app_but_ai_and_the_cli` |
| 5 | Organisations are isolated | The default manager refuses a query without an organisation; foreign keys carry the organisation; vector search filters by it first | `tests/test_scoping_coverage.py::test_every_scoped_model_has_a_registered_isolation_test`, `tests/test_scoping_coverage.py::test_every_scoped_models_default_manager_is_the_one_that_needs_an_organisation`, `tests/test_same_organisation_keys.py::test_every_scoped_to_scoped_foreign_key_has_the_same_organisation_key`, `tests/matching/test_retrieval.py::test_the_retrieval_sql_filters_by_organisation_before_ordering`, `tests/security/test_routes.py::test_an_owner_of_another_organisation_reaches_nothing_of_this_one` |
| 6 | The catalogue is data, not code | The catalogue is imported from files. A search of the source finds a Member State code or a requirement named in a string; a branch that hides one otherwise is for review to find | `tests/security/test_threat_model.py::test_no_code_names_a_requirement_or_a_member_state` |
| 7 | Published versions are immutable, and a report says what produced it | Database triggers; the report's provenance is the run's frozen inputs | `tests/catalogue/test_immutability.py::test_the_database_refuses_an_update_of_a_published_record`, `tests/catalogue/test_immutability.py::test_a_published_version_cannot_be_deleted_or_rehashed`, `tests/reports/test_builder.py::test_the_provenance_equals_the_runs_frozen_inputs` |
| 8 | Legal text is verbatim and sourced | An import checks each quotation against the snapshot of its source; a decision is bound to the text and source it was made on | `tests/catalogue/test_import.py::test_the_server_refuses_a_quotation_its_source_does_not_contain`, `tests/catalogue/test_validate.py::test_a_changed_snapshot_makes_the_records_quoting_it_unvalidated`, `tests/reports/test_builder.py::test_a_requirement_is_quoted_with_its_validation_state_and_national_provisions` |
| 9 | Same inputs, same output | Ties break by a stable key; coverage is a pure function | `tests/matching/test_assess.py::test_running_twice_gives_byte_identical_proposals`, `tests/reports/test_exporters.py::test_a_report_exported_twice_gives_the_same_bytes` |
| 10 | No telemetry | Only the model adapters and the CLI may use the HTTP client; pages load nothing from another host | `tests/test_import_contracts.py::test_httpx_is_refused_to_every_app_but_ai_and_the_cli`, `tests/api/test_auth.py::test_api_documentation_loads_nothing_from_another_host`, `tests/reports/test_exporters.py::test_rendering_the_pdf_fetches_the_bundled_fonts_and_nothing_else`, `tests/security/test_headers_and_sessions.py::test_every_answer_carries_the_security_headers` |
| 11 | Public-repository hygiene | The gate's `gitleaks` step finds secrets. Client documents, personal data and network details are for review to find | No test: a step of `scripts/gate.sh`, and review |
| 12 | Ask before adding a dependency, a data store or a service | The gate's `deptry` step refuses an undeclared or unused dependency. Whether a declared one was approved is for review | No test: a step of `scripts/gate.sh`, and review |

## Residual risks

Known, and accepted for 0.1 or left to the operator.

**Left to the operator**

- **A provider's region is declared, not detected.** Kanon cannot tell where a provider runs. An
  operator who declares the wrong region sends passages there. The audit log says who declared it.
- **Disk encryption is the operator's.** Documents, passages and the database are stored in clear.
  Only provider API keys are encrypted, with a key in the settings: whoever holds the server has
  both. A backup holds the documents and the database in clear as well, without that key.
- **The operator can do anything.** The triggers that protect the audit log and published versions do
  not stop someone with the database's password. `manage.py createuser`, `createsuperuser`,
  `changepassword`, `addowner` and `endaccess` leave an audit event that names no person
  (`tests/accounts/test_createsuperuser.py::test_the_interactive_form_is_recorded`). `axes_reset` and
  its variants, `manage.py shell` and SQL leave none, and the last two can make an administrator.
- **A restore brings back the people of the backup's day.** Accounts deactivated since, memberships
  removed, rights taken away and passwords replaced are as they were before. Kanon cannot know them:
  what recorded them is not in the backup. The runbook has the operator go through them before
  anyone is let in. Whoever skips that gives access back.
- **The proxy assumptions above.** If they do not hold, the throttle per address counts wrongly.

**Accepted for 0.1**

- **An owner can learn whether an email address has an account,** and can add that user to their
  organisation without the user's consent.
- **A stranger can keep an account locked,** as explained above.
- **The throttle has limits.** An attacker with many addresses, which IPv6 makes cheap, meets only
  the limit per account, and may try a few passwords on each of many accounts. Requests sent at
  the same moment can go a few guesses over the limit.
- **Staff see every locked name and address,** and may lift lockouts as often as they like; each
  time is audited.
- **There is no second factor and no single sign-on.** A stolen password is enough to log in.
- **Kanon connects to its database as the owner, with every right.** The triggers stop its ordinary
  code from changing the audit log or a published version, and a defect in that code. They would not
  stop an attacker who got `web` or the worker to run SQL or code of their own, who could switch them
  off. No role with fewer rights is set up.
- **Parsers run with the worker's rights.** The child process bounds time and memory. It is not a
  sandbox: a flaw in a parsing library that runs code would reach what the worker reaches. There
  is no OCR in Kanon, so no OCR engine needs a sandbox.
- **Files are not scanned for malware.** A downloaded document is as its uploader made it.
- **A hostile document can rank high.** Text written to resemble a requirement is proposed as
  evidence for it. A person still has to accept it.
- **An issued report outlives its documents.** It keeps the passages it quotes after the document
  is deleted, because it was issued.
- **Deleting a document takes its labels from a frozen gold set.** The
  confirmation page says so.
- **Whoever imports a gold set is believed about its labellers.** The labels
  are shown as imported, and by whom.
- **API requests are not limited in number.** A valid token can load the server.
