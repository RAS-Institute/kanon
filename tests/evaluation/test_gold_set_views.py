"""The gold set pages: where they exist, what a labeller is and is not shown, and a whole corpus
labelled over HTTP."""

import json
import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.documents.services.delete import delete
from kanon.evaluation.models import GoldLabel, GoldReading, GoldSet
from kanon.evaluation.selectors import (
    Pair,
    gold_documents,
    has_read,
    labels_on,
    left_to_read,
    pairs_of,
    passages_to_label,
)
from kanon.evaluation.services.label import freeze
from kanon.evaluation.services.transfer import export_gold_set
from kanon.evaluation.views import label_url
from tests.factories import (
    import_published_catalogue,
    label_pair,
    logged_in_member,
    make_gold_set,
    make_member,
    make_organisation,
    make_ready_document,
    read_every_pair,
)

TEXTS = ["Backups are tested.", "Visitors sign in.", "Systems have an owner."]
LIST = reverse("evaluation:gold-sets")


def gold_set_url(gold_set: GoldSet, name: str = "gold-set") -> str:
    return reverse(f"evaluation:{name}", args=[gold_set.public_id])


def log_in(client: Client, user: User, organisation: Organisation) -> None:
    client.force_login(user)
    client.post(reverse("accounts:switch-organisation", args=[organisation.public_id]))


def pages_of(gold_set: GoldSet) -> list[str]:
    """Every page of the gold set, and the pages that make one."""
    return [
        LIST,
        reverse("evaluation:create"),
        reverse("evaluation:import"),
        gold_set_url(gold_set),
        label_url(gold_set, pairs_of(gold_set)[0]),
        gold_set_url(gold_set, "freeze"),
        gold_set_url(gold_set, "export"),
    ]


def ticked(page: str) -> set[int]:
    """The ids of the passages whose box the page shows ticked."""
    boxes = re.findall(r'<input type="checkbox"[^>]*>', page)
    return {
        int(match[1])
        for box in boxes
        if "checked" in box and (match := re.search(r'value="(\d+)"', box))
    }


# Where the pages exist


@pytest.mark.django_db
def test_no_gold_set_page_exists_in_an_ordinary_organisation(client: Client) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    log_in(client, owner, gold_set.organisation)
    assert f'href="{LIST}"' in client.get(reverse("documents:list")).content.decode()
    # The same person, the same set: only the organisation's flag changes.
    Organisation.objects.filter(pk=gold_set.organisation.pk).update(is_evaluation=False)

    for page in pages_of(gold_set):
        assert client.get(page).status_code == 404, page
        assert client.post(page).status_code == 404, page
    assert f'href="{LIST}"' not in client.get(reverse("documents:list")).content.decode()


@pytest.mark.django_db
def test_a_labeller_of_one_organisation_reaches_no_gold_set_of_another(client: Client) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    read_every_pair(gold_set, owner)
    organisation = make_organisation(is_evaluation=True)
    intruder = logged_in_member(client, organisation, Role.OWNER)
    pair = pairs_of(gold_set)[0]

    listing = client.get(LIST)
    of_the_set = pages_of(gold_set)[3:]

    assert listing.status_code == 200
    assert gold_set.name not in listing.content.decode()
    for page in of_the_set:
        assert client.get(page).status_code == 404, page
    assert client.post(label_url(gold_set, pair), {"reading": "read"}).status_code == 404
    assert client.post(gold_set_url(gold_set, "freeze")).status_code == 404
    gold_set.refresh_from_db()
    assert not gold_set.is_frozen
    assert not has_read(gold_set, pair, intruder)


@pytest.mark.django_db
def test_a_viewer_sees_the_progress_and_may_not_label(client: Client) -> None:
    gold_set, _ = make_gold_set([TEXTS])
    logged_in_member(client, gold_set.organisation, Role.VIEWER)
    label = label_url(gold_set, pairs_of(gold_set)[0])

    page = client.get(gold_set_url(gold_set))

    assert page.status_code == 200
    assert label not in page.content.decode()
    for url in (label, gold_set_url(gold_set, "freeze"), reverse("evaluation:create")):
        assert client.get(url).status_code == 403
        assert client.post(url).status_code == 403


# Labelling


