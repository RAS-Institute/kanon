"""The gate's autoescape check reads Python's syntax tree: each way of switching escaping
off fails it, wherever it is spelled, and keeping escaping on passes."""

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parent.parent / "scripts" / "check_autoescape.py"


def check(tmp_path: Path, source: str, name: str = "probe.py") -> int:
    """The check's exit status on a directory holding `source` at `name`."""
    probe = tmp_path / name
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text(source, encoding="utf-8")
    return subprocess.run(  # noqa: S603 -- runs the repository's own script on a probe file
        [sys.executable, str(CHECK), str(tmp_path)], capture_output=True, check=False
    ).returncode


@pytest.mark.parametrize(
    "source",
    [
        'setattr(Text, "__html__", lambda self: self.value)\n',
        'Trusted = type("Trusted", (str,), {"__html__": lambda self: self})\n',
        'Context({}, **{"autoescape": False})\n',
        "class Text:\n    def __html__(self):\n        return self.value\n",
        "Text.__html__ = render\n",
        "Context({}, autoescape=False)\n",
        "Engine(autoescape=escaping)\n",
        "engine.autoescape = False\n",
        'options["autoescape"] = False\n',
    ],
    ids=[
        "setattr",
        "type-dict",
        "unpacked-dict",
        "method",
        "assignment",
        "keyword-false",
        "keyword-variable",
        "attribute-set",
        "subscript",
    ],
)
def test_each_way_of_switching_escaping_off_fails_the_check(tmp_path: Path, source: str) -> None:
    assert check(tmp_path, source) == 1


@pytest.mark.parametrize(
    "source",
    [
        "Context({}, autoescape=True)\n",
        'TEMPLATES = [{"OPTIONS": {"autoescape": True}}]\n',
        '"""A docstring may say that __html__ and autoescape are refused."""\n',
    ],
    ids=["keyword-true", "settings-true", "docstring"],
)
def test_keeping_escaping_on_passes_the_check(tmp_path: Path, source: str) -> None:
    assert check(tmp_path, source) == 0


def test_kanon_web_safe_may_hold_html(tmp_path: Path) -> None:
    source = "class Trusted:\n    def __html__(self):\n        return self\n"

    assert check(tmp_path, source, name="kanon/web/safe.py") == 0
