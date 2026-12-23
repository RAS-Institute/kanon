"""Plain functions that build test data: `make_user`, `make_organisation`, and so on.

Each test calls the ones it needs and gets fresh rows; there are no fixtures with hidden state
shared between tests (docs/ARCHITECTURE.md section 9). Later PRs add the functions with their
models. The small steps that several test packages repeat, such as logging a member in, are here
too.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from cryptography.fernet import Fernet
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from pytest_django import Settings

from kanon.accounts.models import Membership, Organisation, User
from kanon.accounts.permissions import Role, Scope
from kanon.accounts.tokens import IssuedToken, create_token
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.services import deactivate_profile
from kanon.catalogue.models import (
    CatalogueVersion,
    NationalLayerVersion,
    ValidationDecision,
    Verdict,
    VersionState,
)
from kanon.catalogue.selectors import ValidatedRecord, source_hash, version_summary
from kanon.catalogue.services.import_bundle import ImportResult, import_bundle
from kanon.catalogue.services.publish import publish, replaced_layer
from kanon.documents.chunking import CHUNKER_VERSION, passage_text_hash
from kanon.documents.models import Document, Passage, PassageGeneration
from kanon.documents.parsing.registry import parser_version_for
from kanon.documents.services.upload import upload
from kanon.evaluation.models import GoldSet
from kanon.evaluation.selectors import Pair, gold_documents, pairs_of, passages_to_label
from kanon.evaluation.services.create import create_gold_set
from kanon.evaluation.services.label import freeze, save_labels
from kanon.matching.models import AssessmentRun
from kanon.matching.services.create_run import RunInputs, create_run
from kanon.matching.services.embed import embed_document
from kanon.matching.spaces import current_space
from kanon_catalogue.loader import load_bundle
from tests.kanon_catalogue.fixture_bundle import MINIMAL

TEST_PASSWORD = "correct horse battery staple"  # noqa: S105 -- test data, not a secret


def make_user(email: str | None = None, *, password: str | None = None, **fields: object) -> User:
    """A user; without a password the account cannot log in, which keeps hashing out of tests
    that log in with `client.force_login`."""
    return User.objects.create_user(
        email or f"{uuid.uuid4().hex[:12]}@example.org", password, **fields
    )


def make_superuser() -> User:
    """An active superuser: the only user who may change user accounts."""
    return make_user(is_staff=True, is_superuser=True)


def make_organisation(name: str = "Example organisation", **fields: object) -> Organisation:
    return Organisation.objects.create(name=name, slug=f"org-{uuid.uuid4().hex[:12]}", **fields)


def make_membership(user: User, organisation: Organisation, role: Role) -> Membership:
    return Membership.objects.create(user=user, organisation=organisation, role=role)


def make_member(organisation: Organisation, role: Role, email: str | None = None) -> User:
    """A new user holding `role` in the organisation."""
    user = make_user(email)
    make_membership(user, organisation, role)
    return user


def make_api_token(
    user: User, scopes: Iterable[Scope], organisation: Organisation | None = None
) -> IssuedToken:
    """A token issued through the service, as a user would get it: the plaintext is returned
    here and nowhere else."""
    return create_token(user, name="Test token", scopes=scopes, organisation=organisation)


def make_validator() -> User:
    """Active staff who may sign off catalogue records and publish versions."""
    return make_user(is_staff=True, is_validator=True)


def import_catalogue(path: Path = MINIMAL, uploaded_by: User | None = None) -> ImportResult:
    """Import the bundle at `path` (the committed minimal bundle by default) through the
    service, uploaded by a new staff user unless one is given."""
    return import_bundle(load_bundle(path), uploaded_by or make_user(is_staff=True))


def publish_counted(
    version: CatalogueVersion | NationalLayerVersion, validator: User | None = None
) -> CatalogueVersion | NationalLayerVersion:
    """Publish the version through the service, acknowledging its current unvalidated count and
    the layer it currently withdraws."""
    unvalidated = version_summary(version).unvalidated
    replaced = replaced_layer(version)
    return publish(
        version,
        validator or make_validator(),
        acknowledge_unvalidated=unvalidated,
        withdraws="" if replaced is None else replaced.version,
    ).published


def make_validation_decision(
    record: ValidatedRecord, verdict: Verdict, validator: User | None = None, note: str = ""
) -> ValidationDecision:
    """A decision on the record's current text and source, written straight to the database;
    tests of the rules for deciding go through `services.validate`."""
    return ValidationDecision.objects.create(
        record_type=record.record_type,
        record_id=record.pk,
        content_hash=record.content_hash,
        source_hash=source_hash(record),
        verdict=verdict,
        note=note,
        validator=validator or make_validator(),
    )


def make_provider(region: Region = Region.EU, **fields: object) -> Provider:
    """An enabled provider with no API key, written straight to the database: no URL check, no
    audit event. Tests of those go through `kanon.ai.services`."""
    values: dict[str, object] = {
        "name": f"provider-{uuid.uuid4().hex[:12]}",
        "adapter_kind": AdapterKind.OPENAI_COMPATIBLE,
        "base_url": "https://models.example.org/v1",
        "is_enabled": True,
    }
    return Provider.objects.create(region=region, **(values | fields))


def make_model_profile(
    provider: Provider, role: ModelRole = ModelRole.EMBED, **fields: object
) -> ModelProfile:
    """An inactive profile; activate it through `kanon.ai.services.activate_profile`. An embed
    profile has the dimensions a passing connection test leaves on it, unless the test gives
    `dimensions=None` for one that was never tested."""
    values: dict[str, object] = {
        "model_name": f"model-{uuid.uuid4().hex[:8]}",
        "max_batch": 16,
        "max_input_chars": 2000,
        "dimensions": 384 if role == ModelRole.EMBED else None,
    }
    return ModelProfile.objects.create(provider=provider, role=role, **(values | fields))


def make_active_profile(
    role: ModelRole, adapter_kind: AdapterKind, base_url: str, **fields: object
) -> ModelProfile:
    """An active profile of the role on a new enabled `local` provider at `base_url`.

    `local` lets the base URL be a loopback IP literal, which the URL check accepts without
    asking a resolver, so no test touches a network. Activated directly, like `make_provider`
    writes directly: tests of activation go through `kanon.ai.services`.
    """
    provider = make_provider(Region.LOCAL, adapter_kind=adapter_kind, base_url=base_url)
    # No dimensions unless given: these tests' fake endpoints return short vectors.
    profile = make_model_profile(provider, role, **({"dimensions": None} | fields))
    ModelProfile.objects.filter(role=role, is_active=True).update(is_active=False)
    ModelProfile.objects.filter(pk=profile.pk).update(is_active=True)
    profile.refresh_from_db()
    return profile


def make_document(
    organisation: Organisation, uploader: User, *, name: str = "policy.md", content: bytes = b""
) -> Document:
    """A document uploaded through the service, with its file in the configured media root.
    Without `content`, a small Markdown file unique to this call."""
    body = content or f"# Policy {uuid.uuid4().hex}\n\nBackups are tested.\n".encode()
    return upload(organisation, uploader, SimpleUploadedFile(name, body), "", None)


def current_generation(document: Document) -> PassageGeneration:
    """The generation a reading of `document` by this Kanon would store."""
    return PassageGeneration(CHUNKER_VERSION, parser_version_for(document.media_type))


def make_passage(
    document: Document,
    ordinal: int = 0,
    text: str = "Backups are tested.",
    locator: dict[str, object] | None = None,
    generation: PassageGeneration | None = None,
) -> Passage:
    """A passage written directly, as ingestion would store it, in `generation` when given,
    else in the document's current generation or, while it has none, the one a reading would
    store; without `locator`, one with neither pages nor headings."""
    generation = generation or document.generation or current_generation(document)
    return Passage.objects.create(
        organisation_id=document.organisation_id,
        document=document,
        chunker_version=generation.chunker_version,
        parser_version=generation.parser_version,
        ordinal=ordinal,
        text=text,
        locator=locator or {"page_start": None, "page_end": None, "heading_path": []},
        char_start=0,
        char_end=len(text),
        text_hash=passage_text_hash(text),
    )


def import_published_catalogue(path: Path = MINIMAL) -> ImportResult:
    """Import the bundle at `path` and publish its catalogue version and every layer of it."""
    result = import_catalogue(path)
    publish_counted(result.catalogue_version)
    for layer in result.layers:
        publish_counted(layer.layer_version)
    return result


def make_ready_document(
    organisation: Organisation, uploader: User, texts: Sequence[str]
) -> Document:
    """A ready document whose current generation holds one passage per text, in order."""
    document = make_document(organisation, uploader)
    for ordinal, text in enumerate(texts):
        make_passage(document, ordinal, text)
    document.mark_ready(current_generation(document))
    return document


def embed_in_current_space(documents: Iterable[Document]) -> None:
    """Embed the documents, as the sweep would have by now; an active embed profile is needed."""
    space = current_space()
    assert space is not None, "no embed profile is active"
    for document in documents:
        embed_document(document.pk, document.organisation_id, space.pk)


def make_run(
    starter: User,
    catalogue_version: CatalogueVersion,
    documents: Sequence[Document],
    member_states: Sequence[str] = (),
) -> AssessmentRun:
    """A run created through the service, by a member of the documents' organisation, after
    embedding the documents in the current space (an active embed profile is needed)."""
    organisation = documents[0].organisation
    embed_in_current_space(documents)
    inputs = RunInputs("Example run", catalogue_version, member_states, documents)
    return create_run(organisation, starter, inputs)


def make_gold_set(texts_of_documents: Sequence[Sequence[str]]) -> tuple[GoldSet, User]:
    """An open gold set of a new evaluation organisation, on the published minimal catalogue
    (imported once per test), with one ready document per list of passage texts; and the
    organisation's owner."""
    version = CatalogueVersion.objects.filter(state=VersionState.PUBLISHED).first()
    version = version or import_published_catalogue().catalogue_version
    organisation = make_organisation(is_evaluation=True)
    owner = make_member(organisation, Role.OWNER)
    documents = [make_ready_document(organisation, owner, texts) for texts in texts_of_documents]
    return create_gold_set(organisation, owner, "Example gold set", version, documents), owner


