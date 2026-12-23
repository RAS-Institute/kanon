"""Every organisation-owned model has a registered two-organisation isolation test."""

from django.apps import apps
from django.db.models import Model

from kanon.accounts.scoping import OrganisationScoped, OrganisationScopedManager
from tests.accounts.scoped_model import ScopedNote
from tests.node_ids import names_a_test
from tests.scoping_registry import ISOLATION_TESTS


def scoped_models() -> list[type[Model]]:
    return [model for model in apps.get_models() if issubclass(model, OrganisationScoped)]


def missing_isolation_tests(models: list[type[Model]], registry: dict[str, str]) -> list[str]:
    """The labels of the models with no registered test, or whose registered test is absent."""
    return [
        model._meta.label
        for model in models
        if not names_a_test(registry.get(model._meta.label, ""))
    ]


def test_every_scoped_model_has_a_registered_isolation_test() -> None:
    assert missing_isolation_tests(scoped_models(), ISOLATION_TESTS) == []


def test_a_scoped_model_without_a_registered_test_is_reported() -> None:
    assert missing_isolation_tests([ScopedNote], {}) == [ScopedNote._meta.label]


def test_a_registered_test_that_does_not_exist_is_reported() -> None:
    registry = {ScopedNote._meta.label: "tests/test_scoping_coverage.py::test_not_written"}

    assert missing_isolation_tests([ScopedNote], registry) == [ScopedNote._meta.label]


def test_a_registered_test_that_exists_satisfies_the_check() -> None:
    registry = {
        ScopedNote._meta.label: (
            "tests/test_scoping_coverage.py::test_every_scoped_model_has_a_registered_isolation_test"
        )
    }

    assert missing_isolation_tests([ScopedNote], registry) == []


def test_every_scoped_models_default_manager_is_the_one_that_needs_an_organisation() -> None:
    """A model that lists another abstract base before `OrganisationScoped` loses it."""
    unguarded = [
        model._meta.label
        for model in scoped_models()
        if not isinstance(model._default_manager, OrganisationScopedManager)
    ]

    assert unguarded == []
