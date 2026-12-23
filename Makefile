.PHONY: dev gate test fmt

# Export the local .env, when there is one, to every target (see .env.example).
ifneq (,$(wildcard .env))
include .env
export
endif

COMPOSE := docker compose -f docker-compose.dev.yml

# The database and the inference container in containers; the web server and one worker on
# the host. Ctrl-C stops both. The first start waits while the container downloads its model.
dev:
	$(COMPOSE) up --detach --wait db inference
	uv run python manage.py migrate
	trap 'kill 0' EXIT; \
	uv run python manage.py procrastinate worker & \
	uv run python manage.py runserver

gate:
	scripts/gate.sh

test:
	uv run pytest tests

fmt:
	uv run ruff format
	uv run ruff check --fix
