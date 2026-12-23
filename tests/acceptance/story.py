"""The acceptance story of release 0.1 (K1 to K8), told over HTTP to any Kanon that runs.

It is written once and told in two places. `tests/acceptance/test_walkthrough.py` tells it to Kanon
in the test's own process, in every run of the gate. `tests/stack/walkthrough.py` tells it to the
production image behind a proxy, before and after a restore. What differs between the two (how to
reach Kanon, how to push a bundle, how the worker gets to run) is `Instance`; nothing here
imports Django, and everything that is checked is read from a page, a file or the API.

The people are those the rules in force ask for, which say more than the plan's one line: the
administrator who uploads the bundle may not sign off its records, so a validator who did not upload
it does that, and also publishes it here. The uploader could publish it only as a validator, and the
validator types the number of records left unvalidated, which the reports then show.
"""

import html
import json
import re
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final, NoReturn, Protocol

import httpx
from pypdf import PdfReader

import kanon
from kanon_catalogue.hashing import bundle_hash, layer_hashes
from kanon_catalogue.loader import load_bundle
from tests.documents.parsing.documents import new_docx, write_docx, write_pdf
from tests.kanon_catalogue.fixture_bundle import two_example_bundle

ADMINISTRATOR: Final = "administrator@example.org"
VALIDATOR: Final = "validator@example.org"
REVIEWER: Final = "reviewer@example.org"
RUN_NAME: Final = "Policy review"

# The catalogue (tests/kanon_catalogue/fixture_bundle.py): two requirements, the first with two
# evidence examples, and two Member States whose laws have a provision for the first only.
INVENTORY_REQUIREMENT: Final = "example:art1"
REPORTING_REQUIREMENT: Final = "example:art2"
COVERED_EXAMPLE: Final = "example:art1:ev-001"
COVERED_EXAMPLE_TEXT: Final = "a register of systems with an owner named for each system"
UNCOVERED_EXAMPLE: Final = "example:art1:ev-002"
MEMBER_STATES: Final = ("XX", "YY")
PROVISION: Final = "An operator keeps a list of its network and information systems"
NONE_FOUND_NOTE: Final = "Searched the whole text of the Example National Law"

# The organisation's documents, as passages: one starts with the heading above it. The reviewer
# accepts the first two, each for one requirement, and rejects the third.
INVENTORY: Final = (
    "Assets Each entity shall keep an up-to-date inventory of the network and information "
    "systems it operates, and the security team reviews it."
)
REPORTING: Final = (
    "The security team reports a significant incident to the competent authority within 24 hours."
)
VISITORS: Final = "Reception Visitors sign the book at the front desk."
RESTORES: Final = "Restore testing Restores are tested every quarter."
ANNEX: Final = "Annex Technical details follow."
# Above 2.5 MB, where Django writes an upload to the temporary directory instead of memory. One
# long word in a comment: much file, one passage.
ANNEX_PADDING: Final = "<!-- " + "x" * (3 * 1024 * 1024) + " -->\n"
# Each file's one or two passages, as its page shows them: the number, the place and the text.
PASSAGES: Final[Mapping[str, Sequence[str]]] = {
    "policy.md": (f"Passage 1 · Assets {INVENTORY}", f"Passage 2 · Reception {VISITORS}"),
    "incidents.pdf": (f"Passage 1 · p. 1 {REPORTING}",),
    "restore.docx": (f"Passage 1 · Restore testing {RESTORES}",),
    "annex.md": (f"Passage 1 · Annex {ANNEX}",),
}
PASSAGE_COUNT: Final = sum(len(passages) for passages in PASSAGES.values())


class Instance(Protocol):
    """A running Kanon with the three people above, one password, and an active embed profile."""

    password: str
    embedding_model: str

    def connect(self) -> httpx.Client:
        """A client that reaches it as a person's browser does, with no session yet."""

    def push(self, bundle: Path, token: str) -> None:
        """Run `kanon catalogue push` against it."""

    def embed_documents(self) -> None:
        """Ask the worker for its periodic sweep now, instead of waiting for the clock."""

    def wait_for[T](self, what: str, look: Callable[[], T | None]) -> T:
        """Let the worker run until `look` finds something; an error naming `what` if never."""