@pytest.mark.django_db
def test_a_person_labels_a_ten_document_corpus_without_seeing_any_model_output(
    client: Client,
) -> None:
    """The whole story, from the empty organisation to the frozen set."""
    import_published_catalogue()
    organisation = make_organisation(is_evaluation=True)
    user = logged_in_member(client, organisation, Role.REVIEWER)
    documents = [make_ready_document(organisation, user, TEXTS) for _ in range(10)]
    create = reverse("evaluation:create")
    version = re.search(r'<option value="(\d+)"', client.get(create).content.decode())
    assert version is not None

    with CaptureQueriesContext(connection) as captured:
        page = client.post(
            create,
            {
                "name": "Corpus",
                "catalogue_version": version[1],
                "documents": [document.pk for document in documents],
            },
            follow=True,
        )
        gold_set = GoldSet.objects.for_organisation(organisation).get()
        page = client.get(page.context["next_url"])
        for _ in pairs_of(gold_set):
            first_passage = page.context["passages"][0]
            page = client.post(
                page.request["PATH_INFO"],
                {"passages": [first_passage.pk], "reading": "read"},
                follow=True,
            )
        client.post(gold_set_url(gold_set, "freeze"))

    gold_set.refresh_from_db()
    assert gold_set.is_frozen
    assert "You have read every document for every requirement." in page.content.decode()
    assert GoldReading.objects.for_organisation(organisation).count() == 20
    assert GoldLabel.objects.for_organisation(organisation).count() == 20
    statements = [query["sql"] for query in captured]
    assert any('"evaluation_goldlabel"' in sql for sql in statements)
    # No proposal, no vector, no run: nothing of matching, and no call to a model.
    assert not [sql for sql in statements if '"matching_' in sql or '"ai_' in sql]


@pytest.mark.django_db
def test_the_labelling_page_shows_the_passages_in_reading_order_with_nothing_ticked(
    client: Client,
) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    log_in(client, owner, gold_set.organisation)
    pair = pairs_of(gold_set)[0]

    page = client.get(label_url(gold_set, pair))

    content = page.content.decode()
    assert pair.requirement.text in content
    places = [content.index(text) for text in TEXTS]
    assert places == sorted(places)
    assert ticked(page.content.decode()) == set()


@pytest.mark.django_db
def test_a_labeller_sees_their_own_labels_and_not_anothers(client: Client) -> None:
    gold_set, first = make_gold_set([TEXTS])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    pair = pairs_of(gold_set)[0]
    label_pair(gold_set, pair, first, [0])
    label_pair(gold_set, pair, second, [2])
    log_in(client, second, gold_set.organisation)

    page = client.get(label_url(gold_set, pair))

    assert ticked(page.content.decode()) == labels_on(gold_set, pair, second)
    assert first.email not in page.content.decode()


@pytest.mark.django_db
def test_an_open_gold_set_shows_no_agreement_and_gives_no_file(client: Client) -> None:
    """Either would tell a labeller something of what the other marked."""
    gold_set, first = make_gold_set([TEXTS])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    for labeller in (first, second):
        read_every_pair(gold_set, labeller)
    log_in(client, second, gold_set.organisation)

    page = client.get(gold_set_url(gold_set))
    export = client.get(gold_set_url(gold_set, "export"), follow=True)

    assert "kappa" not in page.content.decode()
    assert gold_set_url(gold_set, "export") not in page.content.decode()
    assert "Freeze it before exporting it." in export.content.decode()


@pytest.mark.django_db
def test_saving_as_not_finished_keeps_the_ticks_and_stays_on_the_document(client: Client) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    log_in(client, owner, gold_set.organisation)
    pair = pairs_of(gold_set)[0]
    passage = passages_to_label(pair.document)[1]

    page = client.post(
        label_url(gold_set, pair),
        {"passages": [passage.pk], "reading": "unfinished"},
        follow=True,
    )

    assert page.redirect_chain == [(label_url(gold_set, pair), 302)]
    assert ticked(page.content.decode()) == {passage.pk}
    assert not has_read(gold_set, pair, owner)


@pytest.mark.django_db
@pytest.mark.parametrize("data", [{}, {"passages": ["0"], "reading": "read"}])
def test_a_form_without_a_button_or_with_a_foreign_passage_saves_nothing(
    client: Client, data: dict[str, object]
) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    log_in(client, owner, gold_set.organisation)
    pair = pairs_of(gold_set)[0]

    page = client.post(label_url(gold_set, pair), data, follow=True)

    assert "The form was not accepted" in page.content.decode()
    assert not has_read(gold_set, pair, owner)


# Freezing, agreement and the file


@pytest.mark.django_db
def test_the_freeze_page_lists_what_is_missing_and_offers_no_button(client: Client) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    log_in(client, owner, gold_set.organisation)
    label_pair(gold_set, pairs_of(gold_set)[0], owner)
    (missing,) = left_to_read(gold_set)

    page = client.get(gold_set_url(gold_set, "freeze"))
    refused = client.post(gold_set_url(gold_set, "freeze"), follow=True)

    assert f"<li>{missing}</li>" in page.content.decode()
    assert "Freeze for good" not in page.content.decode()
    assert str(missing) in refused.content.decode()
    gold_set.refresh_from_db()
    assert not gold_set.is_frozen


def frozen_by_two(client: Client) -> tuple[GoldSet, Pair, User, User]:
    gold_set, first = make_gold_set([TEXTS])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    pair = pairs_of(gold_set)[0]
    for labeller, ordinals in ((first, [0, 1]), (second, [1])):
        read_every_pair(gold_set, labeller)
        label_pair(gold_set, pair, labeller, ordinals)
    freeze(gold_set, first)
    gold_set.refresh_from_db()
    log_in(client, second, gold_set.organisation)
    return gold_set, pair, first, second


