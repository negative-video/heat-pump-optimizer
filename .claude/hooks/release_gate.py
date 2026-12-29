"""Decide what a shell command does with git, and run the checks that go with it.

Called by pre-commit-gate.sh with the tool call as JSON on stdin. A commit runs
tools/validate.py. Making a tag runs the release lock, validate.py, the test
suite, the history replay and the comparison with the released version. Everything happens in the checkout the command
works in, which can be another worktree, and a tag is refused where the checks
could not vouch for it.

Exit status: 0 go ahead, 2 blocked.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

# The hook's own time limit in .claude/settings.json is longer: running into
# that one would let the command through.
TIME_LIMIT_S = 780

GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
TAG_OPTIONS_WITH_VALUE = {"-m", "--message", "-F", "--file", "-u", "--local-user", "--cleanup"}
# Any of these makes `git tag` list, check or delete instead of create.
TAG_NOT_CREATING = {
    "-l", "--list", "-d", "--delete", "-v", "--verify", "--contains", "--no-contains",
    "--merged", "--no-merged", "--points-at",
}  # fmt: skip
SEPARATORS = set(";&|()\n")
SHELLS = {"bash", "sh", "zsh"}


def _simple_commands(command: str) -> list[list[str]]:
    # What a heredoc feeds to a program is text, not commands.
    command = re.sub(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?\n\s*\2(?=\n|$|\))", r"\3", command, flags=re.S)
    command = re.sub(r"(?m)^\s*#.*$", "", command).replace("\\\n", " ")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    commands: list[list[str]] = [[]]
    for token in lexer:
        if token and set(token) <= SEPARATORS:
            commands.append([])
        else:
            commands[-1].append(token)
    return [c for c in commands if c]


def git_actions(command: str, cwd: Path) -> list[tuple[str, Path, str]]:
    """``(what, where, target)`` for each commit and new tag in a shell command.

    ``what`` is ``commit`` or ``tag``; ``target`` is what the tag names.
    """
    actions: list[tuple[str, Path, str]] = []
    try:
        commands = _simple_commands(command)
    except ValueError:
        # Not readable as shell: any mention counts.
        for what in ("commit", "tag"):
            if re.search(rf"\bgit\b[^\n;&|]*\b{what}\b", command):
                actions.append((what, cwd, "HEAD"))
        return actions
    for words in commands:
        while words and (
            re.fullmatch(r"\w+=.*", words[0], re.S)
            or words[0] in ("env", "command", "sudo", "time", "then", "do", "else", "if", "!", "{")
        ):
            words = words[1:]
        if not words:
            continue
        name = os.path.basename(words[0])
        if name == "cd" and len(words) > 1:
            cwd = (cwd / os.path.expanduser(words[-1])).resolve()
        elif name in SHELLS and any(re.fullmatch(r"-\w*c", w) for w in words[1:]):
            actions += git_actions(words[-1], cwd)
        elif name == "eval":
            actions += git_actions(" ".join(words[1:]), cwd)
        elif name == "git":
            actions += _git_action(words[1:], cwd)
    return actions


def _git_action(words: list[str], cwd: Path) -> list[tuple[str, Path, str]]:
    where = cwd
    while words and words[0].startswith("-"):
        if words[0] == "-C" and len(words) > 1:
            where = (where / os.path.expanduser(words[1])).resolve()
        words = words[2:] if words[0] in GIT_OPTIONS_WITH_VALUE else words[1:]
    if not words:
        return []
    if words[0] == "commit":
        return [("commit", where, "HEAD")]
    if words[0] != "tag":
        return []
    names: list[str] = []
    rest = iter(words[1:])
    for word in rest:
        if word.split("=")[0] in TAG_NOT_CREATING or re.fullmatch(r"-n\d*", word):
            return []
        if word in TAG_OPTIONS_WITH_VALUE or re.fullmatch(r"-[asf]+[mF]", word):
            next(rest, None)
        elif not word.startswith("-"):
            names.append(word)
    return [("tag", where, names[1] if len(names) > 1 else "HEAD")] if names else []


def _output(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True).stdout.strip()


def test_python(candidates: list[str] | None = None) -> str | None:
    """A python3 that has pytest. The first on PATH may be a tool's own (PlatformIO, a virtualenv) without it."""
    if candidates is None:
        candidates = [
            sys.executable,
            *(os.path.join(d, "python3") for d in os.environ.get("PATH", "").split(os.pathsep)),
        ]
    for python in dict.fromkeys(candidates):
        if os.access(python, os.X_OK):
            found = subprocess.run([python, "-c", "import pytest"], capture_output=True, cwd="/")
            if found.returncode == 0:
                return python
    return None