class Browser:
    """One person's session."""

    def __init__(self, instance: Instance, email: str) -> None:
        self._client = instance.connect()
        self.get("/accounts/login/")
        self.post("/accounts/login/", {"username": email, "password": instance.password})
        expect("sessionid" in self._client.cookies, f"{email} cannot log in")

    def get(self, path: str) -> httpx.Response:
        response = self._client.get(path, headers=self.cookies())
        expect(response.status_code == httpx.codes.OK, f"GET {path}: {response.status_code}")
        return response

    def page(self, path: str) -> str:
        """The page's source."""
        return html.unescape(self.get(path).text)

    def read(self, path: str) -> str:
        """The page as a person reads it."""
        return visible(self.get(path).text)

    def post(
        self,
        path: str,
        form: Mapping[str, object],
        files: Sequence[tuple[str, tuple[str, bytes]]] = (),
    ) -> httpx.Response:
        token = {"csrfmiddlewaretoken": self._client.cookies.get("csrftoken")}
        response = self._client.post(
            path, data={**form, **token}, files=files or None, headers=self.cookies()
        )
        expect(response.status_code < httpx.codes.BAD_REQUEST, f"POST {path}: {response}")
        return response

    def cookies(self) -> dict[str, str]:
        """The headers that make a request one of this session."""
        # Given by hand: the cookies are `Secure` in production, so the client would send them over
        # HTTPS only, and the hop from the proxy to Kanon is plain HTTP.
        return {
            "Cookie": "; ".join(f"{name}={value}" for name, value in self._client.cookies.items())
        }


def fail(message: str) -> NoReturn:
    raise AssertionError(message)


def expect(condition: object, message: str) -> None:
    if not condition:
        fail(message)


def expect_all(expected: Sequence[str], text: str, where: str) -> None:
    missing = [each for each in expected if each not in text]
    expect(not missing, f"{where} lacks {missing}: {text}")


def every(pattern: str, page: str) -> list[str]:
    found: list[str] = re.findall(pattern, page)
    expect(found, f"nothing on the page matches {pattern}")
    return found


def visible(source: str) -> str:
    """The text of HTML without its tags, on one line."""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", source)).split())


# The catalogue (K2, K3)


def publish_catalogue(instance: Instance) -> None:
    """The administrator pushes a bundle; the validator signs off one record and publishes the
    version and both national layers, with the other records unvalidated."""
    administrator = Browser(instance, ADMINISTRATOR)
    schema = administrator.get("/api/v1/openapi.json").json()
    expect(schema["info"]["description"] == f"Kanon {kanon.__version__}", "the API's version")
    scopes = {"name": "Catalogue", "scopes": ["catalogue:write", "catalogue:read"]}
    (token,) = every(
        r"<code>(kanon_[^<]+)</code>", administrator.post("/accounts/tokens/new/", scopes).text
    )
    with TemporaryDirectory() as directory:
        instance.push(two_example_bundle(Path(directory)), token)

    validator = Browser(instance, VALIDATOR)
    version = "/catalogue/validation/example/0.1/"
    _sign_off(validator, f"{version}requirement/{INVENTORY_REQUIREMENT}/")
    unvalidated = {f"{version}publish/": "3"}
    unvalidated |= {f"{version}layers/{state}/0.1/publish/": "2" for state in MEMBER_STATES}
    for publish, count in unvalidated.items():
        (form,) = [
            each for each in validator.page(version).split("<form") if f'"{publish}"' in each
        ]
        expect(f"Type {count} to publish" in form, f"not {count} unvalidated records: {form}")
        validator.post(publish, {"acknowledge_unvalidated": count, "withdraws": ""})
    expect_all(
        ["example 0.1 · national layers: XX 0.1 , YY 0.1"],
        validator.read("/catalogue/"),
        "the list of published versions",
    )


def _sign_off(validator: Browser, record: str) -> None:
    page = validator.page(record)
    expect_all(
        ["Example Act on Network Resilience", "EXAMPLE-ACT-1", "https://example.org/example-act"],
        visible(page),
        "the record beside its source",
    )
    hashes = {
        name: every(rf'name="{name}" value="([0-9a-f]+)"', page)[0]
        for name in ("content_hash", "source_hash")
    }
    validator.post(record, {**hashes, "verdict": "accepted", "note": ""})
    expect("Validation state: Accepted" in validator.read(record), "the sign-off does not count")


# One organisation, from its documents to its gap report (K1, K4 to K8)


def assess_documents(instance: Instance, organisation: str) -> list[str]:
    """Everything one new organisation does. Returns the addresses of what it leaves behind: the
    run, its documents, their files and the report in three formats."""
    administrator = Browser(instance, ADMINISTRATOR)
    administrator.post("/accounts/organisations/new/", {"name": organisation, "slug": organisation})
    administrator.post("/accounts/members/add/", {"email": REVIEWER, "role": "reviewer"})
    reviewer = Browser(instance, REVIEWER)
    enter_organisation(reviewer, organisation)

    documents = upload_documents(instance, reviewer)
    run = rank_passages(instance, reviewer)
    review_proposals(reviewer, run)
    reports = download_reports(instance, reviewer, run, organisation)
    return [run, *documents, *(f"{path}download/" for path in documents), *reports]