@pytest.mark.django_db
def test_a_frozen_gold_set_shows_the_agreement_and_refuses_a_label(client: Client) -> None:
    gold_set, pair, _, second = frozen_by_two(client)

    page = client.get(gold_set_url(gold_set)).content.decode()
    label = client.get(label_url(gold_set, pair)).content.decode()
    refused = client.post(label_url(gold_set, pair), {"reading": "read"}, follow=True)

    # Of three passages: one marked by both, one by the first only, one by neither.
    assert "0.50 (1 of 2)" in page
    assert "0.40" in page
    assert '<button type="submit" name="reading"' not in label
    assert "This gold set is frozen" in refused.content.decode()
    assert len(labels_on(gold_set, pair, second)) == 1


@pytest.mark.django_db
def test_a_deleted_document_is_named_as_missing_on_the_gold_sets_page(client: Client) -> None:
    gold_set, pair, first, _ = frozen_by_two(client)
    log_in(client, first, gold_set.organisation)
    client.post(reverse("documents:delete", args=[pair.document.document.public_id]))

    page = client.get(gold_set_url(gold_set)).content.decode()

    assert "1 document of this gold set was deleted since it was created" in page


@pytest.mark.django_db
def test_a_set_with_no_document_left_says_so_and_is_not_exported(client: Client) -> None:
    gold_set, _, first, _ = frozen_by_two(client)
    for chosen in gold_documents(gold_set):
        delete(chosen.document, first)

    page = client.get(gold_set_url(gold_set)).content.decode()
    refused = client.get(gold_set_url(gold_set, "export"), follow=True)

    assert "The labels went with the deleted documents" in page
    assert "Only one person labelled this set" not in page
    assert refused.redirect_chain == [(gold_set_url(gold_set), 302)]
    assert "Every document of this gold set was deleted" in refused.content.decode()


@pytest.mark.django_db
def test_a_set_one_person_labelled_says_there_is_no_agreement(client: Client) -> None:
    gold_set, owner = make_gold_set([TEXTS])
    read_every_pair(gold_set, owner)
    freeze(gold_set, owner)
    log_in(client, owner, gold_set.organisation)

    page = client.get(gold_set_url(gold_set)).content.decode()

    assert "Only one person labelled this set" in page
    assert "The labels went with the deleted documents" not in page


@pytest.mark.django_db
def test_only_an_owner_is_offered_the_import(client: Client) -> None:
    gold_set, _ = make_gold_set([TEXTS])
    import_page = reverse("evaluation:import")

    logged_in_member(client, gold_set.organisation, Role.REVIEWER)
    of_a_reviewer = client.get(LIST).content.decode()
    refused = [client.get(import_page).status_code, client.post(import_page).status_code]
    logged_in_member(client, gold_set.organisation, Role.OWNER)
    of_an_owner = client.get(LIST).content.decode()

    assert import_page not in of_a_reviewer
    assert refused == [403, 403]
    assert import_page in of_an_owner


@pytest.mark.django_db
def test_a_frozen_gold_set_is_downloaded_and_imported_again(client: Client) -> None:
    gold_set, pair, first, second = frozen_by_two(client)
    log_in(client, first, gold_set.organisation)

    download = client.get(gold_set_url(gold_set, "export"))
    page = client.post(
        reverse("evaluation:import"),
        {
            "name": "Copy",
            "file": SimpleUploadedFile("gold-set.json", download.content),
            "labellers": f"{first.email}\n\n {second.email} \n",
        },
        follow=True,
    )

    assert download["Content-Disposition"].startswith("attachment;")
    copy = GoldSet.objects.for_organisation(gold_set.organisation).get(name="Copy")
    assert page.redirect_chain == [(gold_set_url(copy), 302)]
    assert labels_on(copy, pair, first) == labels_on(gold_set, pair, first)
    note = "The labels of this gold set were imported from a file by"
    assert f"{note} {first.email}." in page.content.decode()
    assert note not in client.get(gold_set_url(gold_set)).content.decode()


@pytest.mark.django_db
def test_the_import_page_shows_each_problem_of_the_file_escaped(client: Client) -> None:
    gold_set, _, first, second = frozen_by_two(client)
    log_in(client, first, gold_set.organisation)
    content = json.loads(export_gold_set(gold_set, first))
    for reading in content["labellers"][0]["readings"]:
        reading["requirement"] += "<script>"

    page = client.post(
        reverse("evaluation:import"),
        {
            "name": "Copy",
            "file": SimpleUploadedFile("gold-set.json", json.dumps(content).encode()),
            "labellers": f"{first.email}\n{second.email}",
        },
    )

    assert page.status_code == 200
    assert page.content.decode().count("&lt;script&gt;") == 2
    assert "<script>" not in page.content.decode()
