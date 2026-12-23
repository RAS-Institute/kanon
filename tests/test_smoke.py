import tomllib

import kanon
import kanon_catalogue
from tests.node_ids import REPOSITORY_ROOT


def test_kanon_version_is_the_one_pyproject_states() -> None:
    project = tomllib.loads((REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert kanon.__version__ == project["project"]["version"]


def test_catalogue_package_imports() -> None:
    assert kanon_catalogue.__name__ == "kanon_catalogue"
