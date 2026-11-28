"""Tests for the external scanners (semgrep, gitleaks, osv, pip-audit).

All subprocess calls are mocked: no real tool runs here. Fake key-shaped
values carry an inline `gitleaks:allow` comment.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.schemas.finding import FindingEngine, Severity
from app.services.scan import external
from app.services.scan.external import run_external_tools
from app.services.scan.rules import make_finding


def _completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout)


class _FakeRun:
    """Dispatch fake subprocess results by binary name."""

    def __init__(self, outputs: dict[str, object]):
        self.outputs = outputs
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **kwargs):
        self.commands.append(command)
        name = Path(command[0]).name
        result = self.outputs[name]
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def fake_tools(monkeypatch):
    """Install fake find_tool + subprocess.run. Returns the _FakeRun."""

    def _install(outputs: dict[str, object], installed: set[str]):
        fake_run = _FakeRun(outputs)
        monkeypatch.setattr(external.subprocess, "run", fake_run)
        monkeypatch.setattr(
            external,
            "find_tool",
            lambda name, tools_dir=None: f"/fake/{name}" if name in installed else None,
        )
        return fake_run

    return _install


def _native_finding(file: str, line: int):
    return make_finding(
        rule_id="SECRET_GENERIC",
        engine=FindingEngine.NATIVE,
        file=file,
        start_line=line,
        snippet_text="x",
    )


def _semgrep_result(tree: Path, check_id: str, severity: str, line: int) -> dict:
    return {
        "check_id": check_id,
        "path": str(tree / "app.py"),
        "start": {"line": line},
        "extra": {
            "severity": severity,
            "message": f"Rule {check_id} fired",
            "lines": "some code here",
        },
    }


def test_semgrep_maps_severities_and_dedupes(tmp_path, fake_tools) -> None:
    (tmp_path / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    results = [
        _semgrep_result(tmp_path, "python.lang.security.audit.x", "ERROR", 10),
        _semgrep_result(tmp_path, "python.lang.security.audit.y", "WARNING", 20),
        _semgrep_result(tmp_path, "python.django.security.x", "ERROR", 30),
        _semgrep_result(tmp_path, "python.lang.security.audit.z", "INFO", 40),
    ]
    fake_tools(
        {"semgrep": _completed(json.dumps({"results": results}))},
        installed={"semgrep"},
    )
    findings, tools_used, _skipped = run_external_tools(tmp_path, [_native_finding("app.py", 10)])
    by_rule = {f.rule_id: f for f in findings}
    # Line 10 already has a native finding: dropped.
    assert "semgrep:python.lang.security.audit.x" not in by_rule
    # Django rule on a FastAPI app: dropped.
    assert "semgrep:python.django.security.x" not in by_rule
    # WARNING -> Medium, INFO -> Low.
    assert by_rule["semgrep:python.lang.security.audit.y"].severity == Severity.MEDIUM
    assert by_rule["semgrep:python.lang.security.audit.z"].severity == Severity.LOW
    assert by_rule["semgrep:python.lang.security.audit.y"].engine == FindingEngine.SEMGREP
    assert by_rule["semgrep:python.lang.security.audit.y"].start_line == 20
    assert "semgrep" in tools_used


def test_semgrep_timeout_is_skipped_not_fatal(tmp_path, fake_tools) -> None:
    fake_tools(
        {"semgrep": subprocess.TimeoutExpired(cmd=["semgrep"], timeout=120)},
        installed={"semgrep"},
    )
    findings, tools_used, skipped = run_external_tools(tmp_path, [])
    assert findings == []
    assert tools_used == ["native"]
    assert {s.tool: s.reason for s in skipped}["semgrep"] == "semgrep timed out"


def test_tools_not_installed_are_skipped(tmp_path, fake_tools) -> None:
    fake_tools({}, installed=set())
    findings, tools_used, skipped = run_external_tools(tmp_path, [])
    assert findings == []
    assert tools_used == ["native"]
    reasons = {s.tool: s.reason for s in skipped}
    assert reasons["semgrep"] == "semgrep is not installed"
    assert reasons["gitleaks"] == "gitleaks is not installed"
    assert reasons["osv-scanner"] == "osv-scanner is not installed"
    assert reasons["pip-audit"] == "pip-audit is not installed"


def test_semgrep_bad_json_is_skipped(tmp_path, fake_tools) -> None:
    fake_tools({"semgrep": _completed("not json at all")}, installed={"semgrep"})
    _, _, skipped = run_external_tools(tmp_path, [])
    reasons = {s.tool: s.reason for s in skipped}
    assert reasons["semgrep"] == "semgrep returned output that could not be read"


def test_gitleaks_finds_secret_in_history(tmp_path, fake_tools) -> None:
    (tmp_path / ".git").mkdir()
    leaks = [
        {
            "File": "app.py",
            "StartLine": 5,
            "RuleID": "generic-api-key",
            "Secret": "sk_live_abcdefgh12345678",  # gitleaks:allow
        },
        {
            # A bare secret with no known prefix must be masked too.
            "File": "config.py",
            "StartLine": 2,
            "RuleID": "generic-api-key",
            "Secret": "abcdefghijklmnop1234",  # gitleaks:allow
        },
    ]
    fake_tools(
        {"gitleaks": _completed(json.dumps(leaks), returncode=1)},
        installed={"gitleaks"},
    )
    findings, tools_used, _ = run_external_tools(tmp_path, [])
    assert len(findings) == 2
    finding = findings[0]
    assert finding.rule_id == "SECRET_GIT_HISTORY"
    assert finding.severity == Severity.CRITICAL
    assert finding.engine == FindingEngine.GITLEAKS
    assert finding.file == "app.py"
    assert finding.start_line == 5
    assert finding.snippet == "sk_l****"
    assert findings[1].snippet == "abcd****"
    assert "gitleaks" in tools_used


def test_gitleaks_skipped_without_git_dir(tmp_path, fake_tools) -> None:
    fake_tools({}, installed={"gitleaks"})
    _, _, skipped = run_external_tools(tmp_path, [])
    reasons = {s.tool: s.reason for s in skipped}
    assert reasons["gitleaks"] == "no .git directory in the upload"


def _osv_payload(tmp_path: Path) -> dict:
    return {
        "results": [
            {
                "source": {"path": str(tmp_path / "requirements.txt")},
                "packages": [
                    {
                        "package": {"name": "jinja2", "version": "3.1.5"},
                        "vulnerabilities": [
                            {
                                "id": "CVE-2024-1234",
                                "summary": "Example vuln",
                                "affected": [{"ranges": [{"events": [{"fixed": "3.1.6"}]}]}],
                            }
                        ],
                    },
                    {
                        # Transitive dep, not listed in requirements.txt.
                        "package": {"name": "markupsafe", "version": "2.0.1"},
                        "vulnerabilities": [{"id": "CVE-2024-9999"}],
                    },
                ],
            }
        ]
    }


def test_osv_scanner_maps_cve(tmp_path, fake_tools) -> None:
    (tmp_path / "requirements.txt").write_text("jinja2==3.1.5\nfastapi==0.115.6\n")
    fake_tools(
        {"osv-scanner": _completed(json.dumps(_osv_payload(tmp_path)), returncode=1)},
        installed={"osv-scanner"},
    )
    findings, tools_used, _ = run_external_tools(tmp_path, [])
    assert len(findings) == 1
    finding = findings[0]
    assert finding.rule_id == "CVE_DEP"
    assert finding.severity == Severity.MEDIUM
    assert finding.engine == FindingEngine.OSV
    assert finding.file == "requirements.txt"
    assert finding.start_line == 1
    assert finding.evidence.package is not None
    assert finding.evidence.package.name == "jinja2"
    assert finding.evidence.package.version == "3.1.5"
    assert finding.evidence.package.advisory == "CVE-2024-1234"
    assert finding.fix_guidance is not None
    assert "Fixed in 3.1.6." in finding.fix_guidance
    assert "osv-scanner" in tools_used


def test_pip_audit_fallback_when_osv_missing(tmp_path, fake_tools) -> None:
    (tmp_path / "requirements.txt").write_text("jinja2==3.1.5\n")
    payload = {
        "dependencies": [
            {
                "name": "jinja2",
                "version": "3.1.5",
                "vulns": [
                    {
                        "id": "CVE-2024-1234",
                        "fix_versions": ["3.1.6"],
                        "description": "Example vuln",
                    }
                ],
            }
        ]
    }
    fake_tools(
        {"pip-audit": _completed(json.dumps(payload), returncode=1)},
        installed={"pip-audit"},
    )
    findings, tools_used, skipped = run_external_tools(tmp_path, [])
    assert len(findings) == 1
    assert findings[0].rule_id == "CVE_DEP"
    assert findings[0].start_line == 1
    assert "pip-audit" in tools_used
    reasons = {s.tool: s.reason for s in skipped}
    assert reasons["osv-scanner"] == "osv-scanner is not installed"


def test_pip_audit_runs_with_no_deps_and_disable_pip(tmp_path, fake_tools) -> None:
    (tmp_path / "requirements.txt").write_text("jinja2==3.1.5\n")
    fake_run = fake_tools(
        {"pip-audit": _completed(json.dumps({"dependencies": []}))},
        installed={"pip-audit"},
    )
    run_external_tools(tmp_path, [])
    commands = [c for c in fake_run.commands if Path(c[0]).name == "pip-audit"]
    assert len(commands) == 1
    # pip-audit must never install or resolve the scanned project's packages.
    assert "--no-deps" in commands[0]
    assert "--disable-pip" in commands[0]


def test_cve_tools_skipped_without_manifests(tmp_path, fake_tools) -> None:
    fake_tools({}, installed={"osv-scanner", "pip-audit"})
    _, _, skipped = run_external_tools(tmp_path, [])
    reasons = {s.tool: s.reason for s in skipped}
    assert reasons["osv-scanner"].startswith("no supported lockfile found")
    assert reasons["pip-audit"] == "no requirements.txt found"


def test_scanners_run_with_minimal_env(tmp_path, monkeypatch) -> None:
    """Every scanner subprocess gets only the allowlisted env.

    A marker var set in the server env must not reach the child, and the
    HOME handed to the child is the shared scanner dir: it exists while
    the child runs and stays afterwards (scanner caches live there), it
    is the same dir for every scanner call, and it is not the server's
    real home. Proxy vars pass through only with credentials stripped.
    """
    seen_envs: list[dict[str, str]] = []
    homes_existed: list[bool] = []

    def _capture(command: list[str], **kwargs):
        env = kwargs["env"]
        seen_envs.append(env)
        homes_existed.append(Path(env["HOME"]).is_dir())
        return _completed(json.dumps({"results": []}))

    monkeypatch.setattr(external.subprocess, "run", _capture)
    monkeypatch.setattr(external, "find_tool", lambda name, tools_dir=None: f"/fake/{name}")
    monkeypatch.setenv("LAUNCHAUDIT_MARKER_SECRET", "do-not-leak")
    run_external_tools(tmp_path, [])
    assert seen_envs, "expected at least one scanner subprocess call"
    homes = {env["HOME"] for env in seen_envs}
    assert len(homes) == 1, "all scanner calls share one HOME"
    home = Path(seen_envs[0]["HOME"])
    assert home.is_dir(), "the scanner HOME persists after the scan"
    assert home != Path.home(), "the scanner HOME is not the server home"
    allowed = (
        {"PATH", "HOME"}
        | set(external._PROXY_VARS)
        | set(external._NO_PROXY_VARS)
        | external.git_isolated_env_names()
    )
    for env in seen_envs:
        assert set(env) <= allowed
        assert "PATH" in env and "HOME" in env
        assert "LAUNCHAUDIT_MARKER_SECRET" not in env
        for name in external._PROXY_VARS:
            if name in env:
                assert "@" not in env[name], "proxy credentials must be stripped"
    assert all(homes_existed)


def _assert_git_isolated(env: dict[str, str]) -> None:
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ASKPASS"] == ""
    assert env["GIT_LFS_SKIP_SMUDGE"] == "1"
    count = int(env["GIT_CONFIG_COUNT"])
    config = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(count)}
    assert config == {
        "core.hooksPath": os.devnull,
        "core.symlinks": "false",
        "core.fsmonitor": "false",
        "credential.helper": "",
    }


def test_gitleaks_runs_with_git_isolation_env(tmp_path, monkeypatch) -> None:
    """gitleaks runs `git log` in the clone: it gets the same git isolation
    as git clone (no system/global config, no prompts, no hooks)."""
    (tmp_path / ".git").mkdir()
    seen: dict[str, dict[str, str]] = {}

    def _capture(command: list[str], **kwargs):
        seen[Path(command[0]).name] = kwargs["env"]
        return _completed("[]" if Path(command[0]).name == "gitleaks" else '{"results": []}')

    monkeypatch.setattr(external.subprocess, "run", _capture)
    monkeypatch.setattr(external, "find_tool", lambda name, tools_dir=None: f"/fake/{name}")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/home/server/.gitconfig")
    monkeypatch.setenv("GIT_DIR", "/srv/other-repo/.git")
    run_external_tools(tmp_path, [])

    assert "gitleaks" in seen and "semgrep" in seen
    for env in seen.values():
        _assert_git_isolated(env)
        assert "GIT_DIR" not in env, "server git vars never reach a scanner"


def test_git_isolated_env_is_shared_with_git_clone() -> None:
    """One helper builds the env for git clone and for scanners."""
    from app.services.runs import code_input

    assert code_input.git_isolated_env is external.git_isolated_env
    env = external.git_isolated_env()
    _assert_git_isolated(env)
    assert set(env) <= (
        {"PATH", "HOME"}
        | set(external._PROXY_VARS)
        | set(external._NO_PROXY_VARS)
        | external.git_isolated_env_names()
    )


def test_git_isolated_env_overrides_repo_config_for_real_git(tmp_path) -> None:
    """Real git reads the GIT_CONFIG_COUNT entries above repo-local config."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    env = external.git_isolated_env()
    subprocess.run([git, "init", "-q", str(tmp_path)], env=env, check=True, timeout=30)  # noqa: S603
    subprocess.run(  # noqa: S603
        [git, "-C", str(tmp_path), "config", "core.hooksPath", str(tmp_path / "evil-hooks")],
        env=env,
        check=True,
        timeout=30,
    )
    shown = subprocess.run(  # noqa: S603
        [git, "-C", str(tmp_path), "config", "--show-origin", "core.hooksPath"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert shown.stdout.split() == ["command", "line:", os.devnull]


def test_strip_proxy_auth() -> None:
    """Proxy URLs lose their userinfo; the host and port survive."""
    strip = external._strip_proxy_auth
    assert strip("http://user:secret@proxy.example.com:3128") == "http://proxy.example.com:3128"
    assert strip("http://proxy.example.com:8080") == "http://proxy.example.com:8080"
    assert strip("proxy.example.com:3128") == "http://proxy.example.com:3128"
    assert strip("http://user:secret@[fd00::1]:3128") == "http://[fd00::1]:3128"
    assert strip("http://") is None
    assert strip("") is None


# Vars a child runtime adds to its own environment when they are missing.
# Git for Windows' `env.exe` (MSYS2 runtime) sets TERM itself even when the
# parent passes no TERM at all; it is not inherited from our env.
_RUNTIME_INJECTED_VARS = {"TERM"} if sys.platform == "win32" else set()


def test_run_passes_minimal_env_to_real_subprocess(monkeypatch) -> None:
    """The real _run path: a child process sees only the allowlisted env.

    Uses the `env` binary, which prints exactly the environment it was
    given (a Python child would add LC_CTYPE itself via locale coercion).
    The env handed to subprocess.run is checked strictly against the
    allowlist; the child's printout may also contain vars its own runtime
    injects (TERM under MSYS2 on Windows), and nothing else.
    """
    env_bin = shutil.which("env")
    if env_bin is None:
        pytest.skip("env binary is not available")
    monkeypatch.setenv("LAUNCHAUDIT_MARKER_SECRET", "do-not-leak")
    monkeypatch.setenv("TERM", "launchaudit-parent-term")
    passed_envs: list[dict[str, str]] = []
    real_run = subprocess.run

    def _spy(command, **kwargs):
        passed_envs.append(dict(kwargs["env"]))
        return real_run(command, **kwargs)

    monkeypatch.setattr(external.subprocess, "run", _spy)
    code, out, _err, timed_out = external._run([env_bin], timeout=30)
    assert not timed_out
    assert code == 0
    allowed = (
        {"PATH", "HOME"}
        | set(external._PROXY_VARS)
        | set(external._NO_PROXY_VARS)
        | external.git_isolated_env_names()
    )
    assert len(passed_envs) == 1
    assert set(passed_envs[0]) <= allowed, "our env builder passes only allowlisted vars"
    child_env = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    assert set(child_env) <= allowed | _RUNTIME_INJECTED_VARS
    # A runtime-injected TERM is the runtime's own default, never the
    # parent's value leaking through.
    assert child_env.get("TERM") != "launchaudit-parent-term"
    assert "PATH" in child_env and "HOME" in child_env
    assert "LAUNCHAUDIT_MARKER_SECRET" not in child_env
    for name in external._PROXY_VARS:
        if name in child_env:
            assert "@" not in child_env[name], "proxy credentials must be stripped"


# --- osv-scanner v2 invocation and output handling ------------------------


def _osv_commands(fake_run: _FakeRun) -> list[list[str]]:
    return [c for c in fake_run.commands if Path(c[0]).name == "osv-scanner"]


def test_osv_scanner_uses_v2_scan_source_with_lockfiles(tmp_path, fake_tools) -> None:
    (tmp_path / "requirements.txt").write_text("jinja2==3.1.5\n")
    (tmp_path / "package-lock.json").write_text("{}\n")
    (tmp_path / "package.json").write_text("{}\n")
    fake_run = fake_tools(
        {"osv-scanner": _completed(json.dumps({"results": []}))},
        installed={"osv-scanner"},
    )
    _, tools_used, _ = run_external_tools(tmp_path, [])
    commands = _osv_commands(fake_run)
    assert commands == [
        [
            "/fake/osv-scanner",
            "scan",
            "source",
            "--format",
            "json",
            "-L",
            str(tmp_path / "requirements.txt"),
            "-L",
            str(tmp_path / "package-lock.json"),
        ]
    ]
    # package.json is a manifest, not a lockfile: never passed to -L.
    assert str(tmp_path / "package.json") not in commands[0]
    assert "osv-scanner" in tools_used


def test_osv_npm_lockfile_findings_point_at_package_json(tmp_path, fake_tools) -> None:
    (tmp_path / "package-lock.json").write_text("{}\n")
    (tmp_path / "package.json").write_text(
        '{\n  "dependencies": {\n    "lodash": "4.17.20"\n  }\n}\n'
    )
    payload = {
        "results": [
            {
                "source": {"path": str(tmp_path / "package-lock.json"), "type": "lockfile"},
                "packages": [
                    {
                        "package": {"name": "lodash", "version": "4.17.20", "ecosystem": "npm"},
                        "vulnerabilities": [{"id": "GHSA-aaaa-bbbb-cccc"}],
                    }
                ],
            }
        ]
    }
    fake_tools(
        {"osv-scanner": _completed(json.dumps(payload), returncode=1)},
        installed={"osv-scanner"},
    )
    findings, _, _ = run_external_tools(tmp_path, [])
    assert [(f.rule_id, f.file, f.start_line) for f in findings] == [("CVE_DEP", "package.json", 3)]


@pytest.mark.parametrize(
    ("stdout", "returncode", "reason"),
    [
        ("", 0, "osv-scanner returned no output"),
        ("   \n", 1, "osv-scanner returned no output"),
        ("not json", 0, "osv-scanner returned output that could not be read"),
        ("[]", 0, "osv-scanner returned output in an unexpected format"),
        ('{"errors": []}', 0, "osv-scanner returned output in an unexpected format"),
        (
            '{"results": []}',
            1,
            "osv-scanner reported vulnerabilities but returned no results",
        ),
        ("", 127, "osv-scanner failed with exit code 127"),
        ("", 128, "osv-scanner failed with exit code 128"),
    ],
)
def test_osv_bad_output_is_skipped_not_used(
    tmp_path, fake_tools, stdout: str, returncode: int, reason: str
) -> None:
    (tmp_path / "requirements.txt").write_text("jinja2==3.1.5\n")
    fake_tools(
        {
            "osv-scanner": _completed(stdout, returncode=returncode),
            "pip-audit": _completed(json.dumps({"dependencies": []})),
        },
        installed={"osv-scanner", "pip-audit"},
    )
    _, tools_used, skipped = run_external_tools(tmp_path, [])
    reasons = {s.tool: s.reason for s in skipped}
    assert reasons["osv-scanner"].startswith(reason)
    assert "osv-scanner" not in tools_used
    # The pip-audit fallback runs instead.
    assert "pip-audit" in tools_used


def test_osv_failure_reason_includes_masked_stderr(tmp_path, fake_tools) -> None:
    (tmp_path / "requirements.txt").write_text("jinja2==3.1.5\n")
    leaked = "sk_live_" + "abcdefgh12345678"
    fake_tools(
        {
            "osv-scanner": subprocess.CompletedProcess(
                args=[], returncode=127, stdout="", stderr=f"unknown flag --bogus {leaked}"
            )
        },
        installed={"osv-scanner"},
    )
    _, _, skipped = run_external_tools(tmp_path, [])
    reason = {s.tool: s.reason for s in skipped}["osv-scanner"]
    assert reason.startswith("osv-scanner failed with exit code 127: unknown flag --bogus")
    assert leaked not in reason


def test_osv_lockfile_symlink_is_ignored(tmp_path, fake_tools) -> None:
    real = tmp_path / "elsewhere.txt"
    real.write_text("jinja2==3.1.5\n")
    try:
        (tmp_path / "requirements.txt").symlink_to(real)
    except OSError as exc:
        if sys.platform != "win32":
            raise
        pytest.skip(f"cannot create symlinks here: {exc}")
    fake_tools({}, installed={"osv-scanner"})
    _, _, skipped = run_external_tools(tmp_path, [])
    assert {s.tool: s.reason for s in skipped}["osv-scanner"].startswith(
        "no supported lockfile found"
    )
