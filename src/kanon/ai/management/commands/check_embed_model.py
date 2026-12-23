"""`manage.py check_embed_model`: run the connection test of the active embed profile, as the
button on the model profiles page does, for `deploy/check.sh`.

It is the same test with the same consequences: it is audited, and a test whose call failed takes
the profile out of service until staff test and activate it again.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from kanon.ai.errors import ActiveModelTestFailedError, AiError, NoActiveEmbedModelError
from kanon.ai.models import ModelRole
from kanon.ai.selectors import active_profile
from kanon.ai.services_test_connection import run_connection_test
from kanon.audit.origins import Origin, declared_origin


class Command(BaseCommand):
    help = "Test the connection to the active embedding model."

    def handle(self, *_args: Any, **_options: Any) -> None:
        try:
            answered = self._test_active_model()
        except AiError as error:
            raise CommandError(error) from error
        self.stdout.write(answered)

    @staticmethod
    def _test_active_model() -> str:
        profile = active_profile(ModelRole.EMBED)
        if profile is None:
            raise NoActiveEmbedModelError
        with declared_origin(Origin.CLI):
            result = run_connection_test(None, profile)
        if not result.succeeded:
            raise ActiveModelTestFailedError(profile.model_name, result.error)
        return (
            f"{profile.model_name} answered in {result.duration_ms} ms "
            f"with {result.dimensions} dimensions."
        )
