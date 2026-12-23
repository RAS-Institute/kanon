"""The gap report's three renderings and their downloads: they agree, untrusted text stays inert
in each, and the PDF is laid out from the snapshot and the bundled fonts alone."""

import copy
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any, override

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from markdown_it.token import Token
from pypdf import PdfReader
from weasyprint.urls import (  # type: ignore[import-untyped]  # ships no annotations
    URLFetcherResponse,
)

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.permissions import Role, Scope
from kanon.catalogue.services.withdraw import withdraw
from kanon.catalogue.templatetags.relations import RELATION_LABELS
from kanon.config.log import JsonFormatter
from kanon.documents.services.delete import delete
from kanon.matching.models import (
    COVERAGE_STATUS_WORDING,
    AssessmentRun,
    ReviewVerdict,
    RunState,
)
from kanon.matching.selectors import run_documents
from kanon.matching.services.decide import decide
from kanon.reports.errors import ReportRenderingError, UnknownFormatError
from kanon.reports.exporters import pdf as pdf_exporter
from kanon.reports.exporters.glyphs import MissingCharacters
from kanon.reports.exporters.registry import ReportFormat, exporter_for
from kanon.reports.models import GapReport
from kanon.reports.schema import GapReportSnapshot, ReportedEvidenceExample, ReportedProvision
from kanon.reports.selectors import reports_of_organisation
from kanon.reports.services import export, generate, render_pdf
from kanon_catalogue.hashing import exact_hash
from kanon_catalogue.schema import Relation
from tests.factories import logged_in_member, make_api_token, make_member, make_user, make_validator
from tests.matching.test_assess import INVENTORY, VISITORS, member_organisation
from tests.matching.test_coverage import FORBIDDEN
from tests.matching.test_review import ART1, examples_of, proposal_of
from tests.reports.github_markdown import links_of, tokens_of
from tests.reports.test_builder import reviewable_run

# Scripts, symbols and an emoji that the bundled fonts lack, one emoji (U+26A1) that they have
# and a machine's emoji font would take, and a control character.
UNCOVERED = "密码 日本語 हिन्दी ✅ \u26a1 \x07 kept"
BULGARIAN = "Организацията поддържа актуален опис на мрежовите и информационните системи."
STATUS_WORDS = {
    "no_evidence_found": "No evidence found",
    "evidence_proposed": "Evidence proposed",
    "partial": "Partial",
    "evidence_accepted": "Evidence accepted",
}
# Each line means something in Markdown or in HTML when it is not escaped.
HOSTILE_LINES = [
    "# heading *emphasis* __strong__ ~~struck~~ `code`",
    "- item",
    "+ item",
    "1. numbered",
    "2) numbered",
    "> quoted",
    "| cell | cell |",
    "|---|---|",
    "===",
    "---",
    "***",
    "```",
    "~~~",
    "    indented code",
    "[link](https://attacker.example/) ![image](https://attacker.example/i.png)",
    "[reference]: https://attacker.example/",
    "<https://attacker.example/>",
    "https://attacker.example/login HTTP://attacker.example ftp://attacker.example/a",
    "www.attacker.example/x WWW.attacker.example (www.attacker.example)",
    "help@attacker.example, a.b_c+d@attacker.example, mailto:help@attacker.example",
    "@attacker.example",
    "<script>alert(1)</script>",
    "<img src='https://attacker.example/i.png'>",
    "<style>@import url(https://attacker.example/s.css);</style>",
    "<div hidden",
    "<h2>Injected heading</h2></blockquote>",
    "&lt;already escaped&gt; &amp; \\| \\* \\",
    "{{ report }} {% now 'Y' %}",
]

pytestmark = pytest.mark.usefixtures("fake_models")


def reviewed_report(tmp_path: Path) -> GapReport:
    """A report of a run over two national layers, with two accepted passages: one named for
    the first of the requirement's two evidence examples, one with none named."""
    run, owner = reviewable_run(tmp_path)
    first = examples_of(run.catalogue_version, ART1)[:1]
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, first, "Seen on site.", owner)
    decide(proposal_of(run, VISITORS), ReviewVerdict.ACCEPTED, [], "", owner)
    return generate(run, owner)


