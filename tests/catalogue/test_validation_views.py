"""The validation interface and the catalogue browser, through HTTP."""

import re
from dataclasses import asdict
from pathlib import Path

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    Requirement,
    ValidationDecision,
    Verdict,
    VersionState,
)
from kanon.catalogue.services.publish import publish
from kanon.catalogue.services.validate import reading_of
from tests.factories import (
    import_catalogue,
    make_member,
    make_organisation,
    make_validation_decision,
    make_validator,
    version_url,
)
from tests.kanon_catalogue.fixture_bundle import minimal_copy, replace_in

ART1 = "example:art1"
ART1_TEXT = (
    "Each entity shall keep an up-to-date inventory of the network and information systems it "
    "operates"
)


def logged_in_validator(client: Client) -> User:
    validator = make_validator()
    client.force_login(validator)
    return validator


def record_url(version: CatalogueVersion, kind: str, key: str) -> str:
    return reverse("catalogue:record", args=[version.framework, version.version, kind, key])


def provision_url(layer: NationalLayerVersion, key: str) -> str:
    catalogue = layer.catalogue_version
    args = [catalogue.framework, catalogue.version, layer.member_state, layer.version, key]
    return reverse("catalogue:provision", args=args)


def publish_url(version: CatalogueVersion) -> str:
    return reverse("catalogue:publish-catalogue", args=[version.framework, version.version])


def decide_over_http(
    client: Client, version: CatalogueVersion, key: str, verdict: Verdict, note: str = ""
) -> str:
    """Posts the decision form as the record page renders it; returns the redirect target."""
    requirement = Requirement.objects.get(catalogue_version=version, key=key)
    response = client.post(
        record_url(version, "requirement", key),
        {"verdict": verdict, "note": note, **asdict(reading_of(requirement))},
    )
    assert response.status_code == 302
    return str(response["Location"])


def validation_pages(version: CatalogueVersion) -> list[str]:
    return [
        reverse("catalogue:validation"),
        version_url(version),
        record_url(version, "requirement", ART1),
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("is_staff", "is_validator"),
    [(True, False), (False, True), (False, False)],
    ids=["staff-not-validator", "validator-not-staff", "organisation-user"],
)
def test_a_non_validator_gets_403_on_every_validation_page(
    client: Client, *, is_staff: bool, is_validator: bool
) -> None:
    version = import_catalogue().catalogue_version
    user = make_member(make_organisation(), Role.OWNER)
    User.objects.filter(pk=user.pk).update(is_staff=is_staff, is_validator=is_validator)
    client.force_login(user)

    statuses = [client.get(url).status_code for url in validation_pages(version)]
    decision = client.post(
        record_url(version, "requirement", ART1), {"verdict": "accepted", "content_hash": "x"}
    )
    publication = client.post(publish_url(version), {"acknowledge_unvalidated": "4"})

    assert statuses == [403, 403, 403]
    assert (decision.status_code, publication.status_code) == (403, 403)
    assert not ValidationDecision.objects.exists()
    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.DRAFT


@pytest.mark.django_db
def test_an_anonymous_visitor_is_sent_to_log_in(client: Client) -> None:
    version = import_catalogue().catalogue_version

    responses = [client.get(url) for url in validation_pages(version)]

    assert all(response.status_code == 302 for response in responses)
    assert all("/accounts/login/" in response["Location"] for response in responses)


