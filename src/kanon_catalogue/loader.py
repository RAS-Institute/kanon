"""Read a catalogue bundle from a directory or from its files, and check its format.

Problems are collected, not raised one at a time: the author of a bundle fixes all of them in
one pass, so the loader reads every file and runs every check before it raises `BundleInvalid`.
Quotations are checked against their snapshots separately, by `kanon_catalogue.verify`.
"""

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, JsonValue, ValidationError

from kanon_catalogue.errors import BundleInvalid, Problem
from kanon_catalogue.schema import (
    NUL,
    NUL_REFUSED,
    CatalogueFile,
    CatalogueModel,
    LayerFile,
    ProvisionsFile,
    Quotation,
    Requirement,
    Source,
)

CATALOGUE_FILE = "catalogue.yaml"
_SOURCE = re.compile(r"sources/[^/]+\.yaml")
_SNAPSHOT = re.compile(r"snapshots/[^/]+\.txt")
_REQUIREMENT = re.compile(r"requirements/[^/]+\.yaml")
_LAYER = re.compile(r"national/(?P<directory>[^/]+)/layer\.yaml")
_PROVISIONS = re.compile(r"national/(?P<directory>[^/]+)/provisions/[^/]+\.yaml")


def snapshot_path(source_key: str) -> str:
    return f"snapshots/{source_key}.txt"


@dataclass(frozen=True)
class Located[T]:
    """A parsed file and the bundle-relative path it was read from."""

    file: str
    record: T


@dataclass(frozen=True)
class NationalLayer:
    file: str
    layer: LayerFile
    provisions: tuple[Located[ProvisionsFile], ...]

    def provision_records(self) -> Iterator["Record"]:
        for provisions in self.provisions:
            yield from _provision_records(provisions)

    def quotations(self) -> Iterator["QuotationSite"]:
        for provisions in self.provisions:
            for index, provision in enumerate(provisions.record.provisions):
                if provision.text is not None:
                    pointer = f"/provisions/{index}/text"
                    yield QuotationSite(provisions.file, provision.key, pointer, provision.text)

    def source_keys(self) -> set[str]:
        """The sources this layer draws on: its acts and the sources its provisions quote."""
        return {*self.layer.acts, *(site.quotation.source for site in self.quotations())}


class RecordKind(StrEnum):
    SOURCE = "source"
    REQUIREMENT = "requirement"
    EVIDENCE_EXAMPLE = "evidence_example"
    NATIONAL_PROVISION = "national_provision"


@dataclass(frozen=True)
class Record:
    """One keyed record of the bundle, with the content its hash covers.

    An evidence example's content names its requirement, and a provision's names its
    requirement and Member State: a sign-off covers the link as well as the text, so moving a
    record to another requirement changes its hash.
    """

    kind: RecordKind
    key: str
    file: str
    pointer: str
    content: dict[str, JsonValue]
    # Where the record stands in the bundle, as the server stores it: a requirement among the
    # requirement files in path order, an evidence example or a provision in its file's list.
    # None for a source, which has no order of its own. Not part of the content hash: reordering
    # records changes no text that a sign-off covers.
    position: int | None = None


@dataclass(frozen=True)
class QuotationSite:
    """Where a quotation stands: the file, the record that quotes, and the pointer to it."""

    file: str
    key: str
    pointer: str
    quotation: Quotation


