# Changelog

What each version of Kanon does, and what to know before upgrading to it.

## 0.1.0a1 (2026-12-23)

The first published version: a prototype, ahead of 0.1.0. The code of 0.1.0 is complete. The checks
in [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) that a person must make have not been made.

### What it does

- **Documents.** Reads PDF files with a text layer, DOCX and Markdown, and splits them into passages
  that keep their file and their page or headings. A file that cannot be read says why.
- **Requirement catalogue.** Imports requirements and published examples of evidence as versioned
  files, uploaded with the `kanon` command. Every quotation is checked against the stored text of its
  source. A validator who did not upload a version signs off its records; a published version never
  changes.
- **National layers.** Links each requirement to the provisions of a Member State's law that
  implement it, quoted in their own language, or records that none was found. A Member State is
  added with files, not code.
- **Proposals.** Ranks an organisation's passages for each requirement by their similarity in
  meaning, with a multilingual embedding model on your own machine or behind an API. By default a
  provider not declared local or in the EU is refused. A reranking model is optional. So is a chat
  model that writes a short explanation of a proposal, which changes no status, rank or report.
- **Review.** People accept or reject each proposal, and can add a passage the ranking missed. Every
  decision is kept with its author. Nothing is accepted without a person.
- **Coverage.** Shows for each requirement one of four statuses (no evidence found, evidence
  proposed, partial, evidence accepted), with the accepted passages quoted and linked to their
  document.
- **Gap report.** Lists the accepted evidence, the examples of evidence without any, and the national
  provisions, as Markdown, PDF and JSON.
- **Provenance.** Every report names the versions and hashes of the catalogue and the national
  layers, how many of their records a validator has checked, the models, the parameters of the run
  and the version of Kanon.
- **Evaluation.** Measures the ranking against labels that people made, in organisations set aside for
  it.
- **Operation.** Runs on one machine with Docker behind your own reverse proxy, with scripts that
  check, back up and restore it ([deploy/RUNBOOK.md](deploy/RUNBOOK.md)). It sends nothing to anyone
  but the model providers you configure.

### Known limits

Not in 0.1:

- change alerts when a law or a catalogue version changes;
- automatic import of an external dataset of national provisions;
- requirement profiles for tenders or supplier clauses;
- interface languages other than English (documents may be in any language the model covers);
- text recognition (OCR): a scanned PDF is refused with a message that says so;
- single sign-on, self-service sign-up, and exposure to the public internet.

Also:

- The NIS2 catalogue and its Bulgarian and Italian layers were extracted by a machine from the
  official texts. RAS Institute has since reviewed and validated the legal content of the Bulgarian
  layer; no person has validated the rest. An installation shows every record as unvalidated until
  a validator accepts it there.
- The quality of the ranking has not been measured against labels that people made.
- Evaluations do not use national layers, so their figures are for the requirements' own text and
  examples.
- A model provider's region is what the operator declares. Kanon cannot check it.
- Documents and the database are stored in clear: encrypt the machine's disk. A backup is in clear
  too.
- There is no second factor for logging in, and a stranger who knows an email address can keep its
  account locked.
- Uploaded files are not scanned for malware, and the parsers run without a sandbox.
- [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md#residual-risks) lists every risk that remains.

### Upgrading

There is no earlier version to upgrade from.
