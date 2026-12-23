# Model providers

Kanon uses models in three roles:

| Role | Needed | What it does |
|---|---|---|
| Embed | Yes | Turns passages and requirement texts into vectors, so that passages can be ranked by similarity to each requirement |
| Rerank | No | Re-scores the best-ranked passages for a requirement |
| Chat | No, off by default | Writes a short rationale for a proposal. Its output never changes a status, a score, a rank or a report |

A **provider** is an endpoint Kanon may send text to: a name, a wire format, a base URL, an
optional API key and the region you declare for it. A **model profile** is one model of a
provider, configured for one role. Each role has at most one active profile.

Everything on this page is done by staff in the web interface, under **Model providers** in the
top navigation (`/models/`), except the one command that sets up the bundled container. Every
change, and every connection test, is recorded in the audit log.

## The region is your declaration

Kanon cannot find out where an endpoint is hosted. When you add a provider, or declare its region
again later, you state where its endpoint is hosted, and you are responsible for that statement.
Kanon records who made the declaration and when. The regions are:

| Region | Meaning |
|---|---|
| `local` | This machine or your own network |
| `eu` | Hosted in the European Union |
| `non_eu` | Hosted outside the European Union |
| `unknown` | You do not know. Treated as `non_eu` |

Declare the region of the place where the text is processed, not of the company that runs it.
If a provider cannot tell you where your requests are processed, declare `unknown`.

Your declaration is for one base URL. When you change a provider's base URL, the edit page asks
for the region of the new endpoint and for the declaration again, and refuses the change without
them. So the person and date shown beside a provider always belong to a declaration made for the
base URL in use, and under `eu_only` a provider moved to an endpoint outside the EU is refused.

## What `eu_only` refuses, and why

`KANON_AI_RESIDENCY` sets the residency policy. It is `eu_only` unless you set it to `any`.

Under `eu_only`, a provider declared `non_eu` or `unknown`:

- cannot have a profile activated;
- is refused at the moment of every call, even if its profile was activated earlier under
  `any`, or before its region was declared again;
- cannot be connection-tested.

The reason: the text Kanon sends to an embedding model is the text of your organisation's own
documents. Under `eu_only` that text goes only to endpoints you have declared local or in the
EU. The status page (`/models/`) shows the policy in force.

Independently of the policy, Kanon checks every base URL when a provider is saved and again
before each call:

- `https` is required, except for a provider declared `local`, which may use `http`;
- a user name or password in the URL is refused: put the key in the API key field;
- link-local, multicast and cloud-metadata addresses are always refused;
- private and loopback addresses are refused unless the provider is declared `local`;
- redirects are not followed.

## Wire formats

Kanon speaks three wire formats. A provider that speaks one of them is added by configuration,
without changing code.

| Wire format | Roles | Spoken by |
|---|---|---|
| OpenAI-compatible | Embed, chat | `POST {base URL}/embeddings` and `POST {base URL}/chat/completions`: the bundled container, Ollama, vLLM, llama.cpp server, Mistral, OpenRouter and most hosted APIs |
| Text Embeddings Inference reranker | Rerank | `POST {base URL}/rerank` of a text-embeddings-inference container serving a reranker model |
| Cohere-compatible reranker | Rerank | `POST {base URL}/rerank` with `query`, `documents` and `results[]` |

The base URL is everything before `/embeddings`, `/chat/completions` or `/rerank`. For most
OpenAI-compatible servers it ends in `/v1`.

A profile's role must be one of the roles its provider's wire format serves: Kanon refuses to
create or activate a rerank profile on an OpenAI-compatible provider, for example, and refuses
to change a provider's wire format to one that cannot serve the roles of its profiles.

## Adding a provider and a profile, step by step

1. **Providers → Add a provider.** Give a name, the wire format, the base URL, the API key if
   the provider needs one, and the region. Tick the declaration and save. Tick **Enabled** now,
   or enable the provider later from the list: a disabled provider is never called.
2. **Model profiles → Add a model profile.** Choose the provider and the role, and give:
   - the **model name** as the provider spells it;
   - the **query prefix** and **passage prefix**, if the model's documentation asks for them
     (E5 models ask for `query: ` and `passage: `, each ending with a space). Kanon puts the
     query prefix before each requirement text and the passage prefix before each passage;
   - the **largest batch**, for an embed or rerank profile: the most texts the provider accepts
     in one request. More texts are sent in several requests. Leave it empty for a chat profile,
     which sends one conversation per request;
   - the **longest input, in characters**. Each longer text is cut to this length, and the audit
     log counts the cuts of each call. Set it so that the text fits the model's input limit. It
     applies to each passage or requirement text with its prefix (embed), to the requirement text
     and each passage (rerank), and to the instructions and the message (chat; the passage is at
     the end of the message, so it is cut first).
3. **Test connection** on the profile. The test sends fixed text, never your documents:
   - for an embed profile, two short sentences. It reports how long the call took and how many
     dimensions the vectors have, and records the dimensions on the profile;
   - for a rerank profile, one fixed question and passage, and reports the score;
   - for a chat profile, a request for a one-word reply, and shows the start of the reply,
     marked as machine-generated.

   If the test does not succeed, the message gives the provider's name and the reason (for
   example "the provider refused the request with HTTP 401", which usually means a wrong API
   key). The message never contains the key. The test makes one attempt and gives up after at
   most 25 seconds.
