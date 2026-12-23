# Operations

Three changes to a running installation. [deploy/RUNBOOK.md](../deploy/RUNBOOK.md) covers installing,
backups and upgrades. Commands run as root in Kanon's `deploy` directory.

## Switching the embedding model

Vectors of different models cannot be compared, so a new model is a new **embedding space**: every
document is embedded again, and vectors of the old space are kept but never mixed with the new. The
same happens with a change of the prefixes or of the longest input, with a new profile for the same
model, and with a version of Kanon that reads or splits documents differently.

1. Wait until no assessment run or evaluation is being ranked. One that is waiting when the model
   changes ends with an error, and has to be started again.
2. Under **Model providers**, add the provider if it is new, and a profile for the new model
   ([docs/model-providers.md](model-providers.md)). Test its connection.
3. **Activate** it. This deactivates the old profile.
4. Within five minutes the worker begins to embed every document again. Nothing else is needed.

What people see meanwhile:

- Documents cannot be chosen for a new run until all their passages are embedded; the page for
  starting a run shows the progress of each.
- Everything already there stays as it is: runs, proposals, decisions, coverage and reports. Each run
  and report names the model it used.
- New runs may rank passages differently. Decisions belong to their run and are not carried over.

A floor for the similarity score belongs to one space: the new one has none until an evaluation sets
it. How long embedding takes depends on the model and the number of passages. The worker does one job
at a time, so new uploads and PDF reports wait for the document being embedded.

**Check:** `./check.sh`, and the page for starting a run shows the documents as embedded.
**Undo:** activate the old profile again. Its vectors are still there; only documents uploaded in
between are embedded. A profile whose provider's address changed cannot be activated again.

If you stop using the bundled model, empty `COMPOSE_PROFILES` in `.env` and run
`docker compose --profile local-model rm --stop --force inference`.

## Changing the encryption key

`KANON_FERNET_KEY` encrypts the API keys of model providers in the database, and nothing else. Change
it when someone who should not have it may have seen it; the API keys themselves are then exposed too
if that person also had the database or a backup, so replace those at the provider as well.

Kanon knows one key at a time. After the change it cannot read the stored API keys, and you enter them
again:

1. Have the API key of every provider at hand (**Model providers → Providers** lists them). The bundled
   model has none.
2. Make a new key and put it in `.env` as `KANON_FERNET_KEY`. Keep the old one until you have finished:

   ```
   head -c 32 /dev/urandom | base64 | tr '+/' '-_'
   ```

3. `docker compose up --detach --wait`
4. For each provider that has an API key: **Edit**, enter the key, save. The address and the region
   stay as they are, so its profiles stay active and no document is embedded again.
5. Update the copy of `.env` in your password store.

Between steps 3 and 4 calls to those providers are refused, with a message that names the provider.
Documents are tried again every few minutes; a run started in between ends with an error and has to
be started again.

**Check:** `./check.sh`. **Undo:** put the old key back in `.env` and run step 3; keys entered in step 4
must then be entered again.

A backup made before the change can be read with the old key only. Keep the old key with the
password store's entry for as long as you keep those backups, or enter the API keys again after
restoring one.

## Publishing a new version of the catalogue

A published version never changes: a correction is a new version, with a new number, and earlier runs
and reports keep the version they used. [docs/catalogue-authoring.md](catalogue-authoring.md)
describes the files.

1. Upload the bundle, as in step 11 of the runbook. It arrives as a **draft**, which only staff see.
2. A validator who did not upload it checks each record against its source, under **Validation**. A
   new version starts with no sign-off, also for records whose text did not change. When you upload a
   corrected bundle under the number of a draft, the records that did not change keep theirs.
3. When no record is rejected, the validator publishes the version, and then each national layer. If
   records are still unvalidated, the page asks for their number, and reports will show them as
   unvalidated.
4. Withdraw the earlier version only if it is wrong. Otherwise both can be chosen for new runs.

Publishing a corrected national layer on the same catalogue version withdraws that Member State's
earlier layer in the same step; the page says so.

What people see: existing runs and reports stay on the version they used, and say so if it is
withdrawn. A new version is used only by runs started with it, whose passages have to be reviewed in
that run. The new version is embedded when the first run uses it.

**Check:** the version is listed as published, and can be chosen when starting a run.
**Undo:** withdraw it, which is final: the same version cannot be published again.
