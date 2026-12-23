# Installing and running Kanon

This installs Kanon on one Debian machine with Docker, for a private network. You need root on that
machine and no knowledge of Kanon's code. Every step says what to do, how to check it, and how to
undo it. Names such as `kanon.example.org` are placeholders.

Contents: [What you need](#what-you-need) · [Installing](#installing) · [Backup](#backup) ·
[Restoring a backup](#restoring-a-backup) · [Upgrading](#upgrading) ·
[Rolling back](#rolling-back) · [Day to day](#day-to-day)

## What you need

| | With the bundled embedding model | With a model behind an API |
|---|---|---|
| CPU cores | 4 | 2 |
| Memory | 6 GB | 4.5 GB |
| Disk | 40 GB | 40 GB |

- **Memory.** Each container has a limit, in `deploy/docker-compose.yml`:

  | Service | Limit | What needs it |
  |---|---|---|
  | `web` | 1 GB | About 250 MB at rest. Importing the largest gold set takes about 640 MB for a few seconds. Two such imports at once can pass the limit: the system then ends one of the two web processes, its requests are lost, and a new one starts |
  | `worker` | 2.5 GB | Reading an upload may take 2 GB (`KANON_PARSE_MEMORY_LIMIT_BYTES`), beside the worker itself |
  | `db` | 512 MB | |
  | `inference` | 1.5 GB | The bundled model. This one is an estimate; watch it with `docker stats` |

- **Disk.** An organisation may hold 200 documents of 25 MB each, 5 GB, by default. Every backup you
  keep on this machine is another full copy.
- **Disk encryption.** Kanon stores documents in clear. Encrypt the machine's disk.
- **A name and a certificate** for Kanon, such as `kanon.example.org`, and a reverse proxy on this
  machine that ends TLS. Kanon never listens on the network itself.
- **Ways out, while installing and upgrading:** Docker Hub, `ghcr.io`, `pypi.org`,
  `files.pythonhosted.org` and `deb.debian.org` to build the image, and `huggingface.co` for the
  bundled model. In operation Kanon contacts only the model providers you configure.

Run every command below as root, in the directory `/opt/kanon/deploy`, unless a step says otherwise.
A `manage.py` command writes a few lines of JSON, its log, before its answer.

## Installing

### 1. Docker, git and curl

Install Docker Engine and its Compose plugin [as Docker describes for
Debian](https://docs.docker.com/engine/install/debian/), and `apt install git curl`.

- **Check:** `docker version` shows a server of version 28 or later, and `docker compose version` a
  version of 2.24 or later. Before version 28, Docker let other machines on the same network reach
  ports published on `127.0.0.1`.
- **Undo:** `apt purge` the packages. `/var/lib/docker` holds all containers and volumes.

### 2. Kanon's files

```
git clone <address of the Kanon repository> /opt/kanon
cd /opt/kanon
git tag                       # the released versions
git checkout <version>
cd deploy
```

- **Check:** `git describe --tags` prints the version you chose.
- **Undo:** `rm -r /opt/kanon`.

### 3. The settings

This writes `deploy/.env`, readable by root only, with three new random secrets:

```
(
  umask 077
  set -o noclobber            # never over an existing file: its key may be needed
  grep -vE '^KANON_(SECRET_KEY|FERNET_KEY|DB_PASSWORD)=' .env.example > .env &&
  {
    echo "KANON_SECRET_KEY=$(head -c 48 /dev/urandom | base64 | tr '+/' '-_')"
    echo "KANON_FERNET_KEY=$(head -c 32 /dev/urandom | base64 | tr '+/' '-_')"
    echo "KANON_DB_PASSWORD=$(head -c 48 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9')"
  } >> .env
)
```

Then edit `.env`: set `KANON_VERSION` to the version you checked out and `KANON_ALLOWED_HOSTS` to
the name people will use, such as `kanon.example.org`. If you use a model behind an API, empty
`COMPOSE_PROFILES`. The comments in the file explain the rest.

**Now copy `.env` to your password store.** No backup contains it, on purpose.

- **Check:** `ls -l .env` shows `-rw------- 1 root root`. `docker compose config --quiet` prints
  nothing; it names any setting that is still empty.
- **Undo:** delete `.env`, as long as nothing has been started with it.

### 4. The embedding model

Skip this step if you use a model behind an API.

```
./fetch-model.sh /srv/kanon/model
```

It downloads about 490 MB and checks every file against a hash. Give it a directory of its own: every
user of the machine can read it, and the script refuses one that holds anything else. The container
that runs the model cannot reach the internet.

- **Check:** the last line reads `The model is complete in /srv/kanon/model.` You can run the
  command again: it fetches only what is missing or damaged.
- **Undo:** `rm -r /srv/kanon/model`.

### 5. The image

```
docker compose build
```

- **Check:** `docker image ls kanon` lists your version.
- **Undo:** `docker image rm kanon:<version>`.

### 6. The database

```
docker compose run --rm web python manage.py migrate
```

This starts the database and creates its tables. You run migrations, here and when you upgrade;
Kanon never does so by itself, and does not start on a database that does not fit its version.

- **Check:** `docker compose run --rm web python manage.py check_schema` ends with
  `The database schema is the one this version of Kanon knows.`
- **Undo:** `docker compose down --volumes`. **It deletes the database and every document.** It is
  harmless now, and at no later time.

### 7. Start

```
docker compose up --detach --wait
```

- **Check:** `docker compose ps` shows `web`, `worker`, `db` and `inference` (not with a model behind
  an API) as `healthy`, and only `web` with a port, on `127.0.0.1`. This prints `{"status": "ok", …}`:
  `curl --header "Host: kanon.example.org" http://127.0.0.1:8000/healthz`
- **Undo:** `docker compose down` stops Kanon and keeps its data.

If a service does not become healthy, `docker compose logs <service>` says why.

### 8. The reverse proxy

Any proxy will do. Kanon relies on it for the following, and counts failed logins wrongly, or trusts
what a stranger sends, when it does not hold:

- there is **exactly one** proxy between people's browsers and Kanon;
- it sets `X-Forwarded-For` to the client's address, or appends that address to what the client sent;
- it **replaces** `X-Forwarded-Proto` with `https`;
- it passes on the `Host` the client asked for;
- it refuses requests above 26 MB: `KANON_UPLOAD_MAX_BYTES` and 1 MB more.

For nginx on the same machine:

```nginx
server {
    listen 443 ssl;
    server_name kanon.example.org;
    ssl_certificate     /etc/ssl/kanon/fullchain.pem;
    ssl_certificate_key /etc/ssl/kanon/privkey.pem;

    client_max_body_size 26m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
    }
}

server {
    listen 80;
    server_name kanon.example.org;
    return 301 https://$host$request_uri;
}
```

- **Check:** `nginx -t` finds no error. After `systemctl reload nginx`, `https://kanon.example.org/`
  shows Kanon's start page in a browser on your network. From another machine,
  `curl http://<this machine's address>:8000/` cannot connect.
- **Undo:** remove the two `server` blocks and reload nginx.

Browsers that have opened Kanon will use only HTTPS for that name for a year.

### 9. The first users

```
docker compose exec web python manage.py createsuperuser
```

It asks for an email address and a password. This is the administrator, who can create the others in
the browser, at `https://kanon.example.org/admin/`. The audit log records every user created, here or
there; an entry made at the command line names no person. You can also create users here:

```
docker compose exec web python manage.py createuser validator@example.org --staff --validator
docker compose exec web python manage.py createuser reviewer@example.org
```

You need at least one validator, who is **not** the person who uploads the catalogue: Kanon does not
let people sign off what they uploaded.

- **Check:** the administrator can log in at `https://kanon.example.org/accounts/login/`.
- **Undo:** deactivate the user, under **Users** at `/admin/`.

### 10. The embedding model's profile

For the bundled model:

```
docker compose exec web python manage.py bootstrap_local_inference --base-url http://inference:8080/v1
```

For a model behind an API, add a provider and a profile as [docs/model-providers.md
](../docs/model-providers.md) describes. Documents' text will be sent there, so read there what the
region you declare means.

Then, in the browser, as the administrator: **Model providers → Model profiles**, press **Test
connection**, then **Activate**.

- **Check:** `./check.sh` prints four lines that begin with `ok`.
- **Undo:** **Deactivate** the profile.

### 11. The catalogue

1. As a staff user, open **API tokens** and create a token with the scopes *Upload catalogue bundles*
   and *Read catalogue versions*. It is shown once.
2. Upload the catalogue, `catalogue/nis2` in Kanon's files. The token goes in through the
   environment, so that it is not in your shell's history:

   ```
   read -rs KANON_TOKEN && export KANON_TOKEN     # paste the token, then Enter
   docker compose run --rm --no-deps --env KANON_TOKEN \
     --volume /opt/kanon/catalogue/nis2:/bundle:ro \
     web kanon catalogue push /bundle --server https://kanon.example.org
   unset KANON_TOKEN
   ```

   With a certificate from an authority of your own, add
   `--volume /path/to/ca.pem:/ca.pem:ro --env SSL_CERT_FILE=/ca.pem`.
3. As the validator, open **Validation**, check each record against its source, then publish the
   version and the national layers you need.

- **Check:** the version is listed as published under **Catalogue**.
- **Undo:** a draft counts for nothing. A published version is withdrawn on its validation page, for
  good; a correction is a new version.

### 12. The first organisation

As the administrator, create it at `https://kanon.example.org/accounts/organisations/`. You become its first owner and can add
its members, who must have an account already.

- **Check:** a member logs in, chooses the organisation, uploads a document, and sees its passages
  within a minute or so.
- **Undo:** delete the document. An organisation cannot be deleted; remove its members instead.

### 13. The nightly backup

Set this up before anyone enters real data: see the next section.

## Backup

```
/opt/kanon/deploy/backup.sh /var/backups/kanon
```

This writes a new directory `/var/backups/kanon/kanon-<UTC time>/`:

| File | Content |
|---|---|
| `database.dump` | the whole database (`pg_dump`, custom format) |
| `media.tar` | the uploaded documents and the PDF reports |
| `README.txt`, `SHA256SUMS` | what this is, and the hashes that a restore checks |

- **It stops `web` and the worker while it copies,** so that the database and the files match, and
  starts them again. People see the proxy's error page meanwhile: seconds for a small installation,
  longer with many gigabytes of documents. A running job may delay it by up to two minutes. An upload
  that needs more than 30 seconds to finish is cut off. Run it at night. Should the machine go down during a backup, start Kanon again with
  `docker compose up --detach`.
- **It is confidential.** It holds every document and personal data in clear. Only root can read it;
  let your backup tool encrypt it.
- **It does not hold `deploy/.env`.** Keep that file in your password store, not beside the backups:
  together they give away the model providers' API keys. A restore without the old
  `KANON_FERNET_KEY` works, except that you must enter those API keys again.
- **It never deletes old backups.** A document deleted in Kanon stays in the backups made before.

To run it every night and keep two weeks, put this in `/etc/cron.d/kanon-backup`, as one line:

```
30 2 * * * root /opt/kanon/deploy/backup.sh /var/backups/kanon >/var/log/kanon-backup.log 2>&1 && find /var/backups/kanon -mindepth 1 -maxdepth 1 -name 'kanon-*' -mtime +14 -exec rm -r {} +
```

Backups older than two weeks are deleted only after a new one has succeeded. While backups fail,
nothing is deleted, however old it is. But no new backup is made either, so do not leave out the
warning below. Never delete old backups in a job of its own: after two weeks of failures it would take
the last good one.

- **Check:** the exit status is 0 and a new directory is there. A directory named `kanon-…` is always
  complete. When the exit status is not 0, the last lines say which of two things happened: `The backup
  FAILED.` means that there is no new backup; `Kanon did not start again` after `Backed up to …` means
  that the new backup is good and **Kanon is down**. Let your monitoring warn you when the newest
  directory is older than a day, and when Kanon does not answer ([Day to day](#day-to-day)). Try a
  restore on another machine now and then.
- **Undo:** delete the file in `/etc/cron.d`, and the directory.

## Restoring a backup

A backup is restored into an **empty** installation: on a new machine, or on this one after deleting
what is there. `restore.sh` never overwrites anything.

1. On a new machine, do steps 1 to 5 of [Installing](#installing), with the version in the backup's
   `README.txt`, and with the `.env` from your password store in place of a new one. Do not run step 6.

   On this machine, first back up what is there if you may still want it, and if Kanon still runs,
   write down what step 4 asks for: the audit log, in the admin, says who was deactivated, removed or
   given a new password since the backup. Then `docker compose down --volumes`, which **deletes the
   database and every document**.
2. Restore:

   ```
   ./restore.sh /var/backups/kanon/kanon-<UTC time>
   ```

   A backup holds the API tokens and sessions of its day, those withdrawn since included. So the
   script revokes every token and ends every session before Kanon can start on the restored data.
   Everyone logs in again, and makes new tokens.
3. Let nobody but yourself in yet: the passwords in the backup work. In nginx, put
   `allow <your address>; deny all;` in the `location` block and reload it. Then start Kanon without the
   worker:

   ```
   docker compose up --detach --wait web
   ```
4. Kanon now knows people, passwords and settings as they were on the day of the backup. Go through
   what was changed since, as the administrator:

   - **people deactivated** since: deactivate them again, under **Users** at `/admin/`;
   - **people removed from an organisation,** or given a lesser role, since: only an owner of the
     organisation can do that again, under **Members**. Let its owner in too, by adding their address
     in nginx, or deactivate the person until the owner has done it;
   - **staff, validator or administrator rights taken away** since: take them away again, under
     **Users**;
   - **passwords changed** since, above all those changed because somebody else knew them: the old one
     works again. Set a new one with
     `docker compose exec web python manage.py changepassword <email>`;
   - **model providers** disabled or replaced since: do it again, under **Model providers**, before the
     next step. The worker sends documents' text to the one that is active;
   - **documents deleted** since are back, and **catalogue versions withdrawn** since are published
     again: the organisation deletes the first again, and a validator withdraws the second.
5. Start the worker, and let people in again:

   ```
   docker compose up --detach --wait
   ./check.sh
   ```

   The worker takes up what was waiting when the backup was made: documents to read and to embed,
   assessment runs, evaluations, explanations and PDF reports. It calls the active models for them.
   Some of that work may have been done after the backup; it is done again, on the restored data, and
   nothing appears twice. A document whose text must not be sent has to be
   deleted before this step.

- **Check:** `restore.sh` ends with `Restored. Every file is there. Nobody is logged in, and no API
  token works.`, and `check.sh` prints four lines that begin with `ok`.
- **Undo:** `docker compose down --volumes`, and restore another backup.

If `restore.sh` refuses, it says why and has changed nothing. If it stops half way, or says `The
restore FAILED`, Kanon does not start on what is there. Empty the installation as above and start
again.

If it reports that names and files differ, everything is restored, and the difference was there
before the backup. Each line is `<organisation>/<file>`:

- `<` is a file the database names and that is missing. A document without its file cannot be
  downloaded or read again: delete it in Kanon and upload it again. For a PDF report, ask for it again
  on the reports page.
- `>` is a file the database does not name, left by an upload or a job that was cut off. Nobody can
  reach it, but it may hold a document. Delete it:
  `docker compose run --rm --no-deps web rm /var/lib/kanon/media/<organisation>/<file>`

## Upgrading

Read `CHANGELOG.md` of the new version first. Kanon is down from `docker compose stop` to
`docker compose up`.

```
cd /opt/kanon && git fetch --tags && git checkout <new version> && cd deploy
docker compose config --quiet        # compare .env with .env.example if it complains
```

Set `KANON_VERSION` in `.env` to the new version, then:

```
docker compose build
docker compose stop web worker
./backup.sh /var/backups/kanon
docker compose run --rm web python manage.py migrate
docker compose up --detach --wait
./check.sh
```

- **Check:** `check.sh` prints four lines that begin with `ok`.
- **Undo:** the next section. **Keep the backup until you are sure of the new version.**

If you forget to migrate, `web` and the worker do not start, and their logs say so.

## Rolling back

Set `KANON_VERSION` in `.env` to the old version, `git checkout <old version>`, and
`docker compose build` if its image is gone. Then:

- **If the upgrade ran no migration,** `docker compose up --detach --wait` is all.
- **If it ran one, only the backup brings you back.** The old version does not start on the newer
  database, and its log names the migrations it does not know. Restore the backup taken during the
  upgrade ([above](#restoring-a-backup)), every step: access withdrawn since the upgrade is back
  otherwise. **Everything entered since is lost.**

- **Check:** `./check.sh`. It is also the way to tell the two cases apart: if `web` does not start,
  you are in the second.

## Day to day

- **Logs:** `docker compose logs --follow web worker`. Docker keeps at most 50 MB per service.
- **One worker.** Version 0.1 runs one worker, which does one job at a time: a large PDF report can
  take over a minute, and what is queued behind it waits. Do not start a second one.
- **After a reboot** everything starts by itself, unless you had stopped it.
- **After changing `.env`:** `docker compose up --detach --wait`. The database's password is set when
  the database is created, so changing `KANON_DB_PASSWORD` in the file alone locks Kanon out.
- **Monitoring:** ask `https://kanon.example.org/healthz` for status 200. `check.sh` is not for
  monitoring: it queues a job and calls the model, and a model that does not answer is taken out of
  service until staff test and activate it again.
- **Security updates** of Debian's libraries inside the image: `docker compose build --pull --no-cache`,
  then `docker compose up --detach --wait`. The base images are fixed by each version of Kanon.
- **A locked account:** staff end the lockout under **Locked logins**.
- **A forgotten password:** `docker compose exec web python manage.py changepassword <email>`
- **An organisation without an active owner:**
  `docker compose exec web python manage.py addowner <organisation's slug> <email>`
- The embedding model, the encryption key and the catalogue: [docs/OPERATIONS.md
  ](../docs/OPERATIONS.md).
