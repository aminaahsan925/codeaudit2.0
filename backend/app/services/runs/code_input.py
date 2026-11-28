"""Fetch the code a run scans: a GitHub clone or a zip upload.

Scanned code is read, never run, never imported. Clones use an argument
list (never a shell) with a timeout, and zip extraction guards against
path traversal and zip bombs (same limits as PORTING-NOTES.md: max 50 MiB
total, max 2000 files).

Clones fetch the FULL history of the default branch (--single-branch, no
--depth): the history scan must see secrets left in old commits, not just
the latest checkout. A shallow clone would hide them.

git itself is isolated from the server: it runs with the scanners' minimal
env (no API keys, database URLs or session secrets), ignores the system
and global git config, gets no templates or hooks, never prompts for
credentials, and checks symlinks out as plain files, so a cloned repo can
never point a scanner at a file outside its own tree.

Temp handling: `code_workspace` hands out a temp dir that is removed in a
`finally` block, and `clone_repo` / `extract_zip` remove a partial target
they created when they fail, so nothing is left behind even on errors.

Every failure here raises `CodeInputError` with a message that is safe to
show the user: no stack traces, no git stderr, no internals.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import subprocess
import zipfile
from collections.abc import Iterator
from pathlib import Path

from app.services.scan.external import _scanner_env
from app.services.storage import remove_tree, temp_workdir

CLONE_TIMEOUT_SECONDS = 120
MAX_ZIP_BYTES = 50 * 1024 * 1024  # 50 MiB total uncompressed
MAX_ZIP_FILES = 2000
_CHUNK_BYTES = 64 * 1024

_GITHUB_URL_RE = re.compile(r"^https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$")


# git -c options for every clone: no hooks from anywhere, symlinks become
# plain files, no credential helper, no fsmonitor command.
_GIT_ISOLATION_CONFIG = (
    "core.hooksPath=" + os.devnull,
    "core.symlinks=false",
    "core.fsmonitor=false",
    "credential.helper=",
)


class CodeInputError(ValueError):
    """A code-fetch failure with a user-facing message."""


@contextlib.contextmanager
def code_workspace() -> Iterator[Path]:
    """A temp dir for one run's code, removed in `finally` even on errors."""
    with temp_workdir() as path:
        yield path


def _git_env() -> dict[str, str]:
    """The env git clone runs with: the scanners' minimal env plus isolation.

    GIT_CONFIG_NOSYSTEM and GIT_CONFIG_GLOBAL keep the server's git config
    (credential helpers, URL rewrites, hooks paths) out; GIT_TERMINAL_PROMPT
    makes a private repo fail fast instead of waiting for a password.
    Windows also needs SYSTEMROOT, or git cannot open a network socket.
    """
    env = _scanner_env()
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "",
            "GIT_LFS_SKIP_SMUDGE": "1",
        }
    )
    if os.name == "nt":
        system_root = os.environ.get("SYSTEMROOT")
        if system_root:
            env["SYSTEMROOT"] = system_root
    return env


def _git_clone_command(git: str, repo_url: str, target: Path) -> list[str]:
    command = [git]
    for option in _GIT_ISOLATION_CONFIG:
        command += ["-c", option]
    return [*command, "clone", "--single-branch", "--template=", repo_url, str(target)]


def validate_github_url(repo_url: str) -> tuple[str, str] | None:
    """Parse an https github.com URL into (owner, repo), else None.

    Only https github.com URLs are accepted: no other host, no other
    scheme, no credentials in the URL.
    """
    match = _GITHUB_URL_RE.match((repo_url or "").strip())
    if not match:
        return None
    return match.group(1), match.group(2)


def clone_repo(repo_url: str, target: Path, *, timeout: int = CLONE_TIMEOUT_SECONDS) -> None:
    """Clone a validated GitHub URL into `target` (must not exist).

    Full history of the default branch: the history scan needs old
    commits, so no --depth. --single-branch keeps other branches out.
    A failed or timed-out clone removes whatever it left in `target`.
    """
    git = shutil.which("git")
    if git is None:
        raise CodeInputError("Git is not available on this server.")
    created = not target.exists()
    try:
        try:
            proc = subprocess.run(  # noqa: S603 - arg list, URL validated to github.com
                _git_clone_command(git, repo_url, target),
                timeout=timeout,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                env=_git_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise CodeInputError(
                "Fetching the repo timed out. Check the URL and try again."
            ) from exc
        except OSError as exc:
            raise CodeInputError("Could not fetch the repo. Check the URL and try again.") from exc
        if proc.returncode != 0:
            raise CodeInputError(
                "Could not fetch the repo. Check the URL and that the repo is public."
            )
    except BaseException:
        if created:
            remove_tree(target)
        raise


def _is_symlink_member(member: zipfile.ZipInfo) -> bool:
    mode = (member.external_attr >> 16) & 0o170000
    return stat.S_ISLNK(mode)


def extract_zip(zip_path: Path, target: Path) -> None:
    """Extract a zip into `target`, guarding traversal, symlinks and bombs.

    Rejects absolute paths and ".." members, caps the total uncompressed
    size at 50 MiB and the file count at 2000. Symlink members are skipped.
    Members under .git/ are skipped too: a malicious .git can carry hooks
    and git config that execute when a scanner runs git in the extracted
    tree, so uploads never bring one along. (Cloned repos keep their full
    .git: the history scan needs it. See clone_repo.)

    On any failure the partially extracted `target` is removed (when this
    call created it), so a rejected zip leaves nothing on disk.
    """
    if not zip_path.is_file():
        raise CodeInputError("The uploaded code is no longer available.")
    created = not target.exists()
    try:
        _extract_members(zip_path, target)
    except BaseException:
        if created:
            remove_tree(target)
        raise


def _extract_members(zip_path: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    resolved_target = target.resolve()
    total_bytes = 0
    file_count = 0
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise CodeInputError("The uploaded zip file is not valid.") from exc
    with archive:
        for member in archive.infolist():
            if member.is_dir() or _is_symlink_member(member):
                continue
            name = member.filename
            # A .git member (a file or dir whose first path part is .git)
            # is dropped before any other check: hooks and config in a
            # smuggled .git must never reach the extracted tree.
            if Path(name).parts and Path(name).parts[0] == ".git":
                continue
            if name.startswith(("/", "\\")) or ".." in Path(name).parts:
                raise CodeInputError("The zip file contains unsafe paths.")
            file_count += 1
            if file_count > MAX_ZIP_FILES:
                raise CodeInputError("The uploaded zip has too many files.")
            if member.file_size > MAX_ZIP_BYTES:
                raise CodeInputError("The uploaded zip is too large.")
            dest = (target / name).resolve()
            if not dest.is_relative_to(resolved_target):
                raise CodeInputError("The zip file contains unsafe paths.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                with archive.open(member) as source, open(dest, "wb") as out:
                    while chunk := source.read(_CHUNK_BYTES):
                        total_bytes += len(chunk)
                        if total_bytes > MAX_ZIP_BYTES:
                            raise CodeInputError("The uploaded zip is too large.")
                        out.write(chunk)
            except zipfile.BadZipFile as exc:
                raise CodeInputError("The uploaded zip file is not valid.") from exc
            except OSError as exc:
                raise CodeInputError("The uploaded zip file could not be read.") from exc