def snapshot_of(report: GapReport) -> GapReportSnapshot:
    return GapReportSnapshot.model_validate(report.snapshot)


def with_untrusted_text(report: GapReport, text: str) -> GapReportSnapshot:
    """The report's snapshot with `text` in every field a document or a person fills."""
    snapshot: dict[str, Any] = copy.deepcopy(report.snapshot)
    snapshot["organisation"]["name"] = snapshot["run"]["name"] = text
    for document in snapshot["documents"]:
        document["title"] = document["original_filename"] = text
    for requirement in snapshot["requirements"]:
        requirement["title"] = requirement["text"] = text
        for evidence in requirement["accepted_evidence"]:
            evidence["passage_text"] = evidence["document_title"] = text
            evidence["note"] = evidence["reviewer"] = text
            evidence["locator"]["heading_path"] = [text]
        for national in requirement["national"]:
            for provision in national["provisions"]:
                provision["note"] = text
    return GapReportSnapshot.model_validate(snapshot)


def markdown(snapshot: GapReportSnapshot) -> str:
    return exporter_for(ReportFormat.MARKDOWN).render(snapshot).decode()


def pdf(snapshot: GapReportSnapshot) -> PdfReader:
    return PdfReader(BytesIO(exporter_for(ReportFormat.PDF).render(snapshot)))


def on_one_line(text: str) -> str:
    return " ".join(text.split())


def text_of(reader: PdfReader) -> str:
    return on_one_line(" ".join(page.extract_text() for page in reader.pages))


def addresses(reader: PdfReader) -> set[str]:
    """The addresses the PDF links to."""
    return {
        annotation.get_object()["/A"]["/URI"]
        for page in reader.pages
        for annotation in page.get("/Annots", [])
        if "/URI" in annotation.get_object().get("/A", {})
    }


def outline_titles(reader: PdfReader) -> list[str]:
    def titles(entries: list[Any]) -> Iterator[str]:
        for entry in entries:
            if isinstance(entry, list):
                yield from titles(entry)
            else:
                yield entry.title

    return list(titles(reader.outline))


# The renderings agree


def test_the_three_renderings_give_the_same_requirements_and_statuses(tmp_path: Path) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    exported = json.loads(exporter_for(ReportFormat.JSON).render(snapshot))
    expected = [
        (each["key"], STATUS_WORDS[each["status"]], each["title"])
        for each in exported["requirements"]
    ]

    in_markdown = re.findall(
        r"^## (example:\S+): .*?\*\*Coverage status:\*\* ([^\n]+)", markdown(snapshot), re.S | re.M
    )
    pdf_text = text_of(pdf(snapshot))
    in_pdf = [
        (key, pdf_text.split(f"{key}: {title}", 1)[1].split("Coverage status ", 1)[1])
        for key, _, title in expected
    ]

    assert [status for _, status, _ in expected] == ["Partial", "Evidence proposed"]
    assert in_markdown == [(key, status) for key, status, _ in expected]
    for (key, status, _), (pdf_key, after) in zip(expected, in_pdf, strict=True):
        assert key == pdf_key
        assert after.startswith(f"{status} Proposals rejected")


def test_both_documents_define_each_status_as_the_runs_page_does(tmp_path: Path) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    in_pdf = text_of(pdf(snapshot))

    for wording in COVERAGE_STATUS_WORDING.values():
        assert f"- **{wording.label}:** {wording.definition}\n" in markdown(snapshot)
        assert f"{wording.label} {wording.definition}" in in_pdf


@pytest.mark.parametrize("relation", list(Relation))
def test_each_relation_is_written_in_words_from_one_table(
    tmp_path: Path, relation: Relation
) -> None:
    content = copy.deepcopy(reviewed_report(tmp_path).snapshot)
    content["requirements"][0]["national"][0]["provisions"][0]["relation"] = relation.value
    snapshot = GapReportSnapshot.model_validate(content)
    label = str(RELATION_LABELS[relation])

    assert f"**Relation:** {label}\n" in markdown(snapshot)
    assert f"Relation {label} " in text_of(pdf(snapshot))


