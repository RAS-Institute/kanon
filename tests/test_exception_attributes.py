"""The gate's check that an exception class stores no attribute that nothing reads, run on
a small repository written for each test."""

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parent.parent / "scripts" / "check_exception_attributes.py"

PYPROJECT = """
[tool.mypy]
strict = true
files = ["src", "tests"]
mypy_path = "src"
explicit_package_bases = true
"""

ERRORS = """
class RegionError(Exception):
    def __init__(self, region: str) -> None:
        super().__init__(region)
        self.region = region


class RemoteRegionError(RegionError):
    pass
"""

# `region` is also read on an object that is no exception, which a match by name would take for
# a read of the error's.
PROVIDER = """
class Provider:
    region = "eu"


def region_of(provider: Provider) -> str:
    return provider.region
"""


def check(
    tmp_path: Path, *, code: str = "", test: str = "", other_errors: str = ""
) -> subprocess.CompletedProcess[str]:
    """The check, run on a repository holding `errors`, `provider`, and what is given."""
    files = {
        "pyproject.toml": PYPROJECT,
        "src/errors.py": ERRORS,
        "src/other_errors.py": other_errors,
        "src/provider.py": PROVIDER,
        "src/reader.py": code,
        "tests/test_reader.py": test,
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return subprocess.run(  # noqa: S603 -- runs the repository's own script on a probe directory
        [sys.executable, str(CHECK), str(tmp_path)], capture_output=True, text=True, check=False
    )


def test_an_attribute_read_only_on_unrelated_objects_is_refused(tmp_path: Path) -> None:
    checked = check(tmp_path)

    assert checked.returncode == 1
    assert checked.stdout == "src/errors.py:5: RegionError.region\n"


READ_BY_CODE = """
from errors import RegionError, RemoteRegionError

def region(act: object) -> str:
    try:
        raise {raised}("eu")
    except {raised} as error:
        return error.region
"""

READ_BY_A_TEST = """
import pytest
from errors import RegionError

def test_region() -> None:
    with pytest.raises(RegionError) as refusal:
        raise RegionError("eu")
    assert refusal.value.region == "eu"
"""


@pytest.mark.parametrize("raised", ["RegionError", "RemoteRegionError"])
def test_an_attribute_that_code_reads_is_accepted(tmp_path: Path, raised: str) -> None:
    checked = check(tmp_path, code=READ_BY_CODE.format(raised=raised))

    assert (checked.returncode, checked.stdout) == (0, "")


def test_an_attribute_that_a_test_reads_is_accepted(tmp_path: Path) -> None:
    checked = check(tmp_path, test=READ_BY_A_TEST)

    assert (checked.returncode, checked.stdout) == (0, "")


def test_code_that_mypy_cannot_read_fails_the_check_rather_than_reporting_every_attribute(
    tmp_path: Path,
) -> None:
    checked = check(tmp_path, code="def broken(:\n")

    assert checked.returncode == 1
    assert checked.stdout == ""
    assert "syntax" in checked.stderr.lower()


UNRELATED_NAMESAKE = """
class RegionError(Exception):
    def __init__(self, region: str) -> None:
        self.region = region
"""

EXTENDING_NAMESAKE = """
import errors

class RegionError(errors.RegionError):
    pass
"""

INHERITING_NAMESAKE = """
import errors

class RemoteRegionError(errors.RegionError):
    pass
"""


@pytest.mark.parametrize(
    ("other_errors", "name"),
    [
        (UNRELATED_NAMESAKE, "RegionError"),
        (EXTENDING_NAMESAKE, "RegionError"),
        (INHERITING_NAMESAKE, "RemoteRegionError"),
    ],
)
def test_exception_classes_of_one_name_that_have_an_attribute_are_refused(
    tmp_path: Path, other_errors: str, name: str
) -> None:
    """The test reads `errors.RegionError.region`, which must not count for the other class."""
    checked = check(tmp_path, test=READ_BY_A_TEST, other_errors=other_errors)

    assert (checked.returncode, checked.stdout) == (1, "")
    assert f"told apart: {name}. " in checked.stderr


NAMESAKES_WITHOUT_ATTRIBUTES = """
class RefusedError(Exception):
    pass

class Outer:
    class RefusedError(RefusedError):
        pass
"""


def test_exception_classes_of_one_name_without_attributes_are_accepted(tmp_path: Path) -> None:
    checked = check(tmp_path, test=READ_BY_A_TEST, other_errors=NAMESAKES_WITHOUT_ATTRIBUTES)

    assert (checked.returncode, checked.stdout) == (0, "")