def enter_organisation(browser: Browser, organisation: str) -> None:
    page = browser.page("/accounts/organisations/")
    (form,) = [each for each in page.split("<form") if f">{organisation}</button>" in each]
    (switch,) = every(r'action="([^"]+)"', form)
    browser.post(switch, {})


def upload_documents(instance: Instance, reviewer: Browser) -> list[str]:
    """K1. The addresses of the documents, once each page quotes its passages with their place."""
    reviewer.post("/documents/upload/", {}, _files())
    page = reviewer.page("/documents/")
    paths = []
    for filename, passages in PASSAGES.items():
        (path,) = every(
            rf'href="(/documents/[0-9a-f-]+/)">[^<]*</a>\s*</td>\s*<td>{re.escape(filename)}', page
        )
        text = instance.wait_for(f"{filename} to be read", partial(_read, reviewer, path))
        counted = f"{len(passages)} passage{'s' if len(passages) > 1 else ''} from {filename}"
        expect_all([counted, *passages], text, filename)
        paths.append(path)
    return paths


def _read(reviewer: Browser, document: str) -> str | None:
    page = reviewer.read(document)
    return page if "in reading order" in page else None


def _files() -> list[tuple[str, tuple[str, bytes]]]:
    heading, sentence = "Restore testing", RESTORES.removeprefix("Restore testing ")
    with TemporaryDirectory() as directory:
        pdf = write_pdf(Path(directory) / "incidents.pdf", [[(760, REPORTING)]]).read_bytes()
        document = new_docx()
        document.add_heading(heading, level=1)
        document.add_paragraph(sentence)
        docx = write_docx(Path(directory) / "restore.docx", document).read_bytes()
    contents = {
        "policy.md": (_section(INVENTORY) + _section(VISITORS)).encode(),
        "incidents.pdf": pdf,
        "restore.docx": docx,
        "annex.md": (_section(ANNEX) + ANNEX_PADDING).encode(),
    }
    return [("chosen_files", file) for file in contents.items()]


def _section(passage: str) -> str:
    """The Markdown of a passage whose first word is its heading."""
    heading, text = passage.split(maxsplit=1)
    return f"# {heading}\n\n{text}\n\n"


def rank_passages(instance: Instance, reviewer: Browser) -> str:
    """K4. The address of a run over every document and both Member States, once it is ranked: for
    each requirement the passage with its wording comes first, and nothing is evidence yet."""
    instance.embed_documents()
    start = "/runs/start/"
    page = instance.wait_for("the documents to be embedded", lambda: _embedded(reviewer, start))
    (version,) = every(r'<option value="(\d+)"', page)
    form = {
        "name": RUN_NAME,
        "catalogue_version": version,
        "member_states": MEMBER_STATES,
        "documents": every(r'name="documents"\s+value="(\d+)"', page),
    }
    run: str = reviewer.post(start, form).headers.get("Location", "")
    expect(re.fullmatch(r"/runs/[0-9a-f-]{36}/", run), f"the run did not start: {run}")
    instance.wait_for("the ranking", lambda: "State Ready" in reviewer.read(run) or None)
    for requirement, best in (
        (INVENTORY_REQUIREMENT, INVENTORY),
        (REPORTING_REQUIREMENT, REPORTING),
    ):
        row = requirement_row(reviewer, run, requirement)
        expect_all(["Evidence proposed", "None accepted", f"0 / {PASSAGE_COUNT}"], row, "the run")
        page = reviewer.page(f"{run}requirements/{requirement}/")
        expect(chosen_passage(page) == best, f"another passage ranks first for {requirement}")
        expect("Rank 1, similarity" in visible(page), "the proposals show no rank")
    return run


def _embedded(reviewer: Browser, start: str) -> str | None:
    page = reviewer.page(start)
    return None if "Not yet embedded" in page or "Embedding failed" in page else page


def chosen_passage(page: str) -> str:
    """The text of the proposal the requirement's page shows in context."""
    (passage,) = re.findall(r'(?s)class="chosen-passage">(.*?)</blockquote>', page)
    return visible(passage)


def requirement_row(browser: Browser, run: str, requirement: str) -> str:
    """What the run's page says of the requirement, as a person reads it."""
    page = browser.page(run)
    row = page[page.index(f"<code>{requirement}</code>") :]
    return visible(row[: row.index("</tr>")])