def test_no_export_uses_a_word_of_verdict(tmp_path: Path) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    exports = {
        "md": markdown(snapshot),
        "pdf": text_of(pdf(snapshot)),
        "json": exporter_for(ReportFormat.JSON).render(snapshot).decode(),
    }

    for name, text in exports.items():
        assert snapshot.requirements[0].key in text, name
        assert FORBIDDEN.findall(text) == [], name


def test_the_json_export_is_the_stored_snapshot(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)

    exported = json.loads(exporter_for(ReportFormat.JSON).render(snapshot_of(report)))

    assert exported == report.snapshot
    assert exact_hash(exported) == report.snapshot_sha256


def test_both_documents_show_provenance_then_disclaimer_then_summary_then_requirements(
    tmp_path: Path,
) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    sections = ["Provenance", "Disclaimer", "Summary"] + [
        f"{each.key}: {each.title}" for each in snapshot.requirements
    ]

    assert re.findall(r"^## (.+)$", markdown(snapshot), re.M) == sections
    titles = outline_titles(pdf(snapshot))
    assert [title for title in titles if title in sections] == sections


def test_both_documents_show_every_source_hash_note_model_and_the_disclaimer(
    tmp_path: Path,
) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    provenance = snapshot.provenance
    expected = [
        snapshot.disclaimer,
        snapshot.organisation.name,
        str(snapshot.run.id),
        provenance.kanon_version,
        provenance.catalogue.bundle_hash,
        *(layer.bundle_hash for layer in provenance.national_layers),
        provenance.embedding_model.name,
        provenance.embedding_model.space_fingerprint,
        *(document.sha256 for document in snapshot.documents),
    ]
    for requirement in snapshot.requirements:
        quoted: list[ReportedEvidenceExample | ReportedProvision] = [
            *requirement.uncovered_evidence_examples,
            *(each for piece in requirement.accepted_evidence for each in piece.evidence_examples),
        ]
        provisions = [each for national in requirement.national for each in national.provisions]
        expected += [requirement.text, *(each.text for each in [*quoted, *provisions])]
        for source in [requirement.source, *(each.source for each in [*quoted, *provisions])]:
            if source is not None:
                expected += [source.identifier, source.locator, source.url]
        for evidence in requirement.accepted_evidence:
            expected += [evidence.passage_text, evidence.reviewer, evidence.note]
        expected += [each.note for each in provisions]
        expected += [each.summary.text for each in provisions if each.summary]

    # An empty comment breaks up each email address; a reader does not see it.
    in_markdown = on_one_line(markdown(snapshot).replace("<!-- -->", ""))
    # A long hash or address may break over two lines, so white space is left out.
    in_pdf = "".join(text_of(pdf(snapshot)).split())
    assert "Searched the whole text" in " ".join(expected)
    for value in expected:
        assert on_one_line(value) in in_markdown
        assert "".join(value.split()) in in_pdf


@pytest.mark.parametrize(("source", "times"), [("declared_by_operator", 1), ("named_in_call", 0)])
def test_only_a_model_name_the_operator_declared_is_shown_as_declared(
    tmp_path: Path, source: str, times: int
) -> None:
    content = copy.deepcopy(reviewed_report(tmp_path).snapshot)
    content["provenance"]["reranking_model"] = {"name": "a-reranker", "name_source": source}
    snapshot = GapReportSnapshot.model_validate(content)
    declared = "a-reranker (name declared by the operator, not confirmed by the provider)"

    assert markdown(snapshot).count(declared) == times
    assert text_of(pdf(snapshot)).count(declared) == times


@pytest.mark.parametrize(
    ("floor", "written"),
    [(None, "None"), (0.0, "0.0 (passages less"), (0.25, "0.25 (passages less")],
)
def test_both_documents_show_the_floor_score_or_that_there_was_none(
    tmp_path: Path, floor: float | None, written: str
) -> None:
    content = copy.deepcopy(reviewed_report(tmp_path).snapshot)
    content["provenance"]["floor_score"] = floor
    snapshot = GapReportSnapshot.model_validate(content)

    assert f"**Floor score:** {written}" in markdown(snapshot)
    assert f"Floor score {written}" in text_of(pdf(snapshot))


