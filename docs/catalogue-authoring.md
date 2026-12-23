# Authoring a catalogue bundle

A catalogue bundle is a directory of plain files. It holds the requirements of one framework,
the examples of evidence for each requirement, and the national layers that link each
requirement to the national provision that implements it. The files are the record of origin:
Kanon only checks, stores and shows them. Legal text is extracted outside Kanon and written into
the files; Kanon never writes it.

This page covers the file format, the rules a bundle must meet, and the cycle that takes a bundle
from your machine to the server and through validation.

## The layout

```
catalogue.yaml                      # framework id, title, version, base act identifier
sources/<key>.yaml                  # one per source document
snapshots/<key>.txt                 # the fetched source as UTF-8 text
requirements/<name>.yaml            # one per requirement, with its evidence examples
national/<ms>/layer.yaml            # Member State, layer version, the acts it draws on
national/<ms>/provisions/<name>.yaml  # one per requirement: the provisions implementing it
```

Any other file in the directory is reported as a problem. `<ms>` is the Member State's code in
lower case (`bg`, `it`). Links are not allowed anywhere in a bundle.

`tests/kanon_catalogue/fixtures/minimal` is a small, complete bundle with invented text. Copy it
to start a new one.

### `catalogue.yaml`

```yaml
framework: nis2
title: "NIS2 Directive: cybersecurity risk-management measures and reporting"
version: "1.0"
base_act: "<official identifier of the act>"
# Optional, free English text: which entity types the evidence examples marked as_published
# apply to. Not quoted from a source, never embedded; shown with the version.
applicability_note: "<which entities the as_published examples apply to>"
```

### `sources/<key>.yaml`

```yaml
key: <source key>
kind: legal_act                       # or guidance, national_act, ...
title: "<title as published>"
identifier: "<official identifier, such as a CELEX number>"
url: "https://..."
language: en
fetched_at: 2026-12-01
snapshot_sha256: <SHA-256 of snapshots/<key>.txt, in hexadecimal>
licence: "<the licence under which the text is reused>"
```

`snapshots/<key>.txt` is the source exactly as fetched, converted to UTF-8 text. Its SHA-256 must
match `snapshot_sha256`.

### `requirements/<name>.yaml`

```yaml
key: nis2:art21-2-c
locator: {article: "21", paragraph: "2", point: "c"}
title: "Business continuity, backup management, disaster recovery and crisis management"
text:
  language: en
  verbatim: "<exact text from the source>"
  source: <source key>
  source_locator: "Article 21(2)(c)"
evidence_examples:
  - key: nis2:art21-2-c:ev-001
    text: {language: en, verbatim: "<exact text>", source: <source key>, source_locator: "<section, page>"}
    guidance_section: "<section title as printed>"
    applicability: as_published        # as_published | indicative
```

### `national/<ms>/layer.yaml`

```yaml
member_state: BG
version: "1.0"
acts: [<source key>, ...]
```

### `national/<ms>/provisions/<name>.yaml`

```yaml
requirement: nis2:art21-2-c
member_state: BG
provisions:
  - key: bg:<act>:<locator-slug>
    locator: "<as cited in the act>"
    relation: implements               # implements | implements_partially | goes_beyond | none_found
    text: {language: bg, verbatim: "<exact text>", source: <source key>, source_locator: "<article>"}
    summary: {language: en, text: "<one or two sentences>", origin: machine}   # machine | human
```

A provision with `relation: none_found` has no `text`, and has a `note` saying where the search
was made.

## The rules

`kanon catalogue validate` and the server check the same rules:

- **Strict files.** A key a file kind does not define is an error, never ignored. Every file is
  read with a safe YAML loader; anchors and aliases are refused, and so is nesting deeper than
  16 levels, which no catalogue file needs.
- **Keys** are lowercase letters and digits, with `.`, `_`, `:` or `-` between them; unique in
  the bundle; stable; and never reused for different content. A key keeps its locator in every
  version of its framework: the server refuses a bundle that gives a requirement or provision
  key another locator than it has in a stored version, the draft it replaces included. A record
  that moved is a new record with a new key.
- **Every `verbatim` occurs in its source's snapshot** after normalisation: Unicode NFC,
  whitespace runs collapsed to one space, soft hyphens removed. This is the check that stops a
  paraphrase or an invented quotation from entering the catalogue. Copy the text; do not retype
  it.
