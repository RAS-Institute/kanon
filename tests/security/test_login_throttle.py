"""Failed logins lock the account and the address they name, for a while, wherever a password is
checked (the reasons are in docs/THREAT_MODEL.md)."""

import logging
import sys
from datetime import timedelta

import pytest
from axes.models import AccessAttempt, AccessLog
from django.db import connection
from django.db.models import F
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from pytest_django import Settings

from kanon.accounts.errors import StaffRequiredError
from kanon.accounts.login_throttle import (
    LockoutKind,
    account_name,
    current_lockouts,
    lift_lockout,
)
from kanon.accounts.models import User
from kanon.accounts.tasks import forget_expired_attempts_job
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import TEST_PASSWORD, make_superuser, make_user

LOGIN = reverse("accounts:login")
OWN_PASSWORD = reverse("accounts:password")
LOCKOUTS = reverse("accounts:lockouts")
LIFT = reverse("accounts:lift-lockout")
WRONG = "a wrong guess at it"
NEW_PASSWORD = "a quite different passphrase"  # noqa: S105 -- test data, not a secret
# Documentation addresses (RFC 5737): the attacker's, somebody else's, and the proxy's.
HERE, ELSEWHERE, PROXY = "192.0.2.1", "198.51.100.7", "203.0.113.9"
LIMIT = 3

pytestmark = pytest.mark.django_db


@pytest.fixture
def low_limit(settings: Settings) -> None:
    """Three failures lock, not ten: every checked password costs an Argon2 hash."""
    settings.AXES_FAILURE_LIMIT = LIMIT


def log_in(
    email: str, password: str = WRONG, address: str = HERE, page: str = LOGIN, **headers: str
) -> HttpResponseBase:
    """One attempt from the address, by a browser with no session."""
    posted = {"username": email, "password": password}
    return Client().post(page, posted, REMOTE_ADDR=address, headers=headers)


def fail(times: int, email: str, address: str = HERE) -> None:
    for _ in range(times):
        log_in(email, address=address)


def let_pass(time: timedelta) -> None:
    """Age every recorded attempt."""
    AccessAttempt.objects.update(attempt_time=F("attempt_time") - time)


# Where and when


def test_the_tenth_failure_locks_the_account_even_to_the_right_password() -> None:
    user = make_user(password=TEST_PASSWORD)

    before = [log_in(user.email).status_code for _ in range(9)]
    tenth = log_in(user.email)
    right = log_in(user.email, TEST_PASSWORD)

    assert before == [200] * 9
    assert (tenth.status_code, right.status_code) == (429, 429)
    assert "sessionid" not in right.cookies


@pytest.mark.usefixtures("low_limit")
def test_the_admin_login_page_is_throttled() -> None:
    admin = make_user(password=TEST_PASSWORD, is_staff=True)
    page = reverse("admin:login")

    refused = [log_in(admin.email, page=page).status_code for _ in range(LIMIT)]

    assert refused == [200, 200, 429]
    assert log_in(admin.email, TEST_PASSWORD, page=page).status_code == 429


@pytest.mark.usefixtures("low_limit")
def test_the_own_password_page_is_throttled(client: Client) -> None:
    user = make_user(password=TEST_PASSWORD)
    client.force_login(user)

    def change(current: str) -> int:
        posted = {
            "old_password": current,
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        }
        return client.post(OWN_PASSWORD, posted).status_code

    assert [change(WRONG) for _ in range(LIMIT)] == [200, 200, 429]
    assert change(TEST_PASSWORD) == 429
    user.refresh_from_db()
    assert user.check_password(TEST_PASSWORD)


def test_the_admins_own_password_change_leads_to_the_throttled_page(client: Client) -> None:
    client.force_login(make_superuser())

    response = client.post("/admin/password_change/", {"old_password": WRONG})

    assert response.status_code == 302
    assert response["Location"] == OWN_PASSWORD


@pytest.mark.usefixtures("low_limit")
def test_a_lockout_ends_fifteen_minutes_after_the_last_failure() -> None:
    user = make_user(password=TEST_PASSWORD)
    fail(LIMIT, user.email)

    let_pass(timedelta(minutes=14))
    early = log_in(user.email, TEST_PASSWORD)
    let_pass(timedelta(minutes=1))

    assert early.status_code == 429
    assert log_in(user.email, TEST_PASSWORD).status_code == 302


@pytest.mark.usefixtures("low_limit")
def test_a_refused_login_does_not_extend_the_lockout() -> None:
    user = make_user(password=TEST_PASSWORD)
    fail(LIMIT, user.email)
    [before] = current_lockouts()[:1]

    log_in(user.email)

    assert current_lockouts()[0] == before


# What is counted


@pytest.mark.usefixtures("low_limit")
def test_failures_from_many_addresses_lock_the_account() -> None:
    user = make_user(password=TEST_PASSWORD)
    for last in range(LIMIT):
        log_in(user.email, address=f"192.0.2.{last + 10}")

    assert log_in(user.email, TEST_PASSWORD, ELSEWHERE).status_code == 429