def test_every_export_says_how_many_documents_were_deleted_and_names_none(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)
    (document,) = run_documents(report.run)
    delete(document, report.generated_by)

    snapshot = snapshot_of(generate(report.run, report.generated_by))

    sentence = "Documents this run read that had been deleted when the report was generated: "
    exported = exporter_for(ReportFormat.JSON).render(snapshot).decode()
    assert f"{sentence}0\n" in markdown(snapshot_of(report))
    assert f"{sentence}1\n" in markdown(snapshot)
    assert f"{sentence}1 " in text_of(pdf(snapshot))
    assert json.loads(exported)["deleted_documents"] == 1
    assert document.title not in exported


@pytest.mark.parametrize("withdrawn", ["catalogue version", "national layer"])
def test_every_export_names_the_version_withdrawn_before_the_report_and_no_other(
    tmp_path: Path, withdrawn: str
) -> None:
    before = reviewed_report(tmp_path)
    run = before.run
    layer = run.national_layers.get(member_state="YY")
    withdraw(run.catalogue_version if withdrawn == "catalogue version" else layer, make_validator())

    after = snapshot_of(generate(run, before.generated_by))

    label = "Withdrawn when the report was generated"
    name = "example 0.1" if withdrawn == "catalogue version" else "National layer YY 0.1"
    assert label not in markdown(snapshot_of(before))
    assert re.findall(rf"\*\*{label}:\*\* (.+)", markdown(after)) == [name]
    in_pdf = text_of(pdf(after))
    assert in_pdf.count(label) == 1
    assert f"{label}: {name} " in in_pdf
    exported = json.loads(exporter_for(ReportFormat.JSON).render(after))["provenance"]
    states = [exported["catalogue"], *exported["national_layers"]]
    assert [each["withdrawn"] for each in states] == [
        withdrawn == "catalogue version",
        False,
        withdrawn == "national layer",
    ]


def test_an_unnamed_reranker_and_a_machine_written_summary_are_shown_as_such(
    tmp_path: Path,
) -> None:
    content = copy.deepcopy(reviewed_report(tmp_path).snapshot)
    content["provenance"]["reranking_model"] = None
    provision = content["requirements"][0]["national"][0]["provisions"][0]
    provision["summary"] = {"text": "A short summary.", "origin": "machine"}
    snapshot = GapReportSnapshot.model_validate(content)
    label = "Summary, machine-written, not legal text"

    assert f"**{label}:** A short summary." in markdown(snapshot)
    assert "**Rerank model:** None\n" in markdown(snapshot)
    pdf_text = text_of(pdf(snapshot))
    assert f"{label} A short summary." in pdf_text
    assert "Rerank model None" in pdf_text


# Untrusted text


def test_markdown_and_html_in_the_text_come_out_inert_in_the_markdown(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)
    hostile = tokens_of(markdown(with_untrusted_text(report, "\n".join(HOSTILE_LINES))))
    plain = tokens_of(
        markdown(with_untrusted_text(report, "\n".join(["words"] * len(HOSTILE_LINES))))
    )

    def structure(tokens: list[Token]) -> list[str]:
        """What the document is made of, text aside: an escape is text to the reader."""
        return [each.type for each in shown(tokens) if each.type not in {"text", "text_special"}]

    def readable(tokens: list[Token]) -> str:
        return "".join("\n" if each.type == "hardbreak" else each.content for each in shown(tokens))

    def shown(tokens: list[Token]) -> list[Token]:
        """The tokens without the empty comments that break up email addresses."""
        return [each for each in tokens if each.content != "<!-- -->"]

    assert structure(hostile) == structure(plain)
    passage = "\n".join(line.strip() for line in HOSTILE_LINES)
    assert passage in "\n".join(readable(each.children) for each in hostile if each.children)


