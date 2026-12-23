"""What the scripts of deploy/ do when a command they run fails, with a stub in place of `docker`.
`scripts/stack_test.sh` runs them against a real stack."""

import os
import re
import subprocess
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone

from tests.node_ids import REPOSITORY_ROOT

DEPLOY = REPOSITORY_ROOT / "deploy"
CRON_LINE = re.compile(r"^\d+ \d+ \* \* \* root (.+)$", re.MULTILINE)
WORKER_CHECK = "the worker runs jobs"
RUNNING = "ps --status running"
RESTART = "up --detach --wait"
# Kanon looks for a database named `kanon`, and does not start when there is none.
HIDE_DATABASE = "ALTER DATABASE kanon RENAME TO kanon_restoring"
SHOW_DATABASE = "ALTER DATABASE kanon_restoring RENAME TO kanon"

type Run = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    """Runs a shell command with the stub first on its path, and what it prints as one text."""
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "docker").symlink_to(REPOSITORY_ROOT / "tests" / "deploy" / "stub_docker.sh")
    # The model's files are taken to be there and right, so nothing is downloaded.
    (commands / "sha256sum").write_text("#!/bin/sh\nexit 0\n")
    (commands / "sha256sum").chmod(0o755)

    def command(line: str, fails: str = "") -> subprocess.CompletedProcess[str]:
        path = f"{commands}:{os.environ['PATH']}"
        return subprocess.run(  # noqa: S603 -- the command is the test's own
            ["/bin/sh", "-c", line],
            env={"PATH": path, "STUB_FAILS": fails, "STUB_LOG": str(tmp_path / "docker.log")},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

    return command


def make_backup(backups: Path, days_old: int) -> Path:
    backup = backups / f"kanon-{days_old}-days-old"
    backup.mkdir(parents=True)
    then = (timezone.now() - timedelta(days=days_old)).timestamp()
    os.utime(backup, (then, then))
    return backup


def make_restorable_backup(directory: Path) -> Path:
    backup = directory / "kanon-backup"
    backup.mkdir()
    for name in ("database.dump", "media.tar", "SHA256SUMS"):
        (backup / name).touch()
    return backup


def nightly_command(backups: Path) -> str:
    """Whatever the runbook has cron run, on this checkout and this directory."""
    lines = CRON_LINE.findall((DEPLOY / "RUNBOOK.md").read_text(encoding="utf-8"))
    assert lines
    return (
        "\n".join(lines)
        .replace("/opt/kanon/deploy", str(DEPLOY))
        .replace("/var/backups/kanon", str(backups))
        .replace("/var/log/kanon-backup.log", str(backups.parent / "backup.log"))
    )


def test_a_backup_that_cannot_tell_what_runs_fails_and_leaves_nothing(
    run: Run, tmp_path: Path
) -> None:
    ended = run(f"{DEPLOY}/backup.sh {tmp_path}/backups", fails=RUNNING)

    assert ended.returncode != 0
    assert "The backup FAILED" in ended.stdout
    assert "Backed up" not in ended.stdout
    assert [left.name for left in (tmp_path / "backups").iterdir()] == [".lock"]


def test_a_backup_after_which_kanon_does_not_start_is_kept_and_says_so(
    run: Run, tmp_path: Path
) -> None:
    ended = run(f"{DEPLOY}/backup.sh {tmp_path}/backups", fails=RESTART)

    [backup] = (tmp_path / "backups").glob("kanon-*")
    assert ended.returncode != 0
    assert f"Backed up to {backup}" in ended.stdout
    assert "Kanon did not start again" in ended.stdout
    assert "FAILED" not in ended.stdout
    assert (backup / "SHA256SUMS").exists()


def test_the_nightly_command_deletes_no_backup_while_backups_fail(run: Run, tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    old = {make_backup(backups, days) for days in (16, 18, 20)}

    run(nightly_command(backups), fails="pg_dump")

    assert set(backups.glob("kanon-*")) == old


def test_the_nightly_command_deletes_old_backups_after_a_new_one(run: Run, tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    make_backup(backups, 16)
    recent = make_backup(backups, 13)

    ended = run(nightly_command(backups))

    left = set(backups.glob("kanon-*"))
    assert ended.returncode == 0
    assert recent in left
    assert len(left) == 2
    assert all((backup / "database.dump").exists() for backup in left - {recent})


def test_a_restore_gives_kanon_its_database_only_after_ending_all_access(
    run: Run, tmp_path: Path
) -> None:
    backup = make_restorable_backup(tmp_path)

    ended = run(f"{DEPLOY}/restore.sh {backup}")

    ran = (tmp_path / "docker.log").read_text()
    assert ended.returncode == 0
    assert (
        ran.index(HIDE_DATABASE)
        < ran.index("pg_restore")
        < ran.index("endaccess")
        < ran.index(SHOW_DATABASE)
    )


@pytest.mark.parametrize("step", ["pg_restore", "endaccess"])
def test_a_restore_that_cannot_end_all_access_fails_and_leaves_kanon_without_a_database(
    run: Run, tmp_path: Path, step: str
) -> None:
    backup = make_restorable_backup(tmp_path)

    ended = run(f"{DEPLOY}/restore.sh {backup}", fails=step)

    ran = (tmp_path / "docker.log").read_text()
    assert ended.returncode != 0
    assert "Restored" not in ended.stdout
    assert ("The restore FAILED" in ended.stdout) == (step == "endaccess")
    assert HIDE_DATABASE in ran
    assert SHOW_DATABASE not in ran


def test_the_check_takes_a_finished_job_for_a_worker_that_runs(run: Run) -> None:
    assert f"ok      {WORKER_CHECK}" in run(f"{DEPLOY}/check.sh").stdout


@pytest.mark.parametrize("question", ["max(id)", "count(*)"])
def test_the_check_does_not_take_a_failed_question_for_a_finished_job(
    run: Run, question: str
) -> None:
    printed = run(f"{DEPLOY}/check.sh", fails=question).stdout

    assert f"FAILED  {WORKER_CHECK}" in printed


def test_the_check_shows_why_the_job_could_not_be_queued(run: Run) -> None:
    printed = run(f"{DEPLOY}/check.sh", fails="procrastinate defer").stdout

    assert f"stub: refused\nFAILED  {WORKER_CHECK}" in printed


def test_fetching_the_model_opens_no_file_that_is_not_the_models(run: Run, tmp_path: Path) -> None:
    directory = tmp_path / "deploy"
    directory.mkdir(mode=0o700)
    secrets = directory / ".env"
    secrets.touch(mode=0o600)

    ended = run(f"{DEPLOY}/fetch-model.sh {directory}")

    assert ended.returncode != 0
    assert "./.env" in ended.stdout
    assert (directory.stat().st_mode & 0o777, secrets.stat().st_mode & 0o777) == (0o700, 0o600)


def test_the_fetched_model_is_readable_by_the_user_of_its_container(
    run: Run, tmp_path: Path
) -> None:
    directory = tmp_path / "model"
    weights = directory / "onnx"
    weights.mkdir(parents=True)
    weights.chmod(0o700)
    (weights / "model.onnx").touch(mode=0o600)
    # What a download that was cut off leaves behind does not stop the next one.
    (directory / "tokenizer.json.partial").touch()

    ended = run(f"{DEPLOY}/fetch-model.sh {directory}")

    assert "The model is complete" in ended.stdout
    assert weights.stat().st_mode & 0o777 == 0o755
    assert (weights / "model.onnx").stat().st_mode & 0o777 == 0o644