@pytest.mark.usefixtures("low_limit")
def test_another_letter_case_is_the_same_account() -> None:
    user = make_user("person@example.org", password=TEST_PASSWORD)
    for last, typed in enumerate(
        ["person@example.org", "PERSON@example.org", "Person@Example.org"]
    ):
        log_in(typed, address=f"192.0.2.{last + 10}")

    assert log_in(user.email, TEST_PASSWORD, ELSEWHERE).status_code == 429


@pytest.mark.usefixtures("low_limit")
def test_failures_for_many_accounts_lock_the_address_and_no_other() -> None:
    user = make_user(password=TEST_PASSWORD)
    for number in range(LIMIT):
        log_in(f"person{number}@example.org")

    assert log_in(user.email, TEST_PASSWORD, HERE).status_code == 429
    assert log_in(user.email, TEST_PASSWORD, ELSEWHERE).status_code == 302


@pytest.mark.usefixtures("low_limit")
def test_logging_in_to_ones_own_account_clears_no_failure_at_anothers() -> None:
    attacker, victim = make_user(password=TEST_PASSWORD), make_user(password=TEST_PASSWORD)
    fail(LIMIT - 1, victim.email)

    assert log_in(attacker.email, TEST_PASSWORD).status_code == 302

    assert log_in(victim.email).status_code == 429


@pytest.mark.usefixtures("low_limit")
def test_the_answer_does_not_say_whether_the_account_exists() -> None:
    user = make_user(password=TEST_PASSWORD)
    fail(LIMIT, user.email, HERE)
    fail(LIMIT, "nobody@example.org", ELSEWHERE)

    known = log_in(user.email, TEST_PASSWORD, "192.0.2.50")
    unknown = log_in("nobody@example.org", TEST_PASSWORD, "192.0.2.51")

    assert known.status_code == unknown.status_code == 429
    assert known.getvalue() == unknown.getvalue()


@pytest.mark.usefixtures("low_limit")
def test_no_spelling_tells_a_name_with_an_account_from_one_without() -> None:
    """The database turns `İ` into `i`; Python's `lower()` does not."""
    make_user("reviewer@example.org", password=TEST_PASSWORD)
    fail(LIMIT, "revİewer@example.org", HERE)
    fail(LIMIT, "receİver@example.org", ELSEWHERE)

    known = log_in("reviewer@example.org", address="192.0.2.50")
    unknown = log_in("receiver@example.org", address="192.0.2.51")

    assert known.status_code == unknown.status_code
    assert known.getvalue() == unknown.getvalue()