@pytest.mark.parametrize(
    "address",
    [
        "https://attacker.example/login",
        "www.attacker.example/x",
        "help@attacker.example",
        "<https://attacker.example/>",
    ],
)
def test_an_address_in_the_text_is_no_link_in_the_markdown(tmp_path: Path, address: str) -> None:
    report = reviewed_report(tmp_path)
    snapshot = with_untrusted_text(report, f"See {address} for more")

    assert links_of(f"See {address} for more")
    sources = links_of(markdown(snapshot_of(report)))
    assert links_of(markdown(snapshot)) == sources
    assert not [each for each in sources if "attacker" in each]


def test_a_source_address_in_the_markdown_links_to_exactly_that_address(tmp_path: Path) -> None:
    url = "https://example.org/some_long_act_text~art24?a=1&b=2&copy;=(3)"
    content = copy.deepcopy(reviewed_report(tmp_path).snapshot)
    requirement = content["requirements"][0]
    provisions = [each for one in requirement["national"] for each in one["provisions"]]
    accepted = [
        each for one in requirement["accepted_evidence"] for each in one["evidence_examples"]
    ]
    quoting = [requirement, *accepted, *requirement["uncovered_evidence_examples"], *provisions]
    sources = [each["source"] for each in quoting if each["source"]]
    for source in sources:
        source["url"] = url
    content["requirements"] = [requirement]

    document = markdown(GapReportSnapshot.model_validate(content))

    assert len(sources) > 3
    assert links_of(document) == [url] * len(sources)
    assert "".join(each.content for each in tokens_of(document)).count(url) >= len(sources)


@pytest.mark.parametrize(
    "written",
    ["https://a.example", "ftp://a.example/x", "www.a.example", "a@b.example", "a\\@b.example"],
)
def test_the_reader_of_the_markdown_finds_bare_addresses_as_github_does(written: str) -> None:
    assert len(links_of(f"See {written} here")) == 1
    assert links_of(f"See `{written}` here") == []


def test_every_value_in_the_markdown_template_is_escaped() -> None:
    template = Path(pdf_exporter.__file__).parents[1] / "templates/reports/gap_report.md.txt"
    source = template.read_text(encoding="utf-8")
    values = re.findall(r"\{\{(.*?)\}\}", source)

    assert values
    assert [each for each in values if not re.search(r"\|markdown(_quote|_link)?\s*$", each)] == []


def test_markdown_and_html_in_the_text_come_out_inert_in_the_pdf(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)

    hostile = pdf(with_untrusted_text(report, "\n".join(HOSTILE_LINES)))
    plain = pdf(with_untrusted_text(report, "words"))

    text = "".join(text_of(hostile).split())
    for line in HOSTILE_LINES:
        assert "".join(line.split()) in text
    assert addresses(hostile) == addresses(plain) != set()
    assert len(outline_titles(hostile)) == len(outline_titles(plain))


# The PDF


def test_the_pdf_shows_bulgarian_text_in_the_bundled_fonts(tmp_path: Path) -> None:
    reader = pdf(with_untrusted_text(reviewed_report(tmp_path), BULGARIAN))

    fonts = fonts_of(reader)
    assert BULGARIAN in text_of(reader)
    # The family name `print.css` gives the bundled files; no installed font has it.
    assert fonts
    assert all("Kanon-Report" in name for name in fonts)


def fonts_of(reader: PdfReader) -> set[str]:
    return {
        font.get_object()["/BaseFont"]
        for page in reader.pages
        for font in page["/Resources"]["/Font"].values()  # type: ignore[index]  # a PDF dictionary
    }


MISSING = "Characters are missing from this PDF"


