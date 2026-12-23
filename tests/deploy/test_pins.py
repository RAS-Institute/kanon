"""What the files that start Kanon's containers say about each other's programs."""

import re
from typing import Any

import yaml

from tests.node_ids import REPOSITORY_ROOT

COMMIT = re.compile(r"\b[0-9a-f]{40}\b")


def text_of(path: str) -> str:
    return (REPOSITORY_ROOT / path).read_text(encoding="utf-8")


def service(path: str, name: str) -> dict[str, Any]:
    found: dict[str, Any] = yaml.safe_load(text_of(path))["services"][name]
    return found


def test_development_and_production_run_the_same_model_on_the_same_image() -> None:
    development = service("docker-compose.dev.yml", "inference")
    production = service("deploy/docker-compose.yml", "inference")

    [command] = development["command"]
    commits = COMMIT.findall(command)
    assert "@sha256:" in production["image"]
    assert development["image"] == production["image"]
    assert len(commits) == 1
    assert commits == COMMIT.findall(text_of("deploy/fetch-model.sh"))


def test_web_has_the_time_gunicorn_takes_to_finish_its_requests() -> None:
    web = service("deploy/docker-compose.yml", "web")

    [timeout] = re.findall(r"--graceful-timeout (\d+)", " ".join(web["command"]))
    assert int(web["stop_grace_period"].removesuffix("s")) > int(timeout)
