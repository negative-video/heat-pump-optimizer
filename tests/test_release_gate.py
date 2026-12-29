"""The commit and tag gate, and the release lock."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load("release_gate", REPO / ".claude" / "hooks" / "release_gate.py")
lock = _load("release_lock", REPO / "tools" / "release_lock.py")

HERE = Path("/repo")


class TestReadingCommands:
    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            ("git commit -m 'x'", [("commit", HERE, "HEAD")]),
            ("git add . && git commit -q -m x && git push", [("commit", HERE, "HEAD")]),
            ("git tag v1.0.0", [("tag", HERE, "HEAD")]),
            ("git tag -a v1.0.0 -m 'v1.0.0'", [("tag", HERE, "HEAD")]),
            ("git tag -am 'a message' v1.0.0 abc123", [("tag", HERE, "abc123")]),
            ("git -C /other tag v1.0.0", [("tag", Path("/other"), "HEAD")]),
            ("cd /other && git tag v1.0.0", [("tag", Path("/other"), "HEAD")]),
            ("GIT_EDITOR=true git -c user.name=x commit", [("commit", HERE, "HEAD")]),
            ("bash -c 'git tag v1.0.0'", [("tag", HERE, "HEAD")]),
            ("git status\ngit tag v1.0.0", [("tag", HERE, "HEAD")]),
            ("if true; then git tag v1.0.0; fi", [("tag", HERE, "HEAD")]),
            # Both in one command used to skip the tests: the commit was seen and the tag was not.
            ("git commit -m x && git tag v1", [("commit", HERE, "HEAD"), ("tag", HERE, "HEAD")]),
        ],
    )
    def test_seen(self, command, expected):
        assert gate.git_actions(command, HERE) == expected

    @pytest.mark.parametrize(
        "command",
        [
            "git tag",
            "git tag -l 'v*' | tail -5",
            "git tag --list",
            "git tag -n3",
            "git tag --contains abc123",
            "git tag -d v1.0.0",
            # Text about tags is not a tag. This one used to run the whole gate.
            "grep -rn 'git tag' .claude",
            "echo 'run git commit later'",
            "git log --oneline # git commit",
            "cat > notes.md <<'EOF'\ngit tag v1.0.0\nEOF",
        ],
    )
    def test_left_alone(self, command):
        assert gate.git_actions(command, HERE) == []

    def test_a_command_it_cannot_read_counts(self):
        assert gate.git_actions("git tag v1 -m 'oops", HERE) == [("tag", HERE, "HEAD")]

    def test_message_text_does_not_hide_the_commit(self):
        command = "git commit -m \"$(cat <<'EOF'\nAbout git tag\nEOF\n)\""
        assert ("commit", HERE, "HEAD") in gate.git_actions(command, HERE)


class TestPython:
    """On the owner's Mac the first python3 belongs to PlatformIO and has no pytest."""

    def _python(self, folder, code):
        folder.mkdir()
        path = folder / "python3"
        path.write_text(f"#!/bin/sh\nexit {code}\n")
        path.chmod(0o755)
        return str(path)

    def test_one_without_pytest_is_passed_over(self, tmp_path):
        without, has = self._python(tmp_path / "a", 1), self._python(tmp_path / "b", 0)
        assert gate.test_python([without, str(tmp_path / "missing"), has]) == has

    def test_none_has_it(self, tmp_path):
        assert gate.test_python([self._python(tmp_path / "a", 1)]) is None


class TestHook:
    def _run(self, command: str) -> subprocess.CompletedProcess:
        call = json.dumps({"tool_input": {"command": command}, "cwd": str(REPO)})
        return subprocess.run(
            [sys.executable, str(REPO / ".claude" / "hooks" / "release_gate.py")],
            input=call,
            capture_output=True,
            text=True,
        )

    def test_commit_and_tag_together_is_refused(self):
        done = self._run("git commit -m x && git tag v9.9.9")
        assert done.returncode == 2
        assert "on its own" in done.stderr

    def test_ordinary_commands_pass_without_running_anything(self):
        done = self._run("git status && grep -rn 'git tag' docs")
        assert (done.returncode, done.stderr) == (0, "")


def _runs(**changes) -> list[dict]:
    out = []
    for name in lock.REQUIRED:
        run = {
            "name": name,
            "status": "completed",
            "conclusion": "success",
            "started_at": "2026-12-29T10:00:00Z",
            "app": {"slug": "github-actions"},
        }
        change = changes.get(name.replace("-", "_"), {})
        if change is not None:
            out.append({**run, **change})
    return out


class TestLock:
    def test_all_passed(self):
        assert lock.verdict(_runs()) == ({}, False)

    def test_nothing_has_run(self):
        problems, pending = lock.verdict([])
        assert set(problems) == set(lock.REQUIRED)
        assert pending

    def test_one_failed(self):
        problems, pending = lock.verdict(_runs(validate_hacs={"conclusion": "failure"}))
        assert problems == {"validate-hacs": "ended in failure"}
        assert not pending  # waiting would not help

    @pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "neutral", "timed_out", None])
    def test_only_a_pass_is_a_pass(self, conclusion):
        assert lock.verdict(_runs(lint={"conclusion": conclusion}))[0]

    def test_still_running(self):
        problems, pending = lock.verdict(_runs(lint={"status": "in_progress", "conclusion": None}))
        assert problems == {"lint": "is still running"}
        assert pending

    def test_one_missing(self):
        assert lock.verdict(_runs(validate_hacs=None))[0] == {"validate-hacs": "has not run on this commit"}

    def test_a_rerun_counts_by_its_latest(self):
        earlier = {"started_at": "2026-12-29T09:00:00Z", "conclusion": "failure"}
        runs = _runs() + _runs(lint=earlier)
        assert lock.verdict(runs) == ({}, False)
        later = {"started_at": "2026-12-29T11:00:00Z", "conclusion": "failure"}
        assert lock.verdict(_runs() + _runs(lint=later))[0] == {"lint": "ended in failure"}

    def test_another_app_cannot_stand_in(self):
        assert lock.verdict(_runs(lint={"app": {"slug": "someone-else"}}))[0]

    def test_not_reaching_github_refuses(self, monkeypatch):
        def offline(_sha):
            raise OSError("offline")

        monkeypatch.setattr(lock, "commit_of", lambda ref, repo: "a" * 40)
        monkeypatch.setattr(lock, "fetch_runs", offline)
        assert lock.check("HEAD", REPO) == 1

    def test_every_workflow_job_is_required(self):
        """A job added to the workflows but not here would not hold a release back."""
        jobs = set()
        for workflow in (REPO / ".github" / "workflows").glob("*.yml"):
            text = workflow.read_text()
            section = text.split("\njobs:\n", 1)[1]
            for match in re.finditer(r"(?m)^  ([\w-]+):\n((?:    .*\n|\n)*)", section):
                versions = re.search(r"(?:python-version|time-zone): \[(.*)\]", match[2])
                if versions:
                    jobs |= {f"{match[1]} ({v})" for v in re.findall(r'"([^"]+)"', versions[1])}
                else:
                    jobs.add(match[1])
        assert jobs == set(lock.REQUIRED)