def test_a_character_the_fonts_lack_is_marked_and_the_pdf_says_so(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)

    reader = pdf(with_untrusted_text(report, UNCOVERED))

    text = text_of(reader)
    # Hindi's vowel signs belong to the consonant before them: one marker for the two.
    assert "\ufffd\ufffd \ufffd\ufffd\ufffd \ufffd\ufffd\ufffd \ufffd \u26a1 \ufffd kept" in text
    assert MISSING in text
    assert "The JSON export of this report holds the full text." in text
    assert all("Kanon-Report" in name for name in fonts_of(reader))
    assert MISSING not in text_of(pdf(with_untrusted_text(report, BULGARIAN)))


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("e\u0301 \u0439", "e\u0301 \u0439"),
        # Only the composed letter is in the fonts, or only its base letter.
        ("\u0438\u0306", "\u0438\u0306"),
        ("a\u20e3b", "a\ufffdb"),
        ("1\ufe0f\u20e3", "1\ufe0f\ufffd"),
        ("\u5bc6\u0301x", "\ufffdx"),
        ("\U0001f469\U0001f3fd\u200d\U0001f4bb!", "\ufffd!"),
        ("a\u3000b\u2028c", "a b c"),
        ("line\nline\tsoft\u00adhyphen", "line\nline\tsoft\u00adhyphen"),
    ],
)
def test_a_character_and_its_combining_marks_are_shown_or_marked_together(
    text: str, written: str
) -> None:
    missing = MissingCharacters(pdf_exporter.BUNDLED_FONTS.values())

    assert missing.in_text(text) == written
    assert missing.found == ("\ufffd" in written)


def test_the_address_of_a_source_the_fonts_cannot_show_is_not_marked(tmp_path: Path) -> None:
    content = copy.deepcopy(reviewed_report(tmp_path).snapshot)
    content["requirements"][0]["source"]["url"] = "https://example.org/\u5bc6"

    reader = pdf(GapReportSnapshot.model_validate(content))

    assert "https://example.org/%E5%AF%86" in addresses(reader)
    assert "https://example.org/%E5%AF%86" in "".join(text_of(reader).split())
    assert MISSING not in text_of(reader)


@pytest.mark.parametrize("text", [BULGARIAN, UNCOVERED], ids=["covered", "uncovered"])
def test_the_pdf_is_the_same_on_a_machine_with_no_fonts(tmp_path: Path, text: str) -> None:
    snapshot = with_untrusted_text(reviewed_report(tmp_path), text)
    (tmp_path / "snapshot.json").write_text(snapshot.model_dump_json(), encoding="utf-8")
    config = tmp_path / "fonts.conf"
    config.write_text(f"<fontconfig><cachedir>{tmp_path}</cachedir></fontconfig>")
    script = (
        "import sys, django; django.setup()\n"
        "from pathlib import Path\n"
        "from kanon.reports.exporters.pdf import PdfExporter\n"
        "from kanon.reports.schema import GapReportSnapshot\n"
        "text = Path(sys.argv[1]).read_text(encoding='utf-8')\n"
        "pdf = PdfExporter().render(GapReportSnapshot.model_validate_json(text))\n"
        "Path(sys.argv[2]).write_bytes(pdf)\n"
    )
    settings_module = {"DJANGO_SETTINGS_MODULE": "kanon.config.settings"}

    subprocess.run(  # noqa: S603 -- runs the exporter in a process of its own
        [sys.executable, "-c", script, tmp_path / "snapshot.json", tmp_path / "report.pdf"],
        env={**os.environ, **settings_module, "FONTCONFIG_FILE": str(config)},
        check=True,
        capture_output=True,
    )

    assert (tmp_path / "report.pdf").read_bytes() == exporter_for(ReportFormat.PDF).render(snapshot)


def test_rendering_the_pdf_fetches_the_bundled_fonts_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched = []

    class RecordingFetcher(pdf_exporter.BundledFontFetcher):
        @override
        def fetch(self, url: str, headers: Any = None) -> URLFetcherResponse:
            fetched.append(url)
            return super().fetch(url, headers)

    monkeypatch.setattr(pdf_exporter, "BundledFontFetcher", RecordingFetcher)
    pdf(with_untrusted_text(reviewed_report(tmp_path), "\n".join(HOSTILE_LINES)))

    assert set(fetched) == set(pdf_exporter.BUNDLED_FONTS)
    assert {Path(each).name for each in fetched} == {
        "DejaVuSansCondensed.ttf",
        "DejaVuSansCondensed-Bold.ttf",
    }


@pytest.mark.parametrize(
    "address", ["https://attacker.example/i.png", Path(__file__).as_uri()], ids=["remote", "local"]
)
def test_a_page_that_asks_for_any_other_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    monkeypatch.setattr(
        pdf_exporter, "render_to_string", lambda *_args: f'<img src="{address}" alt="">'
    )

    with pytest.raises(ReportRenderingError, match=re.escape(address)):
        exporter_for(ReportFormat.PDF).render(snapshot)


