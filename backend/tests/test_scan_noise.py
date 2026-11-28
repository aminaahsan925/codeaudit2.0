"""Scanner noise control: default excludes, inline markers, test-like paths.

Fake key-shaped values carry an inline `gitleaks:allow` comment so the
repo's own secret scan does not flag test data. Lines written into the
scanned temp trees are built so the marker under test is the only one.
"""

from pathlib import Path

import pytest

from app.core.config import Settings
from app.schemas.finding import Confidence, FindingEngine
from app.services.scan import DEFAULT_EXCLUDE_PATTERNS, runner
from app.services.scan.noise import NOQA_NOTE, apply_noise_rules
from app.services.scan.paths import TEST_PATH_NOTE, is_test_like_path, matches_any
from app.services.scan.rules import make_finding
from app.services.scan.runner import collect_files, run_code_scan

# Assembled at runtime so this file's own lines carry no live-looking secret.
SECRET_LINE = 'API_KEY = "' + "abcdefghijklmnop1234" + '"'
GITLEAKS_ALLOW = "# gitleaks" + ":allow"
LAUNCHAUDIT_IGNORE = "# launchaudit" + ":ignore"


@pytest.fixture(autouse=True)
def _no_real_external_tools(monkeypatch):
    monkeypatch.setattr(runner, "run_external_tools", lambda *args, **kwargs: ([], ["native"], []))


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


# --- Patterns -------------------------------------------------------------


def test_default_patterns_match_settings_default() -> None:
    settings_default = Settings.model_fields["scan_exclude_patterns"].get_default(
        call_default_factory=True
    )
    assert list(DEFAULT_EXCLUDE_PATTERNS) == list(settings_default)


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_app.py",
        "backend/tests/conftest.py",
        "test/x.py",
        "src/__tests__/a.js",
        "src/button.test.tsx",
        "src/api.spec.ts",
        "fixtures/demo/app.py",
        "backend/tests/fixtures/demo_broken/app.py",
        "demo-app/fixed/app.py",
        "examples/basic/main.py",
        "web/node_modules/pkg/index.js",
        "vendor/lib.js",
        "frontend/dist/app.js",
        "build/out.py",
    ],
)
def test_default_patterns_exclude(path: str) -> None:
    assert matches_any(path, DEFAULT_EXCLUDE_PATTERNS)


@pytest.mark.parametrize(
    "path",
    ["app.py", "src/app/main.py", "contest/app.py", "latest.py", ".env", "src/testing.py"],
)
def test_default_patterns_keep(path: str) -> None:
    assert not matches_any(path, DEFAULT_EXCLUDE_PATTERNS)


def test_matches_any_glob_semantics() -> None:
    # A bare name matches any one segment.
    assert matches_any("a/b/node_modules/x.js", ["node_modules"])
    # `*` stays inside a segment; `**` spans segments.
    assert not matches_any("src/a/b.py", ["src/*.py"])
    assert matches_any("src/a/b.py", ["src/**/*.py"])
    assert matches_any("src/b.py", ["src/**/*.py"])
    # Dotfiles keep their dot; backslashes and "./" are normalised.
    assert matches_any(".github/workflows/ci.yml", [".github/**"])
    assert not matches_any("github/workflows/ci.yml", [".github/**"])
    assert matches_any(".\\tests\\x.py", ["tests/**"])
    assert not matches_any("app.py", ["", "  "])


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/test_x.py", True),
        ("test_x.py", True),
        ("x_test.py", True),
        ("conftest.py", True),
        ("src/a.spec.ts", True),
        ("examples/app.py", True),
        ("app.py", False),
        ("src/testing.py", False),
        (None, False),
        ("", False),
    ],
)
def test_is_test_like_path(path: str | None, expected: bool) -> None:
    assert is_test_like_path(path) is expected


# --- Walker ---------------------------------------------------------------


def test_walker_skips_default_excludes(tmp_path) -> None:
    for rel in (
        "tests/test_app.py",
        "fixtures/a.py",
        "demo-app/fixed/app.py",
        "examples/x.py",
        "src/a.test.ts",
        "src/a.spec.js",
        "vendor/x.js",
    ):
        _write(tmp_path, rel, "x = 1\n")
    _write(tmp_path, "src/app.py", "x = 1\n")
    assert list(collect_files(tmp_path)) == ["src/app.py"]


def test_walker_scans_everything_with_empty_patterns(tmp_path) -> None:
    _write(tmp_path, "tests/test_app.py", "x = 1\n")
    _write(tmp_path, "app.py", "x = 1\n")
    assert sorted(collect_files(tmp_path, exclude_patterns=[])) == ["app.py", "tests/test_app.py"]


def test_walker_keeps_skip_dirs_with_empty_patterns(tmp_path) -> None:
    _write(tmp_path, "node_modules/pkg/index.js", "x = 1\n")
    _write(tmp_path, ".venv/lib/x.py", "x = 1\n")
    assert collect_files(tmp_path, exclude_patterns=[]) == {}