@dataclass(frozen=True)
class BundleRecords:
    """The records of a bundle, without the files they came from."""

    sources: tuple[Located[Source], ...]
    requirements: tuple[Located[Requirement], ...]
    layers: tuple[NationalLayer, ...]

    def records(self) -> Iterator[Record]:
        """Every keyed record of the bundle, each once."""
        yield from _source_records(self.sources)
        for position, requirement in enumerate(self.requirements):
            yield from _requirement_records(requirement, position)
        for layer in self.layers:
            yield from layer.provision_records()

    def catalogue_records(self) -> Iterator[Record]:
        """What the catalogue's hash covers: requirements, evidence examples, and every source
        except those only national layers draw on.

        A source only a layer uses belongs to that layer's hash, so that a new layer version
        that adds a national act leaves the catalogue's hash unchanged.
        """
        quoted = {site.quotation.source for site in self.catalogue_quotations()}
        layers_only = {key for layer in self.layers for key in layer.source_keys()} - quoted
        yield from _source_records(
            source for source in self.sources if source.record.key not in layers_only
        )
        for position, requirement in enumerate(self.requirements):
            yield from _requirement_records(requirement, position)

    def layer_records(self, layer: NationalLayer) -> Iterator[Record]:
        """What a layer's hash covers: its provisions and every source it draws on."""
        keys = layer.source_keys()
        yield from _source_records(source for source in self.sources if source.record.key in keys)
        yield from layer.provision_records()

    def quotations(self) -> Iterator[QuotationSite]:
        yield from self.catalogue_quotations()
        for layer in self.layers:
            yield from layer.quotations()

    def catalogue_quotations(self) -> Iterator[QuotationSite]:
        for located in self.requirements:
            requirement = located.record
            yield QuotationSite(located.file, requirement.key, "/text", requirement.text)
            for index, example in enumerate(requirement.evidence_examples):
                pointer = f"/evidence_examples/{index}/text"
                yield QuotationSite(located.file, example.key, pointer, example.text)


@dataclass(frozen=True)
class Bundle(BundleRecords):
    """A bundle whose files all parse and agree with each other.

    `files` holds every file of the bundle by its relative POSIX path, exactly as read, so that
    the bundle can be packed again byte for byte.
    """

    files: Mapping[str, bytes]
    catalogue: CatalogueFile

    def snapshot(self, source_key: str) -> bytes:
        return self.files[snapshot_path(source_key)]


def load_bundle(path: Path) -> Bundle:
    """Read every file under `path` and check the bundle's format."""
    return load_files(read_tree(path))


def read_tree(path: Path) -> dict[str, bytes]:
    """Every regular file under `path`, by relative POSIX path, in sorted order."""
    if not path.is_dir():
        raise BundleInvalid([Problem(str(path), "", "not a directory")])
    files: dict[str, bytes] = {}
    links: list[Problem] = []
    for directory, _, names in path.walk():
        for name in names:
            file = directory / name
            relative = file.relative_to(path).as_posix()
            if file.is_symlink():
                links.append(Problem(relative, "", "links are not allowed in a bundle"))
            else:
                files[relative] = file.read_bytes()
    if links:
        raise BundleInvalid(links)
    return dict(sorted(files.items()))


def load_files(files: Mapping[str, bytes]) -> Bundle:
    """Parse the files of a bundle and check them; raise `BundleInvalid` with every problem."""
    reader = _Reader(dict(sorted(files.items())))
    reader.read_all()
    # Files are checked against each other only once every file parses: a file that failed to
    # parse would otherwise surface again as false problems in the files that refer to it.
    if reader.problems or reader.catalogue is None:
        raise BundleInvalid(reader.problems)
    contents = reader.contents()
    if problems := _cross_check(contents, reader.files):
        raise BundleInvalid(problems)
    return Bundle(
        sources=contents.sources,
        requirements=contents.requirements,
        layers=contents.layers,
        files=reader.files,
        catalogue=reader.catalogue,
    )


