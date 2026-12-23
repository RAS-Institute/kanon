# The one image of Kanon: `web`, `worker` and every management command run from it
# (deploy/docker-compose.yml). It holds no setting that is secret and takes none as a build
# argument. Base images are pinned by version and digest; raise both together.
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.13.18-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS build
COPY --from=uv /uv /usr/local/bin/uv
# Compiled here, because the containers run on a read-only filesystem.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# The dependencies first: a change of Kanon's own code reuses this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY LICENSE NOTICE README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13.18-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
# The text layout libraries WeasyPrint loads. It is given its fonts by Kanon and needs no others.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
    && rm -rf /var/lib/apt/lists/*
# A fixed number, because the files in the media volume and in its backups belong to it. A new
# named volume takes the owner and mode of the directory it is mounted on.
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin kanon \
    && install --directory --owner=kanon --group=kanon --mode=0700 /var/lib/kanon/media
WORKDIR /app
COPY --from=build /app/.venv ./.venv
# Readable by that user, whatever the umask the checkout was made with.
COPY --chmod=0644 LICENSE NOTICE manage.py ./
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 KANON_STATIC_ROOT=/app/static
# The settings module needs these variables to load; collecting files uses none of them.
RUN KANON_ENV=development KANON_SECRET_KEY=unused KANON_ALLOWED_HOSTS=unused \
    KANON_DATABASE_URL=postgresql://unused/unused KANON_MEDIA_ROOT=/unused \
    python manage.py collectstatic --no-input
USER kanon
