"""Optional external scanners: semgrep, gitleaks, osv-scanner / pip-audit.

Best effort, never required. Native rules always run; these tools only
add findings when they are installed and succeed. A tool failing or
timing out never fails the audit; it is recorded as skipped.

Binaries are looked up on PATH first, then in backend/tools/ (release
binaries downloaded there), then in backend/.venv/bin.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.schemas.finding import (
    Evidence,
    Finding,
    FindingEngine,
    PackageEvidence,
    Severity,
)

from .masking import mask_secret, mask_text
from .rules import make_finding

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
TOOLS_DIR = BASE_DIR / "tools"
VENV_BIN = BASE_DIR / ".venv" / "bin"

SEMGREP_TIMEOUT = 120
GITLEAKS_TIMEOUT = 120
CVE_TIMEOUT = 180

SEMGREP_SEVERITY = {
    "CRITICAL": Severity.CRITICAL,
    "ERROR": Severity.HIGH,
    "WARNING": Severity.MEDIUM,
    "INFO": Severity.LOW,
}

# Semgrep rules tied to a specific framework. A Django rule firing on a
# FastAPI app (semgrep mistakes Jinja2 templates for Django templates)
# is a false positive, so framework rules are dropped when the framework
# is not actually used by the scanned project.
FRAMEWORK_RULE_PREFIXES = {
    "python.django.": "django",
    "python.flask.": "flask",
}
FRAMEWORK_MARKERS = {
    "django": (
        re.compile(r"^\s*(?:import\s+django|from\s+django\b)", re.MULTILINE),
        re.compile(r"(?m)^django\s*[=<>~!]", re.IGNORECASE),
        re.compile(r'"django"\s*:', re.IGNORECASE),
    ),
    "flask": (
        re.compile(r"^\s*(?:import\s+flask|from\s+flask\b)", re.MULTILINE),
        re.compile(r"(?m)^flask\s*[=<>~!]", re.IGNORECASE),
        re.compile(r'"flask"\s*:', re.IGNORECASE),
    ),
}


@dataclass
class ToolSkipped:
    tool: str
    reason: str


def find_tool(name: str, tools_dir: Path | None = None) -> str | None:
    """Locate a scanner binary: PATH, backend/tools/, then .venv/bin."""
    found = shutil.which(name)
    if found:
        return found
    search_dir = tools_dir or TOOLS_DIR
    for candidate in (search_dir / name, VENV_BIN / name):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


# One server-owned HOME for all scanner runs. It starts empty and holds
# only scanner caches (semgrep's downloaded rules). A fresh HOME per call
# would force semgrep to re-download its rules on every scan (30s or more
# each, sometimes failing outright); one shared empty dir keeps the cache
# warm while still hiding the server's real home from scanners.
_SCANNER_HOME_NAME = "launchaudit-scanner-home"


def _scanner_home() -> Path:
    """The persistent, server-owned HOME scanners run with."""
    home = Path(tempfile.gettempdir()) / _SCANNER_HOME_NAME
    home.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        home.chmod(0o700)
    return home


# Proxy vars scanners may need to reach the network (semgrep fetches its
# rules, osv-scanner queries the OSV API). Passed with any userinfo
# stripped, so proxy credentials never reach a scanner process.
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
_NO_PROXY_VARS = ("NO_PROXY", "no_proxy")


def _strip_proxy_auth(url: str) -> str | None:
    """A proxy URL with its userinfo removed, or None if unparseable.

    An unparseable value is dropped rather than passed through raw: a
    scanner without a proxy may fail, but a credential must never leak.
    """
    from urllib.parse import urlparse, urlunparse

    candidate = url if "://" in url else "http://" + url
    try:
        parsed = urlparse(candidate)
        host = parsed.hostname or ""
        if not host:
            return None
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = host + (f":{parsed.port}" if parsed.port else "")
        return urlunparse((parsed.scheme, netloc, "", "", "", ""))
    except ValueError:
        return None


def _scanner_env() -> dict[str, str]:
    """The minimal env scanners run with.

    PATH and HOME (the server-owned scanner dir) plus, when set, the
    proxy vars with credentials stripped and the no-proxy lists passed
    through unchanged. Nothing else from the server env leaks through:
    no API keys, no database URLs, no session secrets.
    """
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(_scanner_home())}
    for name in _PROXY_VARS:
        value = os.environ.get(name)
        if not value:
            continue
        stripped = _strip_proxy_auth(value)
        if stripped is not None:
            env[name] = stripped
    for name in _NO_PROXY_VARS:
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


# git -c options applied to every git process we start or a scanner starts
# (gitleaks runs `git log` in the clone, semgrep runs `git ls-files`): no
# hooks from anywhere, symlinks become plain files, no credential helper,
# no fsmonitor command. clone_repo passes them as `-c`; scanners cannot
# take extra git flags, so git_isolated_env() also sets them through
# GIT_CONFIG_COUNT / GIT_CONFIG_KEY_n / GIT_CONFIG_VALUE_n, which git reads
# with the same priority as `-c` (above any repo-local config).
GIT_ISOLATION_CONFIG: tuple[tuple[str, str], ...] = (
    ("core.hooksPath", os.devnull),
    ("core.symlinks", "false"),
    ("core.fsmonitor", "false"),
    ("credential.helper", ""),
)

# Fixed git env vars that keep the server's git setup out of every git process.
_GIT_ISOLATION_VARS: dict[str, str] = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": "",
    "GIT_LFS_SKIP_SMUDGE": "1",
}


def git_isolated_env() -> dict[str, str]:
    """The scanners' minimal env plus git isolation.

    Used for git clone (code_input) and for every scanner subprocess, since
    scanners run git inside the cloned tree. GIT_CONFIG_NOSYSTEM and
    GIT_CONFIG_GLOBAL keep the server's git config (credential helpers, URL
    rewrites, hooks paths) out; GIT_TERMINAL_PROMPT and an empty
    GIT_ASKPASS make git fail fast instead of prompting; the
    GIT_CONFIG_COUNT entries apply GIT_ISOLATION_CONFIG. Windows also needs
    SYSTEMROOT, or git cannot open a network socket.
    """
    env = _scanner_env()
    env.update(_GIT_ISOLATION_VARS)
    env["GIT_CONFIG_COUNT"] = str(len(GIT_ISOLATION_CONFIG))
    for index, (key, value) in enumerate(GIT_ISOLATION_CONFIG):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    if os.name == "nt":
        system_root = os.environ.get("SYSTEMROOT")
        if system_root:
            env["SYSTEMROOT"] = system_root
    return env


def git_isolated_env_names() -> frozenset[str]:
    """Every variable name git_isolated_env() may add on top of _scanner_env()."""
    names = set(_GIT_ISOLATION_VARS) | {"GIT_CONFIG_COUNT", "SYSTEMROOT"}
    for index in range(len(GIT_ISOLATION_CONFIG)):
        names |= {f"GIT_CONFIG_KEY_{index}", f"GIT_CONFIG_VALUE_{index}"}
    return frozenset(names)


def _run(
    command: list[str], timeout: int, cwd: Path | None = None
) -> tuple[int | None, str, str, bool]:
    """Run a scanner. Returns (returncode, stdout, stderr, timed_out).

    The scanner gets a minimal env (see _scanner_env): it scans
    untrusted code, so no server secret may leak into its process.
    HOME is the server-owned scanner dir (see _scanner_home), so a
    scanner can neither read the server's real home (git config,
    credentials) nor write anything there, and its caches stay warm
    between runs. Scanners run git in the scanned tree, so the env also
    carries the git isolation of git_isolated_env (same as git clone).
    """
    env = git_isolated_env()
    try:
        # The command is a resolved tool binary plus fixed flags; the
        # scanned tree path is one argument, never a shell command
        # (shell=False), so it cannot inject anything.
        proc = subprocess.run(  # noqa: S603
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            shell=False,
            env=env,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or "", False
    except subprocess.TimeoutExpired:
        return None, "", "timed out", True
    except OSError as exc:
        return None, "", str(exc), False


def _detect_frameworks(tree: Path) -> set[str]:
    """Frameworks actually used by the project (django, flask)."""
    found: set[str] = set()
    manifest_names = {
        "requirements.txt",
        "requirements-dev.txt",
        "Pipfile",
        "pyproject.toml",
        "setup.py",
        "package.json",
    }
    texts = []
    for path in sorted(tree.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() == ".py" or path.name in manifest_names:
            try:
                texts.append(path.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
    combined = "\n".join(texts)
    for framework, markers in FRAMEWORK_MARKERS.items():
        if any(marker.search(combined) for marker in markers):
            found.add(framework)
    return found


def _relative_path(tree: Path, path: str) -> str:
    try:
        return Path(path).resolve().relative_to(tree.resolve()).as_posix()
    except ValueError:
        return os.path.basename(path)


def _semgrep_findings(
    tree: Path, native_locations: set, tools_dir: Path | None
) -> tuple[list[Finding], str | None]:
    """Run semgrep --config auto --json. Returns (findings, skip_reason)."""
    binary = find_tool("semgrep", tools_dir)
    if binary is None:
        return [], "semgrep is not installed"
    code, out, err, timed_out = _run(
        [binary, "--config", "auto", "--json", "--quiet", str(tree)],
        timeout=SEMGREP_TIMEOUT,
    )
    if timed_out:
        return [], "semgrep timed out"
    if code is None:
        return [], f"semgrep could not run: {err[:200]}"
    try:
        data = json.loads(out)
    except ValueError:
        return [], "semgrep returned output that could not be read"
    frameworks = _detect_frameworks(tree)
    findings: list[Finding] = []
    for result in data.get("results", []):
        check_id = str(result.get("check_id", "unknown"))
        if any(
            check_id.startswith(prefix) and framework not in frameworks
            for prefix, framework in FRAMEWORK_RULE_PREFIXES.items()
        ):
            continue
        rel = _relative_path(tree, result.get("path", ""))
        line = result.get("start", {}).get("line")
        if (rel, line) in native_locations:
            continue
        extra = result.get("extra", {}) or {}
        severity = SEMGREP_SEVERITY.get(str(extra.get("severity", "")).upper(), Severity.MEDIUM)
        message = (extra.get("message") or "").strip()
        snippet_lines = extra.get("lines") or ""
        findings.append(
            make_finding(
                rule_id="semgrep:" + check_id,
                engine=FindingEngine.SEMGREP,
                file=rel,
                start_line=line,
                snippet_text=mask_text(snippet_lines.strip())[:500] or None,
                title=message[:120] or "Semgrep finding",
                severity=severity,
            )
        )
    return findings, None


def _gitleaks_findings(tree: Path, tools_dir: Path | None) -> tuple[list[Finding], str | None]:
    """Run gitleaks for secrets in git history. Returns (findings, reason)."""
    binary = find_tool("gitleaks", tools_dir)
    if binary is None:
        return [], "gitleaks is not installed"
    if not (tree / ".git").exists():
        return [], "no .git directory in the upload"
    code, out, err, timed_out = _run(
        [
            binary,
            "detect",
            "--source",
            str(tree),
            "--report-format",
            "json",
            "--report-path",
            "-",
        ],
        timeout=GITLEAKS_TIMEOUT,
    )
    if timed_out:
        return [], "gitleaks timed out"
    if code is None:
        return [], f"gitleaks could not run: {err[:200]}"
    # gitleaks exits 1 when leaks are found; that is a success for us.
    try:
        data = json.loads(out) if out.strip() else []
    except ValueError:
        return [], "gitleaks returned output that could not be read"
    findings: list[Finding] = []
    seen: set[tuple] = set()
    for leak in data:
        rel = leak.get("File", "")
        line = leak.get("StartLine")
        key = (rel, line, leak.get("RuleID"))
        if key in seen:
            continue
        seen.add(key)
        secret = leak.get("Secret", "")
        findings.append(
            make_finding(
                rule_id="SECRET_GIT_HISTORY",
                engine=FindingEngine.GITLEAKS,
                file=rel or None,
                start_line=line,
                # The Secret field IS the secret value, so mask it
                # directly; mask_text only masks secrets inside code.
                snippet_text=mask_secret(secret) if secret else None,
                evidence=Evidence(notes=f"Gitleaks rule: {leak.get('RuleID', 'secret')}"),
            )
        )
    return findings, None


def _cve_finding(
    pkg_name: str,
    pkg_version: str,
    vuln_id: str,
    fixed: str,
    rel: str,
    line: int,
    summary: str,
) -> Finding:
    how_extra = f"Fixed in {fixed}." if fixed else None
    notes = f"{pkg_name} has a known vulnerability, {vuln_id}."
    if summary:
        notes += f" {summary[:200]}"
    return make_finding(
        rule_id="CVE_DEP",
        engine=FindingEngine.OSV,
        file=rel,
        start_line=line,
        title=f"Dependency with a known vulnerability: {pkg_name}",
        evidence=Evidence(
            package=PackageEvidence(name=pkg_name, version=pkg_version, advisory=vuln_id),
            notes=notes,
        ),
        how_extra=how_extra,
    )


def _fixed_version(vuln: dict) -> str:
    for affected in vuln.get("affected", []) or []:
        for event in (affected.get("ranges") or [{}])[0].get("events", []) or []:
            if "fixed" in event:
                return str(event["fixed"])
    return ""


def _find_dep_line(manifest_file: Path, pkg_name: str) -> int | None:
    """Best-effort line number of a package in a manifest file.

    Handles requirements.txt lines (name==version, name>=version, name)
    and package.json lines ("name": "version"). Returns None when the
    package is not listed (e.g. a transitive dependency).
    """
    if not pkg_name:
        return None
    try:
        lines = manifest_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    normalized = pkg_name.lower().replace("_", "-")
    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip().rstrip(",").strip()
        if not stripped or stripped.startswith(("#", "{", "}", "[", "]")):
            continue
        candidate = stripped.strip('"').strip("'")
        base = re.split(r"[=:<>~!; \t]", candidate, maxsplit=1)[0].strip().strip('"').strip("'")
        if base.lower().replace("_", "-") == normalized:
            return lineno
    return None


# Root-level lockfiles osv-scanner v2 reads with `-L`, mapped to the
# manifest the user edits (where a direct dependency's line is looked up).
# A dependency absent from that manifest is transitive and is skipped.
# package.json is not a lockfile: osv-scanner needs the npm/yarn/pnpm lock.
OSV_LOCKFILES: dict[str, str] = {
    "requirements.txt": "requirements.txt",
    "Pipfile.lock": "Pipfile",
    "poetry.lock": "pyproject.toml",
    "package-lock.json": "package.json",
    "yarn.lock": "package.json",
    "pnpm-lock.yaml": "package.json",
}
# osv-scanner exit codes: 0 no vulnerabilities, 1 vulnerabilities found.
# Anything else (127 general error, 128 no packages found, ...) means the
# scan did not produce a result.
OSV_OK_EXIT_CODES = {0, 1}


def _osv_command(binary: str, lockfiles: list[Path]) -> list[str]:
    """osv-scanner v2 CLI: `scan source --format json -L <lockfile> ...`."""
    command = [binary, "scan", "source", "--format", "json"]
    for lockfile in lockfiles:
        command += ["-L", str(lockfile)]
    return command


def _cve_findings_osv(tree: Path, tools_dir: Path | None) -> tuple[list[Finding], str | None]:
    """Run osv-scanner v2 on the root-level lockfiles (see OSV_LOCKFILES).

    Empty, unreadable or unexpected output, or an unexpected exit code, is
    a skip with a reason (so the pip-audit fallback runs), never a silent
    "used with no findings".
    """
    binary = find_tool("osv-scanner", tools_dir)
    if binary is None:
        return [], "osv-scanner is not installed"
    lockfiles = [
        tree / name
        for name in OSV_LOCKFILES
        if (tree / name).is_file() and not (tree / name).is_symlink()
    ]
    if not lockfiles:
        return [], "no supported lockfile found (" + ", ".join(OSV_LOCKFILES) + ")"
    code, out, err, timed_out = _run(_osv_command(binary, lockfiles), timeout=CVE_TIMEOUT)
    if timed_out:
        return [], "osv-scanner timed out"
    if code is None:
        return [], f"osv-scanner could not run: {err[:200]}"
    if code not in OSV_OK_EXIT_CODES:
        detail = mask_text(err.strip())[:200]
        reason = f"osv-scanner failed with exit code {code}"
        return [], f"{reason}: {detail}" if detail else reason
    if not out.strip():
        return [], "osv-scanner returned no output"
    try:
        data = json.loads(out)
    except ValueError:
        return [], "osv-scanner returned output that could not be read"
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return [], "osv-scanner returned output in an unexpected format"
    if code == 1 and not data["results"]:
        return [], "osv-scanner reported vulnerabilities but returned no results"
    findings: list[Finding] = []
    seen: set[tuple] = set()
    for result in data["results"]:
        if not isinstance(result, dict):
            continue
        source_path = (result.get("source") or {}).get("path", "")
        source_name = os.path.basename(source_path)
        manifest_name = OSV_LOCKFILES.get(source_name, source_name or "requirements.txt")
        try:
            source_rel = Path(source_path).resolve().relative_to(tree.resolve())
            rel = (source_rel.parent / manifest_name).as_posix()
        except (ValueError, OSError):
            rel = manifest_name
        for package in result.get("packages", []) or []:
            pkg = package.get("package", {}) or {}
            pkg_name = pkg.get("name", "")
            pkg_version = str(pkg.get("version", ""))
            line = _find_dep_line(tree / rel, pkg_name)
            if line is None:
                # Transitive dependency: not listed in the manifest, so
                # there is no file:line for the finding and no pin the
                # user can bump directly. Skip it.
                continue
            for vuln in package.get("vulnerabilities", []) or []:
                vuln_id = vuln.get("id", "")
                key = (pkg_name, vuln_id)
                if key in seen:
                    continue
                seen.add(key)
                findings.append(
                    _cve_finding(
                        pkg_name,
                        pkg_version,
                        vuln_id,
                        _fixed_version(vuln),
                        rel,
                        line,
                        vuln.get("summary", ""),
                    )
                )
    return findings, None


def _cve_findings_pip_audit(tree: Path, tools_dir: Path | None) -> tuple[list[Finding], str | None]:
    """Run pip-audit on requirements.txt (fallback when osv is absent)."""
    binary = find_tool("pip-audit", tools_dir)
    if binary is None:
        return [], "pip-audit is not installed"
    req_file = tree / "requirements.txt"
    if not req_file.is_file():
        return [], "no requirements.txt found"
    code, out, err, timed_out = _run(
        [
            binary,
            "-r",
            str(req_file),
            "--format",
            "json",
            "--progress-spinner",
            "off",
            "--no-deps",
            "--disable-pip",
        ],
        timeout=CVE_TIMEOUT,
    )
    if timed_out:
        return [], "pip-audit timed out"
    if code is None:
        return [], f"pip-audit could not run: {err[:200]}"
    try:
        data = json.loads(out) if out.strip() else {}
    except ValueError:
        return [], "pip-audit returned output that could not be read"
    findings: list[Finding] = []
    seen: set[tuple] = set()
    for dep in data.get("dependencies", []):
        pkg_name = dep.get("name", "")
        pkg_version = str(dep.get("version", ""))
        line = _find_dep_line(req_file, pkg_name)
        if line is None:
            # Transitive dependency: not listed in requirements.txt, so
            # there is no file:line for the finding and no pin the user
            # can bump directly. Skip it.
            continue
        for vuln in dep.get("vulns", []):
            vuln_id = vuln.get("id", "")
            key = (pkg_name, vuln_id)
            if key in seen:
                continue
            seen.add(key)
            fix_versions = vuln.get("fix_versions") or []
            fixed = str(fix_versions[0]) if fix_versions else ""
            findings.append(
                _cve_finding(
                    pkg_name,
                    pkg_version,
                    vuln_id,
                    fixed,
                    "requirements.txt",
                    line,
                    vuln.get("description", ""),
                )
            )
    return findings, None


def run_external_tools(
    tree: Path | str,
    native_findings: list[Finding],
    tools_dir: Path | None = None,
) -> tuple[list[Finding], list[str], list[ToolSkipped]]:
    """Run every optional tool that is available.

    Returns (findings, tools_used, tools_skipped). tools_used always
    includes "native". tools_skipped is a list of ToolSkipped.
    """
    tree = Path(tree)
    native_locations = {(f.file, f.start_line) for f in native_findings}
    findings: list[Finding] = []
    tools_used = ["native"]
    tools_skipped: list[ToolSkipped] = []

    semgrep_findings, reason = _semgrep_findings(tree, native_locations, tools_dir)
    if reason is None:
        tools_used.append("semgrep")
        findings.extend(semgrep_findings)
    else:
        tools_skipped.append(ToolSkipped(tool="semgrep", reason=reason))

    gitleaks_findings, reason = _gitleaks_findings(tree, tools_dir)
    if reason is None:
        tools_used.append("gitleaks")
        findings.extend(gitleaks_findings)
    else:
        tools_skipped.append(ToolSkipped(tool="gitleaks", reason=reason))

    cve_findings, reason = _cve_findings_osv(tree, tools_dir)
    if reason is None:
        tools_used.append("osv-scanner")
        findings.extend(cve_findings)
    else:
        tools_skipped.append(ToolSkipped(tool="osv-scanner", reason=reason))
        cve_findings, reason = _cve_findings_pip_audit(tree, tools_dir)
        if reason is None:
            tools_used.append("pip-audit")
            findings.extend(cve_findings)
        else:
            tools_skipped.append(ToolSkipped(tool="pip-audit", reason=reason))

    return findings, tools_used, tools_skipped