@pytest.mark.django_db
def test_the_uploader_gets_no_decision_form_and_their_post_is_refused(client: Client) -> None:
    uploader = make_validator()
    version = import_catalogue(uploaded_by=uploader).catalogue_version
    client.force_login(uploader)

    page = client.get(record_url(version, "requirement", ART1)).content.decode()
    decide_over_http(client, version, ART1, Verdict.ACCEPTED)

    assert 'value="accepted"' not in page
    assert "You uploaded an import of this version" in page
    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_rejecting_without_a_note_over_http_records_nothing(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    target = decide_over_http(client, version, ART1, Verdict.REJECTED, note="  ")
    page = client.get(target).content.decode()

    assert target == record_url(version, "requirement", ART1)
    assert "Say in the note why the record is rejected." in page
    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_a_decision_form_that_does_not_validate_is_reported_and_records_nothing(
    client: Client,
) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    response = client.post(
        record_url(version, "requirement", ART1), {"verdict": "maybe"}, follow=True
    )

    assert "The form was not accepted" in response.content.decode()
    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_a_decision_on_text_that_changed_since_the_page_was_read_is_refused(
    client: Client,
) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    response = client.post(
        record_url(version, "requirement", ART1),
        {"verdict": "accepted", "note": "", "content_hash": "0" * 64, "source_hash": ""},
    )

    assert response.status_code == 302
    assert "changed since you opened it" in client.get(response["Location"]).content.decode()
    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_every_decision_over_http_leaves_an_audit_event(client: Client) -> None:
    version = import_catalogue().catalogue_version
    validator = logged_in_validator(client)

    decide_over_http(client, version, ART1, Verdict.ACCEPTED)
    decide_over_http(client, version, "example:art2", Verdict.REJECTED, note="Wrong article.")

    events = AuditEvent.objects.filter(action=actions.VALIDATION_DECISION_RECORDED)
    decisions = ValidationDecision.objects.order_by("id")
    assert [event.target_id for event in events.order_by("id")] == [
        str(decision.pk) for decision in decisions
    ]
    assert {event.actor for event in events} == {validator}
    assert [event.data["verdict"] for event in events.order_by("id")] == ["accepted", "rejected"]


@pytest.mark.django_db
def test_the_record_page_shows_the_quotation_highlighted_in_its_source(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    page = client.get(record_url(version, "requirement", ART1)).content.decode()

    assert f"<mark>{ART1_TEXT}</mark>" in page
    # Context from the snapshot on both sides, which the record's own text does not hold.
    assert "Article 1 <mark>Each entity" in page
    assert "operates</mark>, and shall review that inventory at least once a year." in page


@pytest.mark.django_db
def test_the_record_page_shows_the_source_and_the_decision_history(client: Client) -> None:
    version = import_catalogue().catalogue_version
    requirement = Requirement.objects.get(catalogue_version=version, key=ART1)
    make_validation_decision(requirement, Verdict.REJECTED, note="Cut short.")
    logged_in_validator(client)

    page = client.get(record_url(version, "requirement", ART1)).content.decode()

    source = requirement.source
    assert source.title in page
    assert source.identifier in page
    assert f'href="{source.url}"' in page
    assert source.fetched_at.isoformat() in page
    assert "Cut short." in page


@pytest.mark.django_db
def test_a_provision_is_shown_beside_its_requirement_with_its_summary_marked(
    client: Client,
) -> None:
    result = import_catalogue()
    layer = result.layers[0].layer_version
    logged_in_validator(client)

    page = client.get(provision_url(layer, "xx:example-law:s5")).content.decode()

    side_by_side = page[page.index('class="side-by-side"') :]
    assert side_by_side.index(ART1_TEXT) < side_by_side.index(
        "An operator keeps a list of its network and information systems"
    )
    assert "Relation: Implements" in page
    assert "Summary (not legal text)" in page
    assert "Written by a person" in page
    assert "Operators keep and review a list of their systems." in page


@pytest.mark.django_db
def test_an_evidence_example_page_names_its_requirement(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    page = client.get(record_url(version, "evidence_example", "example:art1:ev-001"))

    assert page.status_code == 200
    assert record_url(version, "requirement", ART1) in page.content.decode()


@pytest.mark.django_db
def test_an_unknown_record_kind_or_key_is_404(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    assert client.get(record_url(version, "source", "example-act")).status_code == 404
    assert client.get(record_url(version, "requirement", "example:art9")).status_code == 404


@pytest.mark.django_db
def test_the_version_page_filters_records_by_state_kind_and_member_state(client: Client) -> None:
    version = import_catalogue().catalogue_version
    make_validation_decision(
        Requirement.objects.get(catalogue_version=version, key=ART1), Verdict.ACCEPTED
    )
    logged_in_validator(client)

    def keys(**query: str) -> set[str]:
        page = client.get(version_url(version), query).content.decode()
        return set(re.findall(r'<a href="[^"]+/">([a-z0-9:.-]+)</a>', page))

    assert keys(state="accepted") == {ART1}
    assert keys(kind="evidence_example") == {"example:art1:ev-001"}
    assert keys(member_state="XX") == {"xx:example-law:s5", "xx:art2:none-found"}
    assert len(keys()) == 5


@pytest.mark.django_db
def test_the_versions_page_lists_each_version_with_its_counts(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    page = client.get(reverse("catalogue:validation")).content.decode()

    assert str(version) in page
    assert version_url(version) in page
    assert "XX 0.1" in page


@pytest.mark.django_db
def test_a_validator_walks_a_version_from_first_record_to_publish_with_accept_and_next(
    client: Client,
) -> None:
    """The keyboard path: the focused control on each page is the next step, so Enter alone
    walks every record and then publishes."""
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    def focused_target(url: str) -> str:
        page = client.get(url).content.decode()
        focused = re.findall(r"<(a|button)[^>]*\bautofocus\b[^>]*>", page)
        assert len(focused) == 1, focused
        return page

    page = focused_target(version_url(version))
    url = re.search(r'<a[^>]*href="([^"]+)"[^>]*autofocus', page, re.S)
    assert url is not None
    current = url.group(1)
    visited = []
    while current != version_url(version):
        page = focused_target(current)
        assert re.search(r'value="accepted"\s+accesskey="a"\s+autofocus', page)
        # The hidden fields carry the hashes the page showed; an empty one has no value.
        hashes = dict(
            re.findall(r'name="(content_hash|source_hash)"(?: value="([0-9a-f]*)")?', page)
        )
        assert hashes.keys() == {"content_hash", "source_hash"}
        visited.append(current)
        assert len(visited) <= 5, "a decision was refused and the walk stayed on a record"
        response = client.post(current, {"verdict": "accepted", **hashes})
        current = response["Location"]

    page = focused_target(current)
    assert re.search(r"<button type=\"submit\"\s+autofocus>", page)
    client.post(publish_url(version), {})

    assert len(visited) == 5
    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.PUBLISHED


@pytest.mark.django_db
def test_publishing_with_unvalidated_records_needs_their_count_typed(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in_validator(client)

    page = client.get(version_url(version)).content.decode()
    client.post(publish_url(version), {"acknowledge_unvalidated": "2"})
    refused = CatalogueVersion.objects.get(pk=version.pk).state
    client.post(publish_url(version), {"acknowledge_unvalidated": "3"})

    assert "3 records are unvalidated. Type 3" in page
    assert refused == VersionState.DRAFT
    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.PUBLISHED


@pytest.mark.django_db
def test_a_national_layer_is_published_from_the_version_page(client: Client) -> None:
    result = import_catalogue()
    version, layer = result.catalogue_version, result.layers[0].layer_version
    logged_in_validator(client)
    client.post(publish_url(version), {"acknowledge_unvalidated": "3"})

    args = [version.framework, version.version, layer.member_state, layer.version]
    client.post(reverse("catalogue:publish-layer", args=args), {"acknowledge_unvalidated": "2"})

    assert NationalLayerVersion.objects.get(pk=layer.pk).state == VersionState.PUBLISHED


@pytest.mark.django_db
def test_an_organisation_user_never_sees_a_draft_version(client: Client) -> None:
    draft = import_catalogue().catalogue_version
    client.force_login(make_member(make_organisation(), Role.VIEWER))

    listing = client.get(reverse("catalogue:browse")).content.decode()
    browse = reverse("catalogue:browse-version", args=[draft.framework, draft.version])

    assert client.get(browse).status_code == 404
    assert str(draft) not in listing


@pytest.mark.django_db
def test_the_browser_shows_a_published_version_and_each_records_state(client: Client) -> None:
    result = import_catalogue()
    version = result.catalogue_version
    for requirement in Requirement.objects.filter(catalogue_version=version):
        make_validation_decision(requirement, Verdict.ACCEPTED)
    for example in EvidenceExample.objects.filter(requirement__catalogue_version=version):
        make_validation_decision(example, Verdict.ACCEPTED)
    publish(version, make_validator())
    client.force_login(make_member(make_organisation(), Role.VIEWER))

    listing = client.get(reverse("catalogue:browse")).content.decode()
    page = client.get(
        reverse("catalogue:browse-version", args=[version.framework, version.version])
    )

    content = page.content.decode()
    assert str(version) in listing
    assert ART1_TEXT in content
    assert content.count("<strong>Accepted</strong>") == 3
    # The national layer is still a draft, so none of its provisions is shown.
    assert "xx:example-law:s5" not in content


def article_of(content: str, key: str) -> str:
    """The `<article>` of the record with this key on a browser page."""
    match = re.search(
        rf"<article[^>]*>(?:(?!</article>).)*<code>{re.escape(key)}</code>.*?</article>",
        content,
        re.S,
    )
    assert match is not None, key
    return match.group(0)


@pytest.mark.django_db
def test_the_browser_names_each_provisions_requirement_and_relation(client: Client) -> None:
    result = import_catalogue()
    version, layer = result.catalogue_version, result.layers[0].layer_version
    validator = make_validator()
    publish(version, validator, acknowledge_unvalidated=3)
    publish(layer, validator, acknowledge_unvalidated=2)
    client.force_login(make_member(make_organisation(), Role.VIEWER))

    content = client.get(
        reverse("catalogue:browse-version", args=[version.framework, version.version])
    ).content.decode()

    implementing = article_of(content, "xx:example-law:s5")
    assert "<code>example:art1</code> Inventory of systems" in implementing
    assert "Relation: Implements" in implementing
    none_found = article_of(content, "xx:art2:none-found")
    assert "<code>example:art2</code> Incident reporting" in none_found
    assert "Relation: None found" in none_found
    assert "Searched the whole text of the Example National Law" in none_found


@pytest.mark.django_db
def test_the_version_pages_show_the_catalogue_files_title_and_applicability_note(
    client: Client, tmp_path: Path
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        "catalogue.yaml",
        'base_act: "EXAMPLE-ACT-1"',
        'base_act: "EXAMPLE-ACT-1"\napplicability_note: "Applies to example entities."',
    )
    version = import_catalogue(root).catalogue_version
    logged_in_validator(client)
    validation_page = client.get(version_url(version)).content.decode()
    publish(version, make_validator(), acknowledge_unvalidated=3)
    browse_page = client.get(
        reverse("catalogue:browse-version", args=[version.framework, version.version])
    ).content.decode()

    for page in (validation_page, browse_page):
        assert "Example framework (invented for tests)" in page
        assert "EXAMPLE-ACT-1" in page
        assert "Applies to example entities." in page


@pytest.mark.django_db
def test_an_earlier_uploader_gets_no_decision_form_after_another_user_replaced_the_draft(
    client: Client, tmp_path: Path
) -> None:
    first = make_validator()
    import_catalogue(uploaded_by=first)
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"')
    version = import_catalogue(root, make_validator()).catalogue_version
    client.force_login(first)

    page = client.get(record_url(version, "requirement", ART1)).content.decode()
    decide_over_http(client, version, ART1, Verdict.ACCEPTED)

    assert 'value="accepted"' not in page
    assert "You uploaded an import of this version" in page
    assert not ValidationDecision.objects.exists()