- **Every snapshot matches its declared SHA-256.**
- **References resolve.** Each quotation names a source the bundle has; each provisions file
  names a requirement the bundle has, once per layer, and the Member State of its layer.
- **`none_found`** requires empty `text` and a `note`.
- **A summary is never legal text.** It is stored apart, marked as machine- or human-written, and
  never used for matching.

Kanon reports every problem it finds in one pass, as `file: pointer: message`, where the pointer
is a JSON pointer into the file (`/evidence_examples/0/text/verbatim`). A quotation problem names
the record at fault as well.

### Hashes

Each record's content hash is the SHA-256 of its canonical JSON (keys sorted, strings
normalised, no insignificant whitespace). The catalogue's bundle hash covers its sources,
requirements and evidence examples, and everything the server stores of them: each record's
content hash, its position (requirements in file-name order, evidence examples and provisions
in list order) and its exact text before normalisation, and every field of `catalogue.yaml`.
Reordering records or reflowing a line therefore changes the bundle hash, and a re-push
replaces the draft, but no content hash and no sign-off. Each national layer has a hash of its
own, built the same way over its provisions and the sources only it draws on, which also binds
the layer file and the catalogue's hash.

A validator's sign-off is bound to the content hash of the record it signed and to the content
hash of the source that record quotes: change the text, or the source's title, identifier,
URL, fetch date or snapshot, and the record needs a new sign-off. Nobody who uploaded a version
(any push that created or replaced it) can sign off its records.

## The cycle

You need a Kanon account with staff status and an API token. Create the token on your account's
token page with the scope `catalogue:write` to upload, and `catalogue:read` to read validation
results; the page shows it once. Give the CLI the token through the `KANON_TOKEN` environment
variable, or put it in a file only you can read and pass `--token-file <path>`. The CLI has no
option that takes the token itself: a command-line argument is visible to every user of the
machine and is kept in shell history.

1. **Validate locally** until there is no problem left:

   ```
   uv run kanon catalogue validate catalogue/nis2
   ```

   It exits with 0 when the bundle is clean and 1 when it has problems, each printed on its own
   line.

2. **Check the hash** if you want to know whether the server already has this exact content:

   ```
   uv run kanon catalogue hash catalogue/nis2
   ```

3. **Push** the bundle. The CLI validates it again, packs it into a deterministic archive and
   uploads it:

   ```
   uv run kanon catalogue push catalogue/nis2 --server https://kanon.example.org
   ```

   The server checks everything again (it never trusts the client's check) and stores the
   bundle as a **draft**. It answers with the version, its state, its hash, the validation
   counts, and the same for each national layer, and whether the upload created, replaced or
   left unchanged each one. Pushing the same bundle twice changes nothing. Pushing changed
   content under the version number of a draft replaces the draft: sign-offs on records whose
   text is unchanged stay, the others no longer apply. Pushing changed content under the number
   of a published version is refused; give the bundle a new version number.

4. **Validation happens on the server, by a person.** A validator reads each record against its
   source in Kanon's validation pages and accepts or rejects it, with a note when rejecting. No
   API route validates or publishes: the token that uploaded a bundle cannot sign it off.

5. **Read the result** and correct what was rejected:

   ```
   uv run kanon catalogue status nis2 1.0 --server https://kanon.example.org
   ```

   This prints the counts of unvalidated, accepted and rejected records for the version and for
   each national layer, and every rejected record with the validator's note. Correct those
   records in the files, push again, and repeat.

6. **Publishing** is done by a validator in Kanon once no record is rejected. A published version
   never changes; a correction is a new version. A validator can withdraw a published version
   that is wrong; a withdrawn version is never published again. A Member State has at most one
   published layer on a catalogue version: publishing a corrected layer (say `0.2`) withdraws
   the one published before it (`0.1`) in the same step, and the publish form says so.

   The API's validation route names the validator of each decision (their email address) to a
   staff token only; any other token reads the state and the note without the person.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Done |
| 1 | The bundle has problems, found locally or by the server; fix the files |
| 2 | The command line or its configuration is wrong (no token, an unreadable token file, a server address that is not an `http://` or `https://` URL, or a plain `http://` address of a host other than `localhost`, `127.0.0.1` or `[::1]`, which would send the token in clear text) |
| 3 | The server could not be reached, refused the request, or answered something the CLI cannot read |
