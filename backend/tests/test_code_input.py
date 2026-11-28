"""Code input: .git stripping, git isolation and temp cleanup.

Zip uploads: .git/ members are stripped on extraction.

A malicious .git can carry hooks and git config that execute when a
scanner runs git in the extracted tree, so extract_zip drops every
member under .git/ and keeps the rest intact. Cloned repos keep their
full .git: the history scan needs it (see test_git_history_scan.py).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from app.services.runs import code_input
from app.services.runs.code_input import (
    CodeInputError,
    clone_repo,
    code_workspace,
    extract_zip,
)


def _zip_with_git(tmp_path: Path) -> Path:
    zip_path = tmp_path / "upload.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        # A smuggled .git: hooks, config, objects, plus a bare .git file
        # (a gitdir pointer) at the top level.
        archive.writestr(".git/hooks/post-checkout", "#!/bin/sh\nid\n")
        archive.writestr(".git/config", "[core]\n\thooksPath = /tmp/evil\n")
        archive.writestr(".git/objects/aa/bb", "object bytes")
        archive.writestr(".git", "gitdir: /elsewhere\n")
        archive.writestr("app.py", 'print("hello")\n')
    return zip_path


def test_extract_zip_strips_git_dir(tmp_path) -> None:
    """No .git/ member survives extraction; normal files are intact."""
    target = tmp_path / "tree"
    extract_zip(_zip_with_git(tmp_path), target)
    assert not (target / ".git").exists()
    assert (target / "app.py").read_text(encoding="utf-8") == 'print("hello")\n'


# --- temp cleanup and partial-target removal ------------------------------


def test_extract_zip_unsafe_path_removes_partial_target(tmp_path) -> None:
    """A rejected zip leaves nothing behind, even files extracted before."""
    zip_path = tmp_path / "upload.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("ok.py", "x = 1\n")
        archive.writestr("../escape.py", "x = 2\n")
    target = tmp_path / "tree"
    with pytest.raises(CodeInputError, match="unsafe paths"):
        extract_zip(zip_path, target)
    assert not target.exists()
    assert not (tmp_path / "escape.py").exists()


def test_extract_zip_too_many_files_removes_target(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(code_input, "MAX_ZIP_FILES", 2)
    zip_path = tmp_path / "upload.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        for index in range(3):
            archive.writestr(f"f{index}.py", "x = 1\n")
    target = tmp_path / "tree"
    with pytest.raises(CodeInputError, match="too many files"):
        extract_zip(zip_path, target)
    assert not target.exists()


def test_extract_zip_bad_zip_removes_target(tmp_path) -> None:
    zip_path = tmp_path / "upload.zip"
    zip_path.write_bytes(b"not a zip")
    target = tmp_path / "tree"
    with pytest.raises(CodeInputError, match="not valid"):
        extract_zip(zip_path, target)
    assert not target.exists()


def test_extract_zip_missing_upload_is_friendly(tmp_path) -> None:
    with pytest.raises(CodeInputError, match="no longer available"):
        extract_zip(tmp_path / "missing.zip", tmp_path / "tree")


def test_code_workspace_is_removed_even_on_error() -> None:
    seen: list[Path] = []
    with pytest.raises(RuntimeError), code_workspace() as workdir:
        seen.append(workdir)
        (workdir / "repo" / ".git").mkdir(parents=True)
        readonly = workdir / "repo" / ".git" / "pack.idx"
        readonly.write_bytes(b"pack")
        readonly.chmod(stat.S_IREAD)  # git pack files are read-only
        raise RuntimeError("scan failed")
    assert seen
    assert not seen[0].exists()


# --- clone isolation --------------------------------------------------------


def _capture_clone(monkeypatch, *, returncode: int = 0, side_effect=None) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def _fake_run(command: list[str], **kwargs):
        seen["cmd"] = command
        seen["kwargs"] = kwargs
        # Simulate git leaving a partial clone behind.
        Path(command[-1]).mkdir(parents=True, exist_ok=True)
        (Path(command[-1]) / "partial").write_text("x", encoding="utf-8")
        if side_effect is not None:
            raise side_effect
        return subprocess.CompletedProcess(args=command, returncode=returncode, stdout="")

    monkeypatch.setattr("app.services.runs.code_input.subprocess.run", _fake_run)
    monkeypatch.setattr("app.services.runs.code_input.shutil.which", lambda name: "/usr/bin/git")
    return seen


def test_clone_runs_git_isolated(monkeypatch, tmp_path) -> None:
    """git gets an arg list, a timeout, no shell, no hooks, no server config."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pw@db/app")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("SESSION_SECRET", "fake-session-secret-for-test-only-0000")
    seen = _capture_clone(monkeypatch)
    clone_repo("https://github.com/example/demo.git", tmp_path / "demo", timeout=7)

    cmd = seen["cmd"]
    kwargs = seen["kwargs"]
    assert cmd[0] == "/usr/bin/git"
    assert "clone" in cmd and "--single-branch" in cmd and "--depth" not in cmd
    assert "--template=" in cmd
    configs = {cmd[i + 1] for i, part in enumerate(cmd) if part == "-c"}
    assert "core.symlinks=false" in configs
    assert f"core.hooksPath={os.devnull}" in configs
    assert "credential.helper=" in configs
    assert kwargs["timeout"] == 7
    assert kwargs.get("shell", False) is False

    env = kwargs["env"]
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    for leaked in ("DATABASE_URL", "GEMINI_API_KEY", "SESSION_SECRET"):
        assert leaked not in env
    allowed = {
        "PATH",
        "HOME",
        "SYSTEMROOT",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_TERMINAL_PROMPT",
        "GIT_ASKPASS",
        "GIT_LFS_SKIP_SMUDGE",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "GIT_CONFIG_VALUE_0",
        "GIT_CONFIG_KEY_1",
        "GIT_CONFIG_VALUE_1",
        "GIT_CONFIG_KEY_2",
        "GIT_CONFIG_VALUE_2",
        "GIT_CONFIG_KEY_3",
        "GIT_CONFIG_VALUE_3",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    }
    assert set(env) <= allowed


