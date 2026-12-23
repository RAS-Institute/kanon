# Acceptance of release 0.1

What release 0.1 must do, the tests that prove it, and one check of each capability by hand on the
deployed instance. The owner makes the checks and ticks them: write `[x]` in the last column.
`tests/acceptance/test_acceptance_document.py` checks that each test named here exists.

`tests/acceptance/test_walkthrough.py::test_an_organisation_gets_from_its_documents_to_a_gap_report`
goes through all eight in one story, with invented texts and a fake model. `scripts/stack_test.sh`
tells the same story to the production image, before and after restoring a backup.

## Before you start

- Kanon is installed as [deploy/RUNBOOK.md](../deploy/RUNBOOK.md) describes, and `./check.sh` prints
  four lines that begin with `ok`.
- The NIS2 catalogue is published, with the national layers for Bulgaria and Italy.
- You are a reviewer or an owner of an organisation, and have chosen it.
- You have three documents of your own at hand: a PDF whose text you can select, a DOCX with headings
  and a Markdown file. One of them is in Bulgarian or Italian.

Go through the rows in order: each uses what the one before it left.

## The eight capabilities

| # | Capability | Proved by | Check by hand: do this, see that | Done |
|---|---|---|---|---|
| K1 | Read PDF, DOCX and Markdown into passages that keep their place | `tests/acceptance/test_k1_ingestion.py::test_each_format_becomes_passages_that_show_their_file_and_page_or_heading`, `tests/acceptance/test_k1_ingestion.py::test_a_pdf_without_text_says_why_in_words_a_user_can_act_on` | **Documents**: upload the three files, then open each. Within a minute or so its state is *Ready* and its passages are listed. Compare one passage of each with the file: the text, and the page or heading above it, are right | [ ] |
| K2 | Requirement catalogue as versioned data, with ENISA's examples of evidence | `tests/catalogue/test_import.py::test_import_stores_quotations_verbatim_and_a_none_found_provision_without_text`, `tests/catalogue/test_import.py::test_the_server_refuses_a_quotation_its_source_does_not_contain`, `tests/catalogue/test_immutability.py::test_the_database_refuses_an_update_of_a_published_record`, `tests/catalogue/test_validation_views.py::test_the_browser_shows_a_published_version_and_each_records_state` | **Catalogue**: open the NIS2 version. It lists points (a) to (j) of Article 21(2) and the obligations of Article 23, each quoted with its source, and ENISA's examples of evidence. Each record shows its validation state | [ ] |
| K3 | National layers for Bulgaria and Italy as data | `tests/catalogue/test_validation_views.py::test_the_browser_names_each_provisions_requirement_and_relation`, `tests/matching/test_assess.py::test_a_national_provision_drives_a_match_for_a_passage_in_its_language`, `tests/security/test_threat_model.py::test_no_code_names_a_requirement_or_a_member_state` | On the same page, find the entries *National provision* marked (BG) and (IT). For one of each, the requirement, the relation and the text in its own language are there, and the text is the one in the official source | [ ] |
| K4 | Propose ranked passages, on local or EU-hosted models | `tests/acceptance/test_k4_proposals.py::test_a_run_started_on_its_page_ranks_the_passages_of_each_requirement`, `tests/ai/test_residency.py::test_residency_matrix`, `tests/ai/test_gateway.py::test_a_provider_outside_the_eu_is_refused_at_call_time_after_the_policy_changed` | **Assessment runs → Start an assessment run**: choose the version, BG, IT and the three documents, and start. (A new document can be chosen after about five minutes, once it is embedded.) When you reload the page, the state becomes *Ready*. Open a requirement that one of your documents deals with: the proposals have ranks, and the first ones are about its subject | [ ] |
| K5 | Coverage per requirement, with quoted and linked passages | `tests/acceptance/test_k5_k6.py::test_each_requirement_shows_its_status_and_the_accepted_passages_quoted_with_their_source`, `tests/matching/test_coverage.py::test_the_status_follows_the_four_definitions` | Accept one proposal of that requirement (**Accept…**, then **Confirm acceptance**) and go back to the run's page. The requirement's status is now *Partial* or *Evidence accepted*, the passage is quoted beside it, and its link opens the document that holds it | [ ] |
| K6 | A person accepts or rejects; only accepted passages count | `tests/acceptance/test_k5_k6.py::test_only_a_proposal_a_person_accepted_counts`, `tests/matching/test_review.py::test_no_route_accepts_more_than_one_proposal_per_request`, `tests/matching/test_coverage.py::test_no_template_and_no_user_facing_string_uses_a_word_of_verdict` | On another requirement, **Reject** one proposal and leave the others. *Decision history* names you. On the run's page that requirement still says *None accepted*, and the rejected passage is not quoted | [ ] |
| K7 | Gap report per requirement and Member State, as Markdown, PDF and JSON | `tests/acceptance/test_k7_k8.py::test_a_reviewer_downloads_the_gap_report_in_three_formats`, `tests/reports/test_exporters.py::test_the_three_renderings_give_the_same_requirements_and_statuses` | On the run's page, **Gap reports of this run → Generate a gap report**. Reload until the PDF is there, and download all three. Each has the passage you accepted, the examples of evidence without any, and the provisions of Bulgaria and Italy. None quotes the passage you rejected | [ ] |
| K8 | Every report says which versions and models produced it | `tests/reports/test_builder.py::test_the_provenance_equals_the_runs_frozen_inputs`, `tests/reports/test_exporters.py::test_both_documents_show_every_source_hash_note_model_and_the_disclaimer` | Read *Provenance* at the start of the PDF. The Kanon version is the one `/healthz` shows; the catalogue version, both national layers and the embedding model are those on the run's page; each version has a hash. The Markdown and JSON files say the same | [ ] |

## Open before the release

The prototype 0.1.0a1 was published on 23 December 2026 with all of these open.

These are not code, and no test can prove them. The owner ticks each when it is done. Release 0.1 is
done, and the owner creates its tag, when this list and the table above are ticked.

- [ ] The NIS2 catalogue with the Bulgarian and Italian layers is in `catalogue/`, checked by a human
  validator, and the version in use is published.
- [ ] The ranking has been measured against labels that people made, and `docs/evaluation-0.1.md`
  holds the figure, whatever it is.
- [ ] Kanon runs on its own machine, set up from the runbook, with a nightly backup.
- [ ] The eight checks above are ticked on that machine.
- [ ] Private vulnerability reporting is turned on in the settings of the public repository, where
  `SECURITY.md` sends people. Until then the button it describes is not there.
- [ ] `SECURITY.md` names a second way to reach the maintainers, for people without a GitHub account,
  and says how soon a report is acknowledged.
- [ ] `SECURITY.md` names 0.1 as a supported version, in place of "no version is supported yet".
- [ ] `README.md` no longer says "not released yet", nor that the repository does not hold the NIS2
  catalogue.
- [ ] `CHANGELOG.md` gives the date of 0.1.0, in place of "not released yet".