@dataclass
class _Reader:
    files: dict[str, bytes]
    problems: list[Problem] = field(default_factory=list)
    catalogue: CatalogueFile | None = None
    sources: list[Located[Source]] = field(default_factory=list)
    requirements: list[Located[Requirement]] = field(default_factory=list)
    layers: dict[str, Located[LayerFile]] = field(default_factory=dict)
    provisions: dict[str, list[Located[ProvisionsFile]]] = field(default_factory=dict)

    def read_all(self) -> None:
        for path in self.files:
            self._read(path)
        if CATALOGUE_FILE not in self.files:
            self.problems.append(Problem(CATALOGUE_FILE, "", "the bundle has no catalogue.yaml"))
        for directory in sorted(self.provisions.keys() - self.layers.keys()):
            layer_file = f"national/{directory}/layer.yaml"
            if layer_file not in self.files:
                self.problems.append(Problem(layer_file, "", "provisions without a layer.yaml"))

    def contents(self) -> BundleRecords:
        layers = tuple(
            NationalLayer(located.file, located.record, tuple(self.provisions.get(directory, ())))
            for directory, located in sorted(self.layers.items())
        )
        return BundleRecords(tuple(self.sources), tuple(self.requirements), layers)

    def _read(self, path: str) -> None:
        if path == CATALOGUE_FILE:
            self.catalogue = self._parse(path, CatalogueFile)
        elif _SOURCE.fullmatch(path):
            self._keep(self.sources, path, Source)
        elif _REQUIREMENT.fullmatch(path):
            self._keep(self.requirements, path, Requirement)
        elif match := _LAYER.fullmatch(path):
            layer = self._parse(path, LayerFile)
            if layer is not None:
                self.layers[match["directory"]] = Located(path, layer)
        elif match := _PROVISIONS.fullmatch(path):
            self._keep(self.provisions.setdefault(match["directory"], []), path, ProvisionsFile)
        elif not _SNAPSHOT.fullmatch(path):
            self.problems.append(Problem(path, "", "not a file of the catalogue format"))

    def _keep[M: BaseModel](self, into: list[Located[M]], path: str, model: type[M]) -> None:
        parsed = self._parse(path, model)
        if parsed is not None:
            into.append(Located(path, parsed))

    def _parse[M: BaseModel](self, path: str, model: type[M]) -> M | None:
        content = self.files[path]
        try:
            _refuse_unsafe_structure(content)
            data = yaml.safe_load(content)
        except yaml.YAMLError as error:
            self.problems.append(Problem(path, "", f"not valid YAML: {error}"))
            return None
        except RecursionError:
            # The depth check above should make this unreachable; it stays so that a parser
            # path it does not foresee still reports a problem instead of failing the upload.
            self.problems.append(Problem(path, "", "the YAML is nested too deeply"))
            return None
        try:
            return model.model_validate(data)
        except ValidationError as error:
            self.problems.extend(
                Problem(path, _pointer(detail["loc"]), detail["msg"]) for detail in error.errors()
            )
            return None


# The deepest catalogue file, a requirement, nests four collections (file, evidence examples,
# an example, its text). The bound leaves room for that and refuses what no catalogue needs.
MAX_NESTING = 16


class _StructureRefused(yaml.YAMLError):
    pass


