"""The import contracts of `pyproject.toml` refuse what they say they refuse, for the apps there
are and for one added later: each test plants modules in a copy of `src` and runs
import-linter there."""

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APPS = sorted(path.parent.name for path in (ROOT / "src" / "kanon").glob("*/__init__.py"))


def lint_with(tmp_path: Path, planted: dict[str, str]) -> str:
    """What import-linter reports with each planted module (path under `src/kanon`, source)
    added; empty when it keeps every contract."""
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src", source, ignore=shutil.ignore_patterns("__pycache__"))
    for name, content in planted.items():
        module = source / "kanon" / name
        module.parent.mkdir(exist_ok=True)
        module.write_text(content, encoding="utf-8")
    linted = subprocess.run(  # noqa: S603 -- runs import-linter on a copy of the repository
        [Path(sys.executable).with_name("lint-imports"), "--no-cache"],
        cwd=tmp_path,
        env=os.environ | {"PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=False,
    )
    return "" if linted.returncode == 0 else linted.stdout


def test_the_contracts_are_kept_with_nothing_planted(tmp_path: Path) -> None:
    assert lint_with(tmp_path, {}) == ""


@pytest.mark.parametrize("app", [app for app in APPS if app != "cli"])
def test_the_cli_may_import_no_server_app(tmp_path: Path, app: str) -> None:
    report = lint_with(tmp_path, {"cli/config.py": f"import kanon.{app}\n"})

    assert f"kanon.cli is not allowed to import kanon.{app}" in report


def test_an_app_added_later_is_refused_to_the_cli_and_until_the_app_table_places_it(
    tmp_path: Path,
) -> None:
    planted = {"later/__init__.py": "", "cli/config.py": "import kanon.later\n"}

    report = lint_with(tmp_path, planted)

    assert "kanon.cli is not allowed to import kanon.later" in report
    assert "Kanon apps import only the apps below them in the app table BROKEN" in report


@pytest.mark.parametrize("app", [app for app in APPS if app not in {"ai", "cli"}])
def test_httpx_is_refused_to_every_app_but_ai_and_the_cli(tmp_path: Path, app: str) -> None:
    report = lint_with(tmp_path, {f"{app}/errors.py": "import httpx\n"})

    assert f"kanon.{app}.errors -> httpx" in report


@pytest.mark.parametrize("app", APPS)
def test_a_module_the_layers_do_not_place_is_refused(tmp_path: Path, app: str) -> None:
    report = lint_with(tmp_path, {f"{app}/unplaced.py": ""})

    assert f"kanon.{app}.unplaced" in report


def test_every_app_has_an_exhaustive_layers_contract() -> None:
    """The one list a new app must join by hand; this fails until it does."""
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    layered = {
        container
        for contract in settings["tool"]["importlinter"]["contracts"]
        if contract["type"] == "layers" and contract.get("exhaustive")
        for container in contract["containers"]
    }

    assert {f"kanon.{app}" for app in APPS} - layered == set()