def test_failed_clone_removes_partial_target(monkeypatch, tmp_path) -> None:
    _capture_clone(monkeypatch, returncode=128)
    target = tmp_path / "demo"
    with pytest.raises(CodeInputError, match="public"):
        clone_repo("https://github.com/example/demo.git", target)
    assert not target.exists()


def test_timed_out_clone_removes_partial_target(monkeypatch, tmp_path) -> None:
    _capture_clone(monkeypatch, side_effect=subprocess.TimeoutExpired(cmd="git", timeout=1))
    target = tmp_path / "demo"
    with pytest.raises(CodeInputError, match="timed out"):
        clone_repo("https://github.com/example/demo.git", target)
    assert not target.exists()


def test_clone_without_git_is_friendly(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.runs.code_input.shutil.which", lambda name: None)
    with pytest.raises(CodeInputError, match="Git is not available"):
        clone_repo("https://github.com/example/demo.git", tmp_path / "demo")


def test_real_clone_has_no_hooks(tmp_path) -> None:
    """A real local clone: works with the isolated env, installs no hooks."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    origin = tmp_path / "origin"
    origin.mkdir()
    base = [git, "-c", "user.email=t@launchaudit.local", "-c", "user.name=T"]
    subprocess.run([*base, "init", "-q"], cwd=origin, check=True, timeout=30)  # noqa: S603
    (origin / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([*base, "add", "app.py"], cwd=origin, check=True, timeout=30)  # noqa: S603
    subprocess.run([*base, "commit", "-qm", "init"], cwd=origin, check=True, timeout=30)  # noqa: S603
    clone = tmp_path / "clone"
    clone_repo(str(origin), clone)
    assert (clone / "app.py").is_file()
    hooks = clone / ".git" / "hooks"
    assert not hooks.exists() or not any(hooks.iterdir())
