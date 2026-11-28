"""Run artifact storage: paths under artifact_dir/<run_id>/, safe serving, cleanup."""

from __future__ import annotations

import stat
from uuid import uuid4

import pytest

from app.services import storage


@pytest.fixture
def settings(settings_factory, tmp_path):
    return settings_factory(artifact_dir=tmp_path / "artifacts")


def test_run_dir_is_under_artifact_dir_and_created_on_demand(settings) -> None:
    run_id = uuid4()
    path = storage.run_artifact_dir(settings, run_id)
    assert path == settings.artifact_dir / str(run_id)
    assert not path.exists()
    assert storage.run_artifact_dir(settings, str(run_id), create=True).is_dir()


@pytest.mark.parametrize("bad", ["../etc", "not-a-uuid", "", "..", "a/b"])
def test_run_id_must_be_a_uuid(settings, bad: str) -> None:
    with pytest.raises(ValueError):
        storage.run_artifact_dir(settings, bad)


def test_save_and_find_upload_zip(settings) -> None:
    run_id = uuid4()
    assert storage.find_upload_zip(settings, run_id) is None
    path = storage.save_upload_zip(settings, run_id, b"PK zip bytes")
    assert path == settings.artifact_dir / str(run_id) / storage.UPLOAD_ZIP_NAME
    assert path.read_bytes() == b"PK zip bytes"
    assert storage.find_upload_zip(settings, run_id) == path
    # No temp file is left beside the upload.
    assert [p.name for p in path.parent.iterdir()] == [storage.UPLOAD_ZIP_NAME]


def test_find_upload_zip_bad_run_id_is_none(settings) -> None:
    assert storage.find_upload_zip(settings, "../../etc") is None


def test_copy_upload_zip_for_rerun(settings) -> None:
    source, target = uuid4(), uuid4()
    assert storage.copy_upload_zip(settings, source, target) is None
    assert not storage.run_artifact_dir(settings, target).exists()
    storage.save_upload_zip(settings, source, b"code")
    copied = storage.copy_upload_zip(settings, source, target)
    assert copied == storage.upload_zip_path(settings, target)
    assert copied is not None and copied.read_bytes() == b"code"


def test_screenshot_path_validates_name(settings) -> None:
    run_id = uuid4()
    path = storage.screenshot_path(settings, run_id, "step-01-signup.png", create=True)
    assert path.parent.is_dir()
    assert path.name == "step-01-signup.png"
    for bad in ("upload.zip", "../step-01-signup.png", "step-1-x.png", "step-01-x.PNG", ""):
        with pytest.raises(storage.InvalidArtifactNameError):
            storage.screenshot_path(settings, run_id, bad)


def test_resolve_screenshot(settings) -> None:
    run_id = uuid4()
    name = "step-04-checkout.png"
    # Missing: detectable as None, so the router can answer artifact_missing.
    assert storage.resolve_screenshot(settings, run_id, name) is None
    path = storage.screenshot_path(settings, run_id, name, create=True)
    path.write_bytes(b"\x89PNG")
    assert storage.resolve_screenshot(settings, run_id, name) == path.resolve()


def test_resolve_screenshot_never_serves_other_files(settings) -> None:
    run_id = uuid4()
    storage.save_upload_zip(settings, run_id, b"source code with secrets")
    for name in ("upload.zip", "../upload.zip", "..", ".", "step-01-signup.png/../upload.zip"):
        assert storage.resolve_screenshot(settings, run_id, name) is None
    assert storage.resolve_screenshot(settings, "../x", "step-01-signup.png") is None


def test_artifact_missing_constants() -> None:
    assert storage.ARTIFACT_MISSING_CODE == "artifact_missing"
    assert storage.ARTIFACT_MISSING_MESSAGE == "This screenshot is no longer available."
    assert storage.is_screenshot_name("step-02-login.png")
    assert not storage.is_screenshot_name("upload.zip")


def test_remove_tree_handles_read_only_files(tmp_path) -> None:
    tree = tmp_path / "clone" / ".git" / "objects" / "pack"
    tree.mkdir(parents=True)
    pack = tree / "pack-1.pack"
    pack.write_bytes(b"pack")
    pack.chmod(stat.S_IREAD)
    assert storage.remove_tree(tmp_path / "clone") is True
    assert not (tmp_path / "clone").exists()


def test_remove_tree_missing_none_and_file(tmp_path) -> None:
    assert storage.remove_tree(None) is True
    assert storage.remove_tree(tmp_path / "nope") is True
    single = tmp_path / "one.txt"
    single.write_text("x", encoding="utf-8")
    assert storage.remove_tree(single) is True
    assert not single.exists()


def test_temp_workdir_removed_on_success_and_error() -> None:
    with storage.temp_workdir() as ok_dir:
        (ok_dir / "f").write_text("x", encoding="utf-8")
    assert not ok_dir.exists()
    with pytest.raises(RuntimeError), storage.temp_workdir() as err_dir:
        raise RuntimeError("boom")
    assert not err_dir.exists()


def test_delete_run_artifacts(settings) -> None:
    run_id = uuid4()
    storage.save_upload_zip(settings, run_id, b"x")
    assert storage.delete_run_artifacts(settings, run_id) is True
    assert not storage.run_artifact_dir(settings, run_id).exists()
    assert storage.delete_run_artifacts(settings, "not-a-uuid") is True