def test_a_bundled_font_that_cannot_be_read_stops_the_rendering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    missing = dict.fromkeys(pdf_exporter.BUNDLED_FONTS, tmp_path / "missing.ttf")
    monkeypatch.setattr(pdf_exporter, "BUNDLED_FONTS", missing)

    with pytest.raises(ReportRenderingError):
        exporter_for(ReportFormat.PDF).render(snapshot)


def test_rendering_a_report_logs_no_character_of_its_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A private-use character, which no font gives a glyph, reaching the layout unmarked: what the
    # fonts have and what the installed layout library can draw may differ.
    monkeypatch.setattr(MissingCharacters, "in_text", lambda _self, text: text)
    character = "\U0010f8ff"
    snapshot = with_untrusted_text(reviewed_report(tmp_path), f"kept {character} safe")
    caplog.clear()
    caplog.set_level(logging.DEBUG)

    for report_format in ReportFormat:
        exporter_for(report_format).render(snapshot)

    logged = [JsonFormatter().format(record) for record in caplog.records]
    assert [line for line in logged if character in line or "10F8FF" in line.upper()] == []


def test_the_pdf_has_a_title_a_language_and_its_headings_as_an_outline(tmp_path: Path) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))
    reader = pdf(snapshot)

    assert reader.metadata is not None
    assert reader.metadata.title == f"Gap report: {snapshot.run.name}"
    assert reader.metadata.creation_date == snapshot.provenance.generated_at.replace(microsecond=0)
    assert reader.trailer["/Root"]["/Lang"] == "en"  # type: ignore[index]  # a PDF dictionary
    assert {"Accepted evidence", "National provisions, XX", "National provisions, YY"} <= set(
        outline_titles(reader)
    )


@pytest.mark.parametrize("report_format", list(ReportFormat))
def test_a_report_exported_twice_gives_the_same_bytes(
    tmp_path: Path, report_format: ReportFormat
) -> None:
    snapshot = snapshot_of(reviewed_report(tmp_path))

    assert exporter_for(report_format).render(snapshot) == exporter_for(report_format).render(
        snapshot
    )


# Pages and API


def download_url(report: GapReport, report_format: str) -> str:
    return reverse("reports:download", args=[report.public_id, report_format])


def reports_url(run: AssessmentRun) -> str:
    return reverse("reports:run", args=[run.public_id])


def api_url(report: GapReport) -> str:
    return f"/api/v1/reports/{report.public_id}"


def bearer(report: GapReport, *scopes: Scope) -> dict[str, str]:
    """The header of a new token of a viewer of the report's organisation."""
    user = make_member(report.organisation, Role.VIEWER)
    token = make_api_token(user, scopes, report.organisation)
    return {"Authorization": f"Bearer {token.plaintext}"}


def test_a_member_of_one_organisation_reaches_no_report_of_another(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)
    other, _ = member_organisation()
    logged_in_member(client, other, Role.OWNER)
    stranger = make_member(other, Role.OWNER)
    token = make_api_token(stranger, [Scope.REPORTS_READ], other)
    headers = {"Authorization": f"Bearer {token.plaintext}"}

    assert client.get(reverse("reports:run", args=[report.run.public_id])).status_code == 404
    generated = client.post(reverse("reports:generate", args=[report.run.public_id]))
    assert generated.status_code == 404
    for report_format in ReportFormat:
        assert client.get(download_url(report, report_format)).status_code == 404
        response = client.get(api_url(report), {"format": report_format.value}, headers=headers)
        assert response.status_code == 404
    with pytest.raises(CapabilityRequiredError):
        export(report, ReportFormat.JSON, stranger)
    assert list(reports_of_organisation(report.organisation)) == [report]