def review_proposals(reviewer: Browser, run: str) -> None:
    """K5, K6. Accept two passages, one of them for an evidence example, and reject one: only the
    accepted ones count, and the run's page quotes them with their place and shows the statuses."""
    requirement = f"{run}requirements/{INVENTORY_REQUIREMENT}/"
    accepted, page = proposal_of(reviewer, requirement, INVENTORY)
    (example,) = every(rf'name="evidence_examples" value="(\d+)"[^>]*>\s*{COVERED_EXAMPLE}\b', page)
    decide = f"{run}proposals/{{}}/decide/"
    reviewer.post(decide.format(accepted), {"verdict": "accepted", "evidence_examples": [example]})
    rejected, _ = proposal_of(reviewer, requirement, VISITORS)
    reviewer.post(decide.format(rejected), {"verdict": "rejected"})
    accepted, _ = proposal_of(reviewer, f"{run}requirements/{REPORTING_REQUIREMENT}/", REPORTING)
    reviewer.post(decide.format(accepted), {"verdict": "accepted"})

    inventory = requirement_row(reviewer, run, INVENTORY_REQUIREMENT)
    row = f"Partial {INVENTORY} policy · Passage 1 · Assets 2 / {PASSAGE_COUNT}"
    provision = "Section 5 · Relation: Implements · Validation state: Unvalidated"
    expect_all([f"{row} {provision} {provision}"], inventory, "the first requirement")
    reporting = requirement_row(reviewer, run, REPORTING_REQUIREMENT)
    row = f"Evidence accepted {REPORTING} incidents · Passage 1 · p. 1 1 / {PASSAGE_COUNT}"
    provision = "Relation: None found · Validation state: Unvalidated"
    expect_all([f"{row} {provision} {provision}"], reporting, "the second requirement")


def proposal_of(reviewer: Browser, requirement: str, passage: str) -> tuple[str, str]:
    """The number of the proposal of that passage on the requirement's page, and the page with it
    in context."""
    for proposal in sorted(set(every(r"\?proposal=(\d+)", reviewer.page(requirement)))):
        page = reviewer.page(f"{requirement}?proposal={proposal}")
        if chosen_passage(page) == passage:
            return proposal, page
    fail(f"{requirement} has no proposal of the passage: {passage}")


# The gap report (K7, K8)


def download_reports(
    instance: Instance, reviewer: Browser, run: str, organisation: str
) -> list[str]:
    """The addresses of a new gap report's three formats, each checked for what it must say."""
    page_of_reports = f"/reports{run}"
    reviewer.post(f"{page_of_reports}generate/", {})
    addresses = instance.wait_for(
        "the PDF report", lambda: _addresses_with_pdf(reviewer.page(page_of_reports))
    )
    contents = {path.split("/")[-2]: reviewer.get(path).content for path in addresses}
    fingerprint = check_json(json.loads(contents["json"]), instance, organisation)
    pages = PdfReader(BytesIO(contents["pdf"])).pages
    pdf = " ".join(page.extract_text() for page in pages)
    for report in (contents["md"].decode(), pdf):
        check_text(report, [organisation, fingerprint, *_provenance_as_written(instance)])
    return addresses


def _addresses_with_pdf(page: str) -> list[str] | None:
    addresses = every(r'href="(/reports/[0-9a-f-]{36}/(?:md|json|pdf)/)"', page)
    return addresses if len(addresses) == len(("md", "json", "pdf")) else None


def catalogue_hashes() -> tuple[str, dict[str, str]]:
    """The hash of the bundle that was pushed, and of each of its layers, from its files alone."""
    with TemporaryDirectory() as directory:
        bundle = load_bundle(two_example_bundle(Path(directory)))
    return bundle_hash(bundle), layer_hashes(bundle)


