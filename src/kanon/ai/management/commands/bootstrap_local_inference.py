"""`manage.py bootstrap_local_inference`: configure Kanon to embed with the bundled inference
container of docker-compose.dev.yml.

Creates the provider, declared `local`, and its inactive embed profile with the prefixes the
model's card documents. A data migration would create them on every database, production ones
included; this command creates them only where the operator runs it. Then,
on the model profiles page, "Test connection" measures the dimensions and the profile can be
activated.
"""

from argparse import ArgumentParser
from typing import Any, Final

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from kanon.ai import services
from kanon.ai.errors import AiError
from kanon.ai.models import AdapterKind, ModelRole
from kanon.ai.residency import Region
from kanon.audit.origins import Origin, declared_origin

PROVIDER_NAME: Final = "Local inference"
DEFAULT_BASE_URL: Final = "http://127.0.0.1:8080/v1"
# The model and revision that docker-compose.dev.yml serves; the name is what the container
# reports, though text-embeddings-inference serves its one model whatever name is sent.
MODEL_NAME: Final = "intfloat/multilingual-e5-small"
# The model card: "Each input text should start with "query: " or "passage: ", even for
# non-English texts."
QUERY_PREFIX: Final = "query: "
PASSAGE_PREFIX: Final = "passage: "
# text-embeddings-inference refuses a request of more than 32 inputs by default
# (--max-client-batch-size).
MAX_BATCH: Final = 32
# The model reads at most 512 tokens and the container would cut longer input without telling
# Kanon. About 2000 characters of European-language text fit in 512 tokens, so Kanon cuts at
# that length itself, where the gateway counts each cut.
MAX_INPUT_CHARS: Final = 2000


class Command(BaseCommand):
    help = "Create the provider and the embed profile for the bundled inference container."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--base-url",
            default=DEFAULT_BASE_URL,
            help=f"The container's OpenAI-compatible API (default {DEFAULT_BASE_URL}).",
        )

    def handle(self, *_args: Any, **options: Any) -> None:
        details = services.ProviderDetails(
            name=PROVIDER_NAME,
            adapter_kind=AdapterKind.OPENAI_COMPATIBLE,
            base_url=options["base_url"],
            is_enabled=True,
        )
        try:
            with declared_origin(Origin.CLI), transaction.atomic():
                provider = services.create_provider(
                    None, details, region=Region.LOCAL, api_key=None
                )
                profile = services.create_profile(
                    None,
                    services.ProfileDetails(
                        provider=provider,
                        role=ModelRole.EMBED,
                        model_name=MODEL_NAME,
                        max_batch=MAX_BATCH,
                        max_input_chars=MAX_INPUT_CHARS,
                        query_prefix=QUERY_PREFIX,
                        passage_prefix=PASSAGE_PREFIX,
                    ),
                )
        except AiError as error:
            raise CommandError(error) from error
        self.stdout.write(
            f"Created provider “{provider.name}” at {provider.base_url}, declared local, "
            "enabled, with no API key."
        )
        self.stdout.write(
            f"Created the inactive embed profile {profile.model_name} with query prefix "
            f"“{QUERY_PREFIX}”, passage prefix “{PASSAGE_PREFIX}”, batches of at most "
            f"{MAX_BATCH} and input cut at {MAX_INPUT_CHARS} characters."
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Next: on the model profiles page, run “Test connection” for it, then activate it."
            )
        )