def label_pair(
    gold_set: GoldSet,
    pair: Pair,
    labeller: User,
    ordinals: Iterable[int] = (),
    *,
    read: bool = True,
) -> None:
    """Mark the passages with these ordinals, through the service, as the labeller would."""
    passages = passages_to_label(pair.document).filter(ordinal__in=list(ordinals))
    save_labels(gold_set, pair, labeller, [passage.pk for passage in passages], read=read)


def read_every_pair(gold_set: GoldSet, labeller: User) -> None:
    """Mark every pair of the gold set as read by the labeller, with no passage marked."""
    for pair in pairs_of(gold_set):
        label_pair(gold_set, pair, labeller)


def make_frozen_gold_set(
    texts_of_documents: Sequence[Sequence[str]], marked: Mapping[str, Iterable[str]]
) -> tuple[GoldSet, User]:
    """A frozen gold set, its documents embedded, whose owner has read everything and marked, for
    each requirement key of `marked`, the passages with these texts; and its owner."""
    gold_set, owner = make_gold_set(texts_of_documents)
    for pair in pairs_of(gold_set):
        wanted = set(marked.get(pair.requirement.key, ()))
        passages = passages_to_label(pair.document)
        ordinals = [passage.ordinal for passage in passages if passage.text in wanted]
        label_pair(gold_set, pair, owner, ordinals)
    freeze(gold_set, owner)
    gold_set.refresh_from_db()
    embed_in_current_space(chosen.document for chosen in gold_documents(gold_set))
    return gold_set, owner


def without_rerank() -> None:
    """Deactivate the fakes' rerank profile, as the operator would."""
    profile = ModelProfile.objects.get(role=ModelRole.RERANK, is_active=True)
    deactivate_profile(None, profile)


def use_fernet_key(settings: Settings) -> None:
    """Give Kanon a key to encrypt provider API keys with."""
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()


def version_url(version: CatalogueVersion) -> str:
    """The validation page of a catalogue version."""
    return reverse("catalogue:validation-version", args=[version.framework, version.version])


def staff_client(client: Client) -> Client:
    """The client, logged in as a new superuser."""
    client.force_login(make_superuser())
    return client


def logged_in_member(client: Client, organisation: Organisation, role: Role) -> User:
    """A new member of the organisation, logged in, with it as their current organisation."""
    user = make_member(organisation, role)
    client.force_login(user)
    switched = client.post(reverse("accounts:switch-organisation", args=[organisation.public_id]))
    assert switched.status_code == 302
    return user
