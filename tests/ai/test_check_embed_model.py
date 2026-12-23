"""`manage.py check_embed_model`: the connection test of the active embed profile, from
deploy/check.sh."""

from io import StringIO

import httpx
import pytest
import respx
from django.core.management import CommandError, call_command

from kanon.ai.models import AdapterKind, ModelProfile, ModelRole
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin
from tests.factories import make_active_profile

pytestmark = pytest.mark.django_db

BASE_URL = "http://127.0.0.1:8080/v1"


@pytest.mark.usefixtures("fake_models")
def test_a_model_that_answers_is_reported_and_the_test_is_audited() -> None:
    out = StringIO()

    call_command("check_embed_model", stdout=out)

    assert "with 384 dimensions" in out.getvalue()
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert (event.origin, event.actor, event.data["succeeded"]) == (Origin.CLI, None, True)


def test_a_model_that_does_not_answer_is_an_error_and_goes_out_of_service() -> None:
    profile = make_active_profile(
        ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL, dimensions=384
    )

    with respx.mock() as router:
        router.post(BASE_URL + "/embeddings").mock(return_value=httpx.Response(500))
        with pytest.raises(CommandError, match=r"did not succeed: .*HTTP 500"):
            call_command("check_embed_model")

    assert not ModelProfile.objects.get(pk=profile.pk).is_active


def test_no_active_model_is_an_error() -> None:
    with pytest.raises(CommandError, match="No embedding model is active"):
        call_command("check_embed_model")