def test_two_spellings_share_a_count_exactly_when_they_find_the_same_account() -> None:
    """Every character that has a letter case, by the database's rule or by Python's."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT chr(n) FROM generate_series(1, 1114111) AS n"
            " WHERE n NOT BETWEEN 55296 AND 57343 AND lower(chr(n)) <> chr(n)"
        )
        cased = {character for (character,) in cursor.fetchall()}
    cased |= {
        character
        for character in map(chr, range(1, sys.maxunicode + 1))
        if character.lower() != character
    }
    spellings = sorted(
        {
            f"{spelling}@example.org"
            for character in cased
            for spelling in (character, character.lower(), character.casefold())
        }
    )

    def counted_names() -> list[str]:
        return [account_name(HttpRequest(), {"username": typed}) for typed in spellings]

    before_any_account = counted_names()
    accounts = [
        (User.objects.with_email(typed).first() or User.objects.create(email=typed)).pk
        for typed in spellings
    ]

    assert len(cased) > 1000
    assert counted_names() == before_any_account
    pairs = set(zip(accounts, before_any_account, strict=True))
    assert len(set(accounts)) == len(set(before_any_account)) == len(pairs)


# Behind the reverse proxy


@pytest.mark.usefixtures("low_limit")
def test_behind_the_proxy_a_client_can_neither_forge_its_address_nor_lock_out_the_others(
    settings: Settings,
) -> None:
    settings.KANON_BEHIND_PROXY = True
    user = make_user(password=TEST_PASSWORD)
    for number in range(LIMIT):
        forged = {"X-Forwarded-For": f"192.0.2.{number + 10}, {HERE}"}
        log_in(f"person{number}@example.org", address=PROXY, **forged)

    def right_password_from(address: str) -> int:
        stated = {"X-Forwarded-For": address}
        return log_in(user.email, TEST_PASSWORD, PROXY, **stated).status_code

    assert right_password_from(f"192.0.2.99, {HERE}") == 429
    assert right_password_from(ELSEWHERE) == 302


@pytest.mark.usefixtures("low_limit")
@pytest.mark.parametrize("stated", [{}, {"X-Forwarded-For": "unknown"}], ids=["none", "no address"])
def test_a_proxy_that_states_no_address_locks_accounts_only_and_the_log_says_so(
    settings: Settings, caplog: pytest.LogCaptureFixture, stated: dict[str, str]
) -> None:
    settings.KANON_BEHIND_PROXY = True
    user = make_user(password=TEST_PASSWORD)
    for number in range(LIMIT):
        log_in(f"person{number}@example.org", address=PROXY, **stated)
    shared = log_in(user.email, TEST_PASSWORD, PROXY, **stated)
    for _ in range(LIMIT):
        log_in(user.email, address=PROXY, **stated)

    assert shared.status_code == 302
    assert log_in(user.email, TEST_PASSWORD, PROXY, **stated).status_code == 429
    assert [lockout.kind for lockout in current_lockouts()] == [LockoutKind.ACCOUNT]
    assert "stated no client address" in caplog.text


@pytest.mark.usefixtures("low_limit")
def test_with_no_proxy_the_forwarded_header_is_ignored() -> None:
    for number in range(LIMIT):
        forged = {"X-Forwarded-For": f"192.0.2.{number + 10}"}
        log_in(f"person{number}@example.org", **forged)

    assert [lockout.value for lockout in current_lockouts()] == [HERE]


# What is kept


def test_what_was_typed_is_not_kept_and_the_log_names_nobody(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    user = make_user(password=TEST_PASSWORD)
    client.force_login(user)
    posted = {
        "old_password": WRONG,
        "new_password1": NEW_PASSWORD,
        "new_password2": NEW_PASSWORD,
    }

    for _ in range(2):
        client.post(f"{OWN_PASSWORD}?note={WRONG}", posted, REMOTE_ADDR=HERE)

    [kept] = AccessAttempt.objects.values()
    assert kept["failures_since_start"] == 2
    assert (kept["get_data"], kept["post_data"], kept["http_accept"]) == ("", "", "")
    for secret in (WRONG, NEW_PASSWORD):
        assert secret not in str(kept)
        assert secret not in caplog.text
    for personal in (user.email, HERE):
        assert personal not in caplog.text


def test_a_successful_login_is_not_recorded() -> None:
    user = make_user(password=TEST_PASSWORD)

    assert log_in(user.email, TEST_PASSWORD).status_code == 302

    assert not AccessLog.objects.exists()
    assert not AccessAttempt.objects.exists()


def test_the_worker_forgets_the_attempts_that_no_longer_count() -> None:
    log_in("earlier@example.org")
    let_pass(timedelta(minutes=16))
    log_in("later@example.org", address=ELSEWHERE)
    # The login above cleaned up by itself; age one of two that are both there.
    log_in("earlier@example.org")
    AccessAttempt.objects.filter(username="earlier@example.org").update(
        attempt_time=timezone.now() - timedelta(minutes=16)
    )

    forget_expired_attempts_job(0)

    assert [kept.username for kept in AccessAttempt.objects.all()] == ["later@example.org"]


# Staff


@pytest.mark.usefixtures("low_limit")
def test_staff_see_the_lockouts_and_lift_one_with_an_audit_event(client: Client) -> None:
    user = make_user(password=TEST_PASSWORD)
    staff = make_user(is_staff=True)
    client.force_login(staff)
    fail(LIMIT, user.email)

    listed = client.get(LOCKOUTS).content.decode()
    client.post(LIFT, {"kind": "account", "value": user.email})

    assert user.email in listed
    assert HERE in listed
    assert log_in(user.email, TEST_PASSWORD).status_code == 302
    event = AuditEvent.objects.get(action=actions.LOGIN_LOCKOUT_LIFTED)
    assert event.actor == staff
    assert event.data == {"kind": "account", "user": str(user.public_id), "failures": LIMIT}


@pytest.mark.usefixtures("low_limit")
def test_the_event_of_a_lifted_address_does_not_hold_the_address() -> None:
    for number in range(LIMIT):
        log_in(f"person{number}@example.org")

    assert lift_lockout(make_user(is_staff=True), LockoutKind.ADDRESS, HERE)

    assert current_lockouts() == []
    event = AuditEvent.objects.get(action=actions.LOGIN_LOCKOUT_LIFTED)
    assert event.data == {"kind": "address", "user": None, "failures": LIMIT}


@pytest.mark.usefixtures("low_limit")
def test_a_lockout_that_has_ended_is_not_lifted_again(client: Client) -> None:
    client.force_login(make_user(is_staff=True))
    fail(LIMIT - 1, "person@example.org")

    page = client.post(LIFT, {"kind": "account", "value": "person@example.org"}, follow=True)

    assert "already ended" in page.content.decode()
    assert not AuditEvent.objects.filter(action=actions.LOGIN_LOCKOUT_LIFTED).exists()
    assert AccessAttempt.objects.exists()


@pytest.mark.usefixtures("low_limit")
def test_the_service_lets_nobody_but_staff_lift_a_lockout() -> None:
    fail(LIMIT, "person@example.org")
    member: User = make_user()

    with pytest.raises(StaffRequiredError):
        lift_lockout(member, LockoutKind.ACCOUNT, "person@example.org")

    assert len(current_lockouts()) == 2