def check_json(report: Any, instance: Instance, organisation: str) -> str:
    """Check the JSON report; return the embedding space it names, for the other two formats."""
    provenance = report["provenance"]
    catalogue, layers = catalogue_hashes()
    versions = {
        (each.get("framework") or each["member_state"], each["version"], each["bundle_hash"])
        for each in (provenance["catalogue"], *provenance["national_layers"])
    }
    expect(
        versions
        == {("example", "0.1", catalogue)} | {(state, "0.1", layers[state]) for state in layers},
        f"the versions and hashes in the JSON report: {versions}",
    )
    expect(provenance["kanon_version"] == kanon.__version__, "the JSON report's Kanon version")
    expect(provenance["embedding_model"]["name"] == instance.embedding_model, "its model")
    expect(provenance["reranking_model"] is None and provenance["run_parameters"], "its ranking")
    expect(report["organisation"]["name"] == organisation, "its organisation")
    expect("not a statement of compliance" in report["disclaimer"], "its disclaimer")

    inventory, reporting = report["requirements"]
    summary = [
        [
            requirement["status"],
            [
                [
                    " ".join(evidence["passage_text"].split()),
                    evidence["locator"],
                    evidence["reviewer"],
                ]
                for evidence in requirement["accepted_evidence"]
            ],
            [example["key"] for example in requirement["uncovered_evidence_examples"]],
            [
                [national["member_state"], [each["text"] for each in national["provisions"]]]
                for national in requirement["national"]
            ],
        ]
        for requirement in (inventory, reporting)
    ]
    assets = {"page_start": None, "page_end": None, "heading_path": ["Assets"]}
    first_page = {"page_start": 1, "page_end": 1, "heading_path": []}
    expected = [
        [
            "partial",
            [[INVENTORY, assets, REVIEWER]],
            [UNCOVERED_EXAMPLE],
            [[state, [PROVISION]] for state in MEMBER_STATES],
        ],
        [
            "evidence_accepted",
            [[REPORTING, first_page, REVIEWER]],
            [],
            [[state, [""]] for state in MEMBER_STATES],
        ],
    ]
    expect(summary == expected, f"the requirements in the JSON report: {summary}")
    expect(
        letters(VISITORS) not in letters(json.dumps(report)),
        "the JSON report quotes a rejected passage",
    )
    fingerprint: str = provenance["embedding_model"]["space_fingerprint"]
    return fingerprint


def _provenance_as_written(instance: Instance) -> list[str]:
    """The rows of the Provenance section: each version with its hash and its counts of records
    accepted, rejected and unvalidated."""
    catalogue, layers = catalogue_hashes()
    return [
        f"Kanon version {kanon.__version__}",
        f"Embedding model {instance.embedding_model}",
        f"example 0.1 {catalogue} 1 0 3",
        *(f"National layer {state} 0.1 {layers[state]} 0 0 2" for state in MEMBER_STATES),
    ]


def check_text(report: str, provenance: Sequence[str]) -> None:
    """Check the report as Markdown or as the PDF's text, which hold the same words in the same
    order: the provenance first, then a section for each requirement."""
    text = letters(report)
    expect_words([*provenance, "It is not a statement of compliance"], text)
    headings = [
        letters(heading)
        for heading in (
            f"{INVENTORY_REQUIREMENT}: Inventory of systems",
            f"{REPORTING_REQUIREMENT}: Incident reporting",
        )
    ]
    # The last of each: the summary table names the requirements too.
    starts = [text.rindex(heading) for heading in headings]
    inventory, reporting = text[starts[0] : starts[1]], text[starts[1] :]

    evidence, uncovered, *national = re.split(
        letters("Evidence examples without accepted evidence")
        + "|"
        + letters("National provisions,"),
        inventory,
    )
    expect_words(
        ["Validation state Accepted", "Coverage status Partial", "Proposals rejected 1"], evidence
    )
    expect_words([f"policy · Assets {INVENTORY}", f"Accepted by {REVIEWER}"], evidence)
    expect_words([COVERED_EXAMPLE, COVERED_EXAMPLE_TEXT], evidence)
    expect_words([UNCOVERED_EXAMPLE, "EXAMPLE-GUIDANCE-1, Section 1"], uncovered)
    expect(letters(COVERED_EXAMPLE) not in uncovered, "a covered example is listed as uncovered")
    expect(len(national) == len(MEMBER_STATES), "not one section for each Member State")
    for state, section in zip(MEMBER_STATES, national, strict=True):
        expect_words([f"{state} Section 5 {PROVISION}", f"{state}-EXAMPLE-LAW-5"], section)

    expect_words(["Coverage status Evidence accepted"], reporting)
    expect_words([f"incidents · p. 1 {REPORTING}", f"Accepted by {REVIEWER}"], reporting)
    for state in MEMBER_STATES:
        nothing_found = f"National provisions, {state} No implementing provision was found."
        expect_words([nothing_found, NONE_FOUND_NOTE], reporting)
    expect(letters(VISITORS) not in text, "the report quotes a rejected passage")


def letters(text: str) -> str:
    """Only the letters and digits: spaces and punctuation are where the two formats differ, by
    Markdown's syntax and by the PDF's lines."""
    return re.sub(r"[\W_]+", "", text)


def expect_words(expected: Sequence[str], text: str) -> None:
    missing = [each for each in expected if letters(each) not in text]
    expect(not missing, f"the report lacks {missing}: {text}")