class Gate:
    def __init__(self) -> None:
        self.deadline = time.monotonic() + TIME_LIMIT_S
        self.python = sys.executable

    def run(self, what: str, where: Path, *args: str) -> bool:
        print(f"Release gate: {what}...", file=sys.stderr, flush=True)
        try:
            left = max(1.0, self.deadline - time.monotonic())
            done = subprocess.run([self.python, *args], cwd=where, stdout=sys.stderr, timeout=left)
        except subprocess.TimeoutExpired:
            print(f"Blocked: {what} ran out of time.", file=sys.stderr)
            return False
        if done.returncode:
            print(f"Blocked: {what} failed, see above.", file=sys.stderr)
        return done.returncode == 0

    def commit(self, root: Path) -> bool:
        return self.run("structural checks", root, "tools/validate.py")

    def tag(self, root: Path, target: str) -> bool:
        if _output(root, "rev-parse", f"{target}^{{commit}}") != _output(root, "rev-parse", "HEAD"):
            return self.refuse("the tag is for another commit than the one checked out, which is the one tested here")
        if _output(root, "status", "--porcelain", "--untracked-files=no"):
            return self.refuse("there are changes that are not committed, so the tests would not be of the tagged code")
        python = test_python()
        if python is None:
            return self.refuse("no python3 on this computer has pytest, so the tests cannot run")
        self.python = python
        if not self.run("GitHub's checks on this commit", root, "tools/release_lock.py", "--repo", str(root)):
            return False
        if not self.run("structural checks", root, "tools/validate.py"):
            return False
        if not self.run("test suite", root, "-m", "pytest", "tests/", "-x", "-q", "--tb=short"):
            return False
        # The replay is a local tool with local credentials. Another worktree
        # borrows the main checkout's, pointed at the code being tagged.
        main = Path(_output(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent
        replay = main / "tools" / "replay_check.py"
        if replay.exists() and (main / "tools" / ".env").exists():
            if not self.run("replay of real history", main, str(replay), "--repo", str(root)):
                return False
        else:
            print("Release gate: no history replay on this computer, skipped.", file=sys.stderr)
        # Physical is not the same as better: it also has to predict no worse.
        if not any((main / "docs" / "internal").glob("Beestat*.csv")):
            print("Release gate: no thermostat history on this computer, no comparison.", file=sys.stderr)
            return True
        history = str(main / "docs" / "internal")
        return self.run(
            "comparison with the released version", root, "tools/backtest.py", "--repo", str(root), "--history", history
        )

    @staticmethod
    def refuse(why: str) -> bool:
        print(f"Blocked: {why}.", file=sys.stderr)
        return False


def main() -> int:
    call = json.load(sys.stdin)
    command = (call.get("tool_input") or {}).get("command") or ""
    cwd = Path(call.get("cwd") or os.getcwd())
    # Only this repository's checkouts are gated, worktrees included.
    ours = _output(Path(__file__).parent, "rev-parse", "--path-format=absolute", "--git-common-dir")
    actions = []
    for what, where, target in git_actions(command, cwd):
        where = where if where.is_dir() else cwd
        if _output(where, "rev-parse", "--path-format=absolute", "--git-common-dir") == ours:
            actions.append((what, Path(_output(where, "rev-parse", "--show-toplevel")), target))
    if not actions:
        return 0
    kinds = {what for what, _, _ in actions}
    gate = Gate()
    if kinds == {"commit", "tag"}:
        gate.refuse("commit first, push it to a branch and let GitHub check it, then make the tag on its own")
        return 2
    for what, root, target in actions:
        if not (gate.commit(root) if what == "commit" else gate.tag(root, target)):
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