def _refuse_unsafe_structure(content: bytes) -> None:
    """Refuse YAML anchors, aliases and deep nesting before anything is built from the text.

    An alias makes a shared reference; validation walks every reference, so a few kilobytes of
    nested aliases can cost exponential time to validate. Deep nesting costs PyYAML's scanner
    time that grows with the square of the depth, and its recursive composer a
    `RecursionError`: a 400 KB file of nested brackets took minutes and then failed the upload.
    Events are read lazily, so the refusal comes after the first `MAX_NESTING` levels are
    scanned, not the whole file. Bundles are uploaded to the server, and no catalogue file needs
    an alias or deep nesting. Parsing to events builds no objects.
    """
    depth = 0
    for event in yaml.parse(content, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            msg = "anchors and aliases are not allowed"
            raise _StructureRefused(msg)
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
            if depth > MAX_NESTING:
                msg = f"collections may be nested at most {MAX_NESTING} deep"
                raise _StructureRefused(msg)
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1


def _pointer(location: tuple[int | str, ...]) -> str:
    parts = (str(part).replace("~", "~0").replace("/", "~1") for part in location)
    return "".join(f"/{part}" for part in parts)


def _dump(record: CatalogueModel) -> dict[str, JsonValue]:
    content: dict[str, JsonValue] = record.model_dump(
        mode="json", exclude_none=True, exclude=set(record.nested_records)
    )
    return content


def _source_records(sources: Iterable[Located[Source]]) -> Iterator[Record]:
    for source in sources:
        yield Record(RecordKind.SOURCE, source.record.key, source.file, "", _dump(source.record))


def _requirement_records(located: Located[Requirement], position: int) -> Iterator[Record]:
    requirement = located.record
    content = _dump(requirement)
    yield Record(RecordKind.REQUIREMENT, requirement.key, located.file, "", content, position)
    for index, example in enumerate(requirement.evidence_examples):
        content = {"requirement": requirement.key, **_dump(example)}
        pointer = f"/evidence_examples/{index}"
        kind = RecordKind.EVIDENCE_EXAMPLE
        yield Record(kind, example.key, located.file, pointer, content, index)


def _provision_records(located: Located[ProvisionsFile]) -> Iterator[Record]:
    context: dict[str, JsonValue] = {
        "requirement": located.record.requirement,
        "member_state": located.record.member_state,
    }
    for index, provision in enumerate(located.record.provisions):
        content = {**context, **_dump(provision)}
        pointer = f"/provisions/{index}"
        kind = RecordKind.NATIONAL_PROVISION
        yield Record(kind, provision.key, located.file, pointer, content, index)


def _cross_check(contents: BundleRecords, files: Mapping[str, bytes]) -> list[Problem]:
    return [
        *_duplicate_keys(contents),
        *_unknown_sources(contents),
        *_snapshot_problems(contents, files),
        *_national_problems(contents),
    ]


def _duplicate_keys(contents: BundleRecords) -> Iterator[Problem]:
    first_use: dict[str, str] = {}
    for record in contents.records():
        if record.key in first_use:
            message = f"key {record.key!r} is already used in {first_use[record.key]}"
            yield Problem(record.file, f"{record.pointer}/key", message)
        else:
            first_use[record.key] = record.file


def _unknown_sources(contents: BundleRecords) -> Iterator[Problem]:
    known = {source.record.key for source in contents.sources}
    for site in contents.quotations():
        if site.quotation.source not in known:
            message = f"no source has the key {site.quotation.source!r}"
            yield Problem(site.file, f"{site.pointer}/source", message)
    for layer in contents.layers:
        for index, act in enumerate(layer.layer.acts):
            if act not in known:
                yield Problem(layer.file, f"/acts/{index}", f"no source has the key {act!r}")


def _snapshot_problems(contents: BundleRecords, files: Mapping[str, bytes]) -> Iterator[Problem]:
    expected = {snapshot_path(source.record.key): source for source in contents.sources}
    for path, source in expected.items():
        if path not in files:
            yield Problem(source.file, "/key", f"the source has no snapshot {path}")
    for path in files:
        if _SNAPSHOT.fullmatch(path) and path not in expected:
            yield Problem(path, "", "no source declares this snapshot")
        elif path in expected:
            yield from _snapshot_text_problems(path, files[path])


def _snapshot_text_problems(path: str, content: bytes) -> Iterator[Problem]:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        yield Problem(path, "", "a snapshot must be UTF-8 text")
        return
    if NUL in text:
        yield Problem(path, "", NUL_REFUSED)


def _national_problems(contents: BundleRecords) -> Iterator[Problem]:
    requirement_keys = {requirement.record.key for requirement in contents.requirements}
    for layer in contents.layers:
        member_state = layer.layer.member_state
        if layer.file != f"national/{member_state.lower()}/layer.yaml":
            message = f"the layer of {member_state} belongs in national/{member_state.lower()}/"
            yield Problem(layer.file, "/member_state", message)
        yield from _layer_provision_problems(layer, requirement_keys)


def _layer_provision_problems(
    layer: NationalLayer, requirement_keys: set[str]
) -> Iterator[Problem]:
    first_file: dict[str, str] = {}
    for located in layer.provisions:
        provisions = located.record
        if provisions.member_state != layer.layer.member_state:
            message = f"the layer is for {layer.layer.member_state}, not {provisions.member_state}"
            yield Problem(located.file, "/member_state", message)
        if provisions.requirement not in requirement_keys:
            message = f"no requirement has the key {provisions.requirement!r}"
            yield Problem(located.file, "/requirement", message)
        elif provisions.requirement in first_file:
            earlier = first_file[provisions.requirement]
            message = f"the provisions of this requirement are already in {earlier}"
            yield Problem(located.file, "/requirement", message)
        else:
            first_file[provisions.requirement] = located.file
