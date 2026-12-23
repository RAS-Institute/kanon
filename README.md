# Kanon

Kanon (Greek κανών, a measuring rule) reads an organisation's own documents and shows, for each
requirement of an EU cybersecurity law and of the national law that implements it, which
passages may serve as evidence, which a person has confirmed, and what is still missing.

The first framework is NIS2 (Directive (EU) 2022/2555), Article 21(2)(a)-(j) and Article 23,
with national layers for Bulgaria and Italy.

## What Kanon is not

Kanon does not tell you whether an organisation meets the law. It never states that an
organisation is compliant or not. It proposes passages that may be evidence for a requirement;
a person accepts or rejects each one, and only what a person accepted counts. Models only order
candidate passages. They do not decide anything. Every report says so, and records which catalogue
version, national-layer version and models produced it.

## Status

This is 0.1.0a1, a prototype published before release 0.1.0. [CHANGELOG.md](CHANGELOG.md) says what
it does and does not do, and [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) what is still open before 0.1.0.
Nobody has measured how well it ranks passages.

[catalogue/nis2](catalogue/nis2) holds prototype content: Article 21(2)(a) to (j) and the reporting
obligations of Article 23, a selection of ENISA's examples of evidence, and the provisions of
Bulgaria and Italy. A machine extracted it from the official texts. The quotations are checked
against the stored sources. RAS Institute has reviewed and validated the legal content of the
**Bulgarian layer**: which provision implements which requirement. No person has validated the
Italian layer or the EU requirements and examples yet. This review is not stored in the catalogue
files, so your installation shows every record, Bulgarian ones included, as unvalidated until a
validator accepts it there. [evaluation/corpus](evaluation/corpus) holds synthetic documents to try
it with.

## Running it locally

You need [uv](https://docs.astral.sh/uv/), Docker (for the PostgreSQL container) and the Pango
and HarfBuzz libraries that lay out the PDF report (on Debian or Ubuntu:
`apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0`).

```
uv sync
cp .env.example .env   # development values; every setting is a KANON_* variable
make dev               # database, migrations, then the web server and one worker
```

The home page is then at `http://127.0.0.1:8000/` and the health check at `/healthz`.

## Running it in production

[deploy/RUNBOOK.md](deploy/RUNBOOK.md) installs Kanon on one machine with Docker, and covers
backups, restoring, upgrades and rollback. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers changing
the embedding model, the encryption key and the catalogue. `scripts/stack_test.sh` tries the
installation, a gap report from start to end, a backup and its restore on your machine, with a fake
model. It does not try an upgrade, a rollback or the changes in `docs/OPERATIONS.md`.

## Running the gate

You also need a [gitleaks](https://github.com/gitleaks/gitleaks) binary on your `PATH` (the
version pinned in `.github/workflows/ci.yml`), and the development database running (the tests
use it). The gate takes any `KANON_*` variable you have not set from `.env.example`.

```
make gate      # format, lint, types, dead code, duplication, architecture, dependencies,
               # secrets, templates, migrations and the test suite
make test      # the test suite only
make fmt       # format and apply safe lint fixes
```

`.pre-commit-config.yaml` runs the formatter, the linter and gitleaks before each commit if
you use [pre-commit](https://pre-commit.com/); it is optional and the gate checks the same.

## Releases and contributions

RAS Institute develops Kanon in an internal repository and publishes each release here, as one
commit with a tag. Issues and pull requests are welcome. An accepted change is applied to the
internal repository, credited to its author, and appears here with the next release, so its pull
request is closed rather than merged. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) holds the rules
that every change follows.

## Licence

Kanon is licensed under the European Union Public Licence v. 1.2 (EUPL-1.2). See `LICENSE` and
`NOTICE`.