def test_the_api_gives_the_json_by_default_and_each_format_on_request(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)
    render_pdf(report.pk, report.organisation_id)
    headers = bearer(report, Scope.REPORTS_READ)

    default = client.get(api_url(report), headers=headers)

    assert default.json() == report.snapshot
    for report_format, media_type in (
        ("json", "application/json"),
        ("md", "text/markdown; charset=utf-8"),
        ("pdf", "application/pdf"),
    ):
        response = client.get(api_url(report), {"format": report_format}, headers=headers)
        assert response.status_code == 200
        assert response["Content-Type"] == media_type
        assert response["Content-Disposition"] == (
            f'attachment; filename="gap-report-{report.public_id}.{report_format}"'
        )
        assert response.content == exporter_for(report_format).render(snapshot_of(report))


def test_the_api_refuses_a_token_without_the_scope_and_an_unknown_format(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)

    unscoped = client.get(api_url(report), headers=bearer(report, Scope.CATALOGUE_READ))
    unknown = client.get(
        api_url(report), {"format": "docx"}, headers=bearer(report, Scope.REPORTS_READ)
    )

    assert client.get(api_url(report)).status_code == 401
    assert unscoped.status_code == 403
    assert unknown.status_code == 422


def test_an_unknown_format_is_not_found_and_has_no_exporter(client: Client, tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)
    logged_in_member(client, report.organisation, Role.VIEWER)

    assert client.get(download_url(report, "docx")).status_code == 404
    with pytest.raises(UnknownFormatError):
        exporter_for("docx")


def test_a_visitor_is_sent_to_log_in(client: Client, tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)

    response = client.get(download_url(report, "pdf"))

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("accounts:login"))


def test_a_user_outside_the_organisation_exports_nothing(tmp_path: Path) -> None:
    with pytest.raises(CapabilityRequiredError):
        export(reviewed_report(tmp_path), ReportFormat.PDF, make_user())


@pytest.mark.parametrize("role", [Role.OWNER, Role.REVIEWER])
def test_a_role_that_may_decide_generates_a_report(
    client: Client, tmp_path: Path, role: Role
) -> None:
    run, _ = reviewable_run(tmp_path)
    member = logged_in_member(client, run.organisation, role)
    generate_url = reverse("reports:generate", args=[run.public_id])

    assert generate_url in client.get(reports_url(run)).content.decode()
    assert client.post(generate_url).status_code == 302
    generate(run, member)

    assert reports_of_organisation(run.organisation).count() == 2


def test_a_viewer_generates_no_report_and_downloads_those_issued(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)
    viewer = logged_in_member(client, report.organisation, Role.VIEWER)
    generate_url = reverse("reports:generate", args=[report.run.public_id])

    page = client.get(reports_url(report.run)).content.decode()

    assert generate_url not in page
    assert client.post(generate_url).status_code == 403
    with pytest.raises(CapabilityRequiredError):
        generate(report.run, viewer)
    assert list(reports_of_organisation(report.organisation)) == [report]
    assert download_url(report, "md") in page
    assert client.get(download_url(report, "md")).status_code == 200


def test_the_list_of_reports_does_not_load_their_content_and_a_download_reads_it_in_one_query(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)
    logged_in_member(client, report.organisation, Role.VIEWER)

    def queries_of_reports(address: str) -> list[str]:
        with CaptureQueriesContext(connection) as captured:
            assert client.get(address).status_code == 200
        return [each["sql"] for each in captured if 'FROM "reports_gapreport"' in each["sql"]]

    listing = queries_of_reports(reverse("reports:run", args=[report.run.public_id]))
    (download,) = queries_of_reports(download_url(report, "json"))

    assert listing
    assert [sql for sql in listing if '"snapshot"' in sql] == []
    assert '"snapshot"' in download


def test_a_run_that_is_not_ready_offers_no_report_and_a_post_says_why(
    client: Client, tmp_path: Path
) -> None:
    run, _ = reviewable_run(tmp_path)
    AssessmentRun.objects.for_organisation(run.organisation).filter(pk=run.pk).update(
        state=RunState.QUEUED
    )
    logged_in_member(client, run.organisation, Role.REVIEWER)
    generate_url = reverse("reports:generate", args=[run.public_id])

    page = client.get(reverse("reports:run", args=[run.public_id])).content.decode()
    refused = client.post(generate_url, follow=True)

    assert generate_url not in page
    assert [str(message) for message in refused.context["messages"]] != []
    assert not reports_of_organisation(run.organisation).exists()