4. **Activate** the profile. An embed profile can be activated only while its latest connection
   test passed. A failed test clears the dimensions it recorded, and takes the profile out of
   service if it was active: test again, then activate. A test that Kanon refuses before any
   call (the provider is disabled, or the residency policy or the base URL check forbids it) is
   not a failed test: it shows the reason and leaves the profile as it was. Activating a profile
   deactivates the role's previous one.

   Changing a provider's base URL or wire format retires every profile of that provider for
   good: its active profile is deactivated, and none of them can be activated again, because
   the new endpoint may serve another model under the same name. Add a new profile for the new
   endpoint, test it and activate it. Documents are then embedded again with the new profile,
   and vectors of the old one are never mixed with the new.

   Changing the base URL also needs a new declaration of the region, and removes the stored API
   key (see below).

The API key field is write-only. It is always shown empty: when editing a provider, leave it empty
to keep the stored key, or type a new key to replace it. A stored key is never sent to a new base
URL: when you change the base URL, enter the key the new endpoint needs with the change. If you
leave the field empty, the stored key is removed, and the page says so. Keys are stored encrypted
with `KANON_FERNET_KEY`; if that variable changes, enter each key again.

## The bundled inference container

`docker-compose.dev.yml` runs the default embedder next to the development database:
text-embeddings-inference on the CPU, serving `intfloat/multilingual-e5-small` (384 dimensions,
multilingual). It needs no GPU.

- The image is pinned by digest and the model by its commit on the Hugging Face Hub, so every
  machine computes the same vectors.
- The model files live in the named volume `kanon-dev-models`. The first start downloads them
  from the Hugging Face Hub, which takes a minute or two; later starts read them from the
  volume.

What the container contacts, and when:

- **First start only:** `huggingface.co`, to download the pinned model files (and to ask for a
  few optional configuration files this model does not have, which answer 404). Nothing about
  Kanon or your documents is sent; the requests name the model and its commit.
- **Every later start:** nothing. Once the model is in the volume, the container starts the
  server on the model's directory in the volume, and text-embeddings-inference 1.10.1 then
  makes no request to the Hub. It also has no usage statistics to switch off, and sends
  traces only to an OpenTelemetry endpoint, which is not configured.
- The environment variables `HF_HUB_OFFLINE` and `HF_HUB_DISABLE_TELEMETRY` belong to the
  Python Hugging Face client; the Rust client inside this container does not read them, so the
  compose file does not set them.

To start again from a clean download, remove the volume (`docker volume rm`, with the stack
stopped). In production the container never downloads anything: `deploy/fetch-model.sh` fetches the
same files as a separate step, and the container runs on a network with no way out
([deploy/RUNBOOK.md](../deploy/RUNBOOK.md)).
- The container is published on the loopback address of your machine only, at port 8080
  (`KANON_DEV_INFERENCE_PORT` changes it). Nothing beyond your machine can reach it.

To use it:

```
make dev                                            # starts the database and the container
uv run python manage.py bootstrap_local_inference   # in another terminal
```

`bootstrap_local_inference` creates the provider "Local inference" at
`http://127.0.0.1:8080/v1`, declared `local`, enabled and with no key, and an inactive embed
profile for `intfloat/multilingual-e5-small` with the prefixes `query: ` and `passage: `,
batches of at most 32 texts (the container's default limit) and input cut at 2000 characters
(about the model's limit of 512 tokens). It prints what it created. If you changed the port, pass
`--base-url http://127.0.0.1:<port>/v1`. Run it once: a second run refuses, because the provider
already exists.

Then, under **Model profiles**, press **Test connection** for the profile: it reports 384
dimensions. Press **Activate**.

## A self-hosted OpenAI-compatible server

Any server on your own network that speaks the OpenAI embeddings format can replace the bundled
container: another text-embeddings-inference container on a bigger machine, Ollama, vLLM or
llama.cpp server.

1. Add a provider with the wire format **OpenAI-compatible** and the server's base URL, for
   example `http://<server>:<port>/v1`. Declare it `local` if it runs on your own network; only
   a `local` provider may use `http` or a private address.
2. Add an embed profile with the model name the server expects and the prefixes the model's
   documentation gives. Set the largest batch to the server's limit.
3. Test the connection, then activate the profile.

## An EU-hosted API

1. Add a provider with the wire format **OpenAI-compatible**, the API's base URL (`https`
   only), and your API key. Declare it `eu` only if you have established that your requests are
   processed in the EU, for example from the provider's contract or data processing terms.
2. Add a profile for the role you want, with the model name as the API spells it and the batch
   and input limits from its documentation.
3. Test the connection, then activate the profile.

## Turning a role off

**Deactivate** the role's profile. The role then has no model: Kanon refuses to embed or to
write a rationale until a profile of that role is active again, and with no rerank profile
active nothing is reranked.