def test_excluded_files_do_not_count_towards_limits(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(runner, "MAX_TREE_FILES", 1)
    for i in range(5):
        _write(tmp_path, f"tests/test_{i}.py", "x = 1\n")
    _write(tmp_path, "app.py", "x = 1\n")
    assert list(collect_files(tmp_path)) == ["app.py"]


def test_custom_patterns_override_defaults(tmp_path) -> None:
    _write(tmp_path, "tests/test_app.py", "DEBUG = True\n")
    _write(tmp_path, "scripts/dev.py", "DEBUG = True\n")
    outcome = run_code_scan(tmp_path, run_external=False, exclude_patterns=["scripts/**"])
    assert [f.file for f in outcome.findings] == ["tests/test_app.py"]


# --- Inline markers -------------------------------------------------------


@pytest.mark.parametrize("marker", [GITLEAKS_ALLOW, LAUNCHAUDIT_IGNORE])
def test_skip_markers_drop_the_finding(tmp_path, marker: str) -> None:
    _write(tmp_path, "app.py", f"{SECRET_LINE}  {marker}\nDEBUG = True  {marker}\n")
    _write(tmp_path, "config.py", SECRET_LINE + "\n")
    outcome = run_code_scan(tmp_path, run_external=False)
    assert [(f.rule_id, f.file) for f in outcome.findings] == [("SECRET_GENERIC", "config.py")]


def test_marker_only_applies_to_its_own_line(tmp_path) -> None:
    _write(tmp_path, "app.py", f"# note {LAUNCHAUDIT_IGNORE[2:]}\n{SECRET_LINE}\n")
    outcome = run_code_scan(tmp_path, run_external=False)
    assert [(f.rule_id, f.start_line) for f in outcome.findings] == [("SECRET_GENERIC", 2)]


@pytest.mark.parametrize(
    "comment", ["# noqa: S105", "# noqa: S106 - fake account", "# noqa: E501,S107"]
)
def test_noqa_secret_marker_lowers_confidence(tmp_path, comment: str) -> None:
    _write(tmp_path, "app.py", f"{SECRET_LINE}  {comment}\n")
    outcome = run_code_scan(tmp_path, run_external=False)
    assert len(outcome.findings) == 1
    finding = outcome.findings[0]
    assert finding.confidence == Confidence.LOW
    assert finding.evidence.notes == f"{NOQA_NOTE}."


def test_noqa_secret_marker_does_not_lower_non_secret_findings(tmp_path) -> None:
    _write(tmp_path, "app.py", "DEBUG = True  # noqa: S105\n")
    outcome = run_code_scan(tmp_path, run_external=False)
    assert [f.confidence for f in outcome.findings] == [Confidence.HIGH]


# --- Test-like paths that are still scanned -------------------------------


def test_test_like_path_finding_is_low_confidence_with_note(tmp_path) -> None:
    _write(tmp_path, "test_settings.py", SECRET_LINE + "\n")  # not in the default excludes
    _write(tmp_path, "app.py", SECRET_LINE + "\n")
    outcome = run_code_scan(tmp_path, run_external=False)
    by_file = {f.file: f for f in outcome.findings}
    assert by_file["test_settings.py"].confidence == Confidence.LOW
    assert by_file["test_settings.py"].evidence.notes == f"{TEST_PATH_NOTE}."
    assert by_file["app.py"].confidence == Confidence.MEDIUM
    assert by_file["app.py"].evidence.notes is None


def test_included_tests_dir_is_marked_low(tmp_path) -> None:
    _write(tmp_path, "tests/test_app.py", SECRET_LINE + "\n")
    outcome = run_code_scan(tmp_path, run_external=False, exclude_patterns=[])
    assert len(outcome.findings) == 1
    assert outcome.findings[0].confidence == Confidence.LOW
    assert TEST_PATH_NOTE in (outcome.findings[0].evidence.notes or "")


# --- External tool findings -----------------------------------------------


def test_external_findings_get_the_same_rules(tmp_path, monkeypatch) -> None:
    _write(tmp_path, "main.go", f"x := 1\ny := 2 {LAUNCHAUDIT_IGNORE}\nz := 3\n")

    def _semgrep(file: str, line: int):
        return make_finding(
            rule_id="semgrep:go.lang.x",
            engine=FindingEngine.SEMGREP,
            file=file,
            start_line=line,
            snippet_text="x",
        )

    tool_findings = [
        _semgrep("main.go", 2),  # line carries launchaudit:ignore: dropped
        _semgrep("main.go", 3),  # kept
        _semgrep("tests/helper.go", 1),  # excluded path: dropped
        _semgrep("../outside.go", 1),  # outside the tree: kept, never read
    ]
    monkeypatch.setattr(
        runner,
        "run_external_tools",
        lambda *args, **kwargs: (tool_findings, ["native", "semgrep"], []),
    )
    outcome = run_code_scan(tmp_path)
    assert sorted((f.file, f.start_line) for f in outcome.findings) == [
        ("../outside.go", 1),
        ("main.go", 3),
    ]


def test_gitleaks_history_findings_skip_the_line_check() -> None:
    # Gitleaks reports history; the current line is not the leaked one.
    leak = make_finding(
        rule_id="SECRET_GIT_HISTORY",
        engine=FindingEngine.GITLEAKS,
        file="app.py",
        start_line=1,
        snippet_text="abcd****",
    )
    kept = apply_noise_rules([leak], lambda rel, line: f"x = 1  {GITLEAKS_ALLOW}")
    assert kept == [leak]


def test_test_path_note_is_appended_to_existing_notes() -> None:
    finding = make_finding(
        rule_id="CVE_DEP",
        engine=FindingEngine.OSV,
        file="examples/requirements.txt",
        start_line=1,
    )
    finding.evidence.notes = "jinja2 has a known vulnerability, CVE-2024-1234"
    kept = apply_noise_rules([finding], lambda rel, line: None)
    assert kept[0].evidence.notes == (
        f"jinja2 has a known vulnerability, CVE-2024-1234. {TEST_PATH_NOTE}."
    )
    assert kept[0].confidence == Confidence.LOW
