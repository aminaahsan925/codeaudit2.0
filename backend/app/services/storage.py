"""Run artifact storage: uploads, screenshots and temp work dirs.

Everything a run keeps lives under `settings.artifact_dir/<run_id>/`:

- `upload.zip`: the uploaded code, kept so a zip run can be re-run. It
  holds the user's full source and is NEVER served over HTTP.
- `step-NN-<name>.png`: journey screenshots, the only files that may be
  served (see `resolve_screenshot`).

In production `artifact_dir` is a mounted volume (Azure Files at
/app/artifacts, see docs/deployment-azure.md), so uploads and screenshots
survive restarts and new revisions. Directories are created on demand,
never up front, and every path is built from a parsed run UUID plus a
fixed or validated file name, so nothing user-supplied can escape the
run's directory.

A missing artifact is a normal condition (an old run, a wiped volume), not
an error: the lookup helpers return None and the router answers with
`ARTIFACT_MISSING_CODE` / `ARTIFACT_MISSING_MESSAGE` as a friendly 404.

Temp dirs for clones and extracted zips come from `temp_workdir`, which
removes them in a `finally` block, even when the scan fails.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final
from uuid import UUID

from app.core.config import Settings

logger = logging.getLogger(__name__)

UPLOAD_ZIP_NAME: Final = "upload.zip"
# Journey screenshot names: step-01-signup.png .. step-04-checkout.png.
SCREENSHOT_NAME_RE: Final = re.compile(r"step-\d{2}-[a-z0-9-]+\.png")
TEMP_PREFIX: Final = "launchaudit-run-"

# For the artifact route: a screenshot that was recorded but is gone.
ARTIFACT_MISSING_CODE: Final = "artifact_missing"
ARTIFACT_MISSING_MESSAGE: Final = "This screenshot is no longer available."


class InvalidArtifactNameError(ValueError):
    """An artifact name that is not an allowed screenshot name."""


def _run_key(run_id: UUID | str) -> str:
    """The canonical directory name for a run. Raises ValueError if not a UUID."""
    return str(run_id if isinstance(run_id, UUID) else UUID(str(run_id)))


def ensure_dir(path: Path) -> Path:
    """Create `path` (and parents) if missing; return it."""
    path.mkdir(parents=True, exist_ok=True)
    return path


def run_artifact_dir(settings: Settings, run_id: UUID | str, *, create: bool = False) -> Path:
    """`artifact_dir/<run_id>/`, created when `create` is True."""
    path = Path(settings.artifact_dir) / _run_key(run_id)
    return ensure_dir(path) if create else path


def upload_zip_path(settings: Settings, run_id: UUID | str, *, create: bool = False) -> Path:
    """Where a run's uploaded zip lives (the run dir is created if `create`)."""
    return run_artifact_dir(settings, run_id, create=create) / UPLOAD_ZIP_NAME


def find_upload_zip(settings: Settings, run_id: UUID | str) -> Path | None:
    """The stored upload zip for a run, or None if it is missing."""
    try:
        path = upload_zip_path(settings, run_id)
    except ValueError:
        return None
    return path if path.is_file() else None


def save_upload_zip(settings: Settings, run_id: UUID | str, data: bytes) -> Path:
    """Store an uploaded zip as the run's upload.zip and return its path.

    Written to a temp file in the run dir first and then renamed, so a
    crash mid-write never leaves a truncated upload.zip behind. The temp
    file is removed on any failure.
    """
    target = upload_zip_path(settings, run_id, create=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        tmp_path.replace(target)
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
    return target


def copy_upload_zip(
    settings: Settings, source_run_id: UUID | str, target_run_id: UUID | str
) -> Path | None:
    """Copy one run's upload.zip to another run (reruns).

    Returns the new path, or None when the source upload is missing. A
    failed copy removes the partial target before re-raising.
    """
    source = find_upload_zip(settings, source_run_id)
    if source is None:
        return None
    target = upload_zip_path(settings, target_run_id, create=True)
    try:
        shutil.copyfile(source, target)
    except BaseException:
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        raise
    return target


def is_screenshot_name(name: str) -> bool:
    """Whether `name` is an allowed screenshot file name (no paths)."""
    return bool(name) and SCREENSHOT_NAME_RE.fullmatch(name) is not None


def screenshot_file(run_dir: Path, name: str, *, create: bool = True) -> Path:
    """Path for screenshot `name` inside `run_dir` (created on demand).

    Raises InvalidArtifactNameError for a name that is not a screenshot
    name, so a journey can never write anything else into the run dir.
    """
    if not is_screenshot_name(name):
        raise InvalidArtifactNameError("Not a screenshot name.")
    if create:
        ensure_dir(run_dir)
    return run_dir / name


def screenshot_path(
    settings: Settings, run_id: UUID | str, name: str, *, create: bool = False
) -> Path:
    """Where screenshot `name` of a run lives. Raises on a bad name or run id."""
    return screenshot_file(run_artifact_dir(settings, run_id), name, create=create)


def resolve_screenshot(settings: Settings, run_id: UUID | str, name: str) -> Path | None:
    """The screenshot file to serve, or None if it may not or cannot be served.

    None covers: a name that is not a screenshot name (so upload.zip and
    anything else in the run dir is never served), a path that resolves
    outside the run dir, and a file that does not exist (any more). Use
    `is_screenshot_name` first to tell a bad name from a missing file.
    """
    if not is_screenshot_name(name):
        return None
    try:
        run_dir = run_artifact_dir(settings, run_id)
        path = (run_dir / name).resolve()
        if not path.is_relative_to(run_dir.resolve()):
            return None
        return path if path.is_file() else None
    except (OSError, ValueError):
        return None


def _make_writable_and_retry(func: Callable[[str], object], path: str, _exc: BaseException) -> None:
    """rmtree callback: clear the read-only bit (git objects on Windows), retry."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)


def remove_tree(path: Path | str | None) -> bool:
    """Delete a dir tree (or a single file); never raises.

    Read-only files (git pack files are read-only, which breaks a plain
    rmtree on Windows) are made writable and retried. Returns True when
    nothing is left at `path`.
    """
    if path is None:
        return True
    target = Path(path)
    try:
        if target.is_symlink() or target.is_file():
            target.unlink(missing_ok=True)
        elif target.exists():
            shutil.rmtree(target, onexc=_make_writable_and_retry)
    except OSError:
        logger.warning("Could not remove temp path %s.", target.name)
    gone = not target.exists() and not target.is_symlink()
    if not gone:
        logger.warning("Temp path %s was not fully removed.", target.name)
    return gone


@contextlib.contextmanager
def temp_workdir(prefix: str = TEMP_PREFIX) -> Iterator[Path]:
    """A fresh temp dir, removed in `finally` however the block exits."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        remove_tree(path)


def delete_run_artifacts(settings: Settings, run_id: UUID | str) -> bool:
    """Remove everything stored for a run. True when nothing is left."""
    try:
        return remove_tree(run_artifact_dir(settings, run_id))
    except ValueError:
        return True
