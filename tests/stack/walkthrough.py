"""The acceptance story of `tests/acceptance/story.py`, told to a running stack
(scripts/stack_test.sh).

The tests in `tests/acceptance` run in Kanon's own process, on a database they empty afterwards,
so they cannot be pointed at a stack. This reaches one from outside, as people's browsers do
through the reverse proxy, whose part it takes (its headers, on the loopback port):

- `set-up` configures the embedding model, and pushes and publishes a catalogue (K2, K3);
- `story NAME` lets a new organisation get from its documents to its gap report (K1, K4 to K8),
  and remembers what it left behind in `<state>/NAME.json`;
- `verify NAME` finds all of it again, byte for byte: the check of a restored backup;
- `log-in` leaves an API token and an open session behind, `access works` finds that both work, and
  `access refused` that neither does: what a restore has to end.

Usage: python -m tests.stack.walkthrough <base URL> <state directory> <command> [NAME]
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx

from tests.acceptance.story import (
    ADMINISTRATOR,
    REVIEWER,
    Browser,
    assess_documents,
    enter_organisation,
    every,
    expect,
    publish_catalogue,
)

HOST: Final = "kanon.example.org"
PROFILES: Final = "/models/profiles/"
WAIT_SECONDS: Final = 120


@dataclass
class Stack:
    """Kanon behind a reverse proxy that ends TLS on the stack's machine."""

    base_url: str
    password: str
    embedding_model: str = "intfloat/multilingual-e5-small"

    def connect(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            headers={
                "Host": HOST,
                "Origin": f"https://{HOST}",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "192.0.2.10",
            },
            timeout=60,
        )

    def push(self, bundle: Path, token: str) -> None:
        subprocess.run(  # noqa: S603 -- the arguments are this test's own
            ["kanon", "catalogue", "push", str(bundle), "--server", self.base_url],  # noqa: S607 -- the command of the environment the test runs in
            env={**os.environ, "KANON_TOKEN": token},
            check=True,
        )

    def embed_documents(self) -> None:
        # The worker's sweep queues the embedding of new documents every five minutes.
        subprocess.run(  # noqa: S603 -- the arguments are this test's own
            [
                *("docker", "compose", "exec", "-T", "worker", "python", "manage.py"),
                *("procrastinate", "defer", "matching.sweep_embeddings", '{"timestamp": 0}'),
            ],
            check=True,
            capture_output=True,
        )

    def wait_for[T](self, what: str, look: Callable[[], T | None]) -> T:
        deadline = time.monotonic() + WAIT_SECONDS
        while (found := look()) is None:
            expect(time.monotonic() < deadline, f"waited {WAIT_SECONDS} s in vain for {what}")
            time.sleep(1)
        return found


def set_up(stack: Stack) -> None:
    administrator = Browser(stack, ADMINISTRATOR)
    (profile,) = set(every(r"/models/profiles/([0-9a-f-]{36})/", administrator.page(PROFILES)))
    administrator.post(f"{PROFILES}{profile}/test/", {})
    administrator.post(f"{PROFILES}{profile}/activate/", {})
    expect("Deactivate" in administrator.page(PROFILES), "the embed profile is not active")
    publish_catalogue(stack)


def story(stack: Stack, name: str) -> dict[str, str]:
    """A digest of each page and file one organisation leaves behind, to find again."""
    left_behind = assess_documents(stack, name)
    reviewer = Browser(stack, REVIEWER)
    enter_organisation(reviewer, name)
    return {path: digest(reviewer, path) for path in left_behind}


def digest(browser: Browser, path: str) -> str:
    """The SHA-256 of what is served there, without the CSRF tokens, which are new each time."""
    content = browser.get(path).content
    content = re.sub(rb'name="csrfmiddlewaretoken" value="[^"]*"', b"", content)
    return hashlib.sha256(content).hexdigest()


def verify(stack: Stack, name: str, remembered: Mapping[str, str]) -> None:
    reviewer = Browser(stack, REVIEWER)
    enter_organisation(reviewer, name)
    changed = [path for path, before in remembered.items() if digest(reviewer, path) != before]
    expect(remembered and not changed, f"not as before the backup: {changed}")


def log_in(stack: Stack) -> dict[str, dict[str, str]]:
    """The headers of a request with a new API token, and of one in a new session."""
    administrator = Browser(stack, ADMINISTRATOR)
    form = {"name": "Before the backup", "scopes": ["catalogue:read"]}
    page = administrator.post("/accounts/tokens/new/", form).text
    (token,) = every(r"<code>(kanon_[^<]+)</code>", page)
    return {
        "/api/v1/whoami": {"Authorization": f"Bearer {token}"},
        "/accounts/organisations/": administrator.cookies(),
    }


def verify_access(stack: Stack, remembered: Mapping[str, dict[str, str]], state: str) -> None:
    answers = {
        path: stack.connect().get(path, headers=headers).status_code
        for path, headers in remembered.items()
    }
    # The session's page sends a visitor to log in.
    expected = {"works": [200, 200], "refused": [401, 302]}[state]
    expect(list(answers.values()) == expected, f"access is not as expected, {state}: {answers}")


def main(base_url: str, state: Path, command: str, name: str = "") -> None:
    stack = Stack(base_url, os.environ["STACK_TEST_PASSWORD"])
    memory = state / f"{name}.json"
    if command == "set-up":
        set_up(stack)
    elif command == "story":
        memory.write_text(json.dumps(story(stack, name)))
    elif command == "verify":
        verify(stack, name, json.loads(memory.read_text()))
    elif command == "log-in":
        (state / "access.json").write_text(json.dumps(log_in(stack)))
    elif command == "access":
        verify_access(stack, json.loads((state / "access.json").read_text()), name)
    else:
        sys.exit(f"walkthrough: no command {command}")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:])
