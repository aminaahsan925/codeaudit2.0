"""Which paths count as tests, fixtures, examples or vendored code.

The scanner skips these by default (Settings.scan_exclude_patterns), and any
finding that still comes from such a path is low confidence and never drives
the verdict.

Exclude patterns are gitignore-style globs over repo-relative POSIX paths:
`*` and `?` stay inside one path segment, `**` spans segments, `**/` also
matches zero directories (so `**/fixtures/**` covers a top-level
`fixtures/`), and a pattern with no `/` matches any single path segment
(so `node_modules` excludes every node_modules directory).
"""

import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import PurePosixPath

TEST_LIKE_DIR_NAMES = frozenset(
    {
        "tests",
        "test",
        "__tests__",
        "fixtures",
        "fixture",
        "examples",
        "example",
        "demo-app",
        "node_modules",
        "vendor",
        "dist",
        "build",
    }
)

# Evidence note added to every finding from a test-like path. The verdict
# and score ignore such findings (they call is_test_like_path on the file).
TEST_PATH_NOTE = "Found in a test, fixture or example file"


def _normalise(path: str) -> str:
    """Repo-relative POSIX form: backslashes, leading "./" and "/" removed.

    Only a literal "./" prefix is dropped, so dotfiles (".env",
    ".github/") keep their leading dot.
    """
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    return str(PurePosixPath(norm)) if norm else ""


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str] | None:
    """Translate one glob pattern into an anchored regex (None if empty)."""
    pat = _normalise(pattern.strip())
    if not pat or pat == ".":
        return None
    if "/" not in pat:
        # A bare name or glob matches any one path segment.
        segment = _translate(pat)
        return re.compile(rf"(?:.*/)?{segment}(?:/.*)?")
    return re.compile(_translate(pat))


def _translate(pat: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("/**", i) and i + 3 == len(pat):
            out.append("(?:/.*)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return "".join(out)


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    """True when `path` (repo-relative) matches one of the glob patterns."""
    norm = _normalise(path)
    if not norm:
        return False
    for pattern in patterns:
        compiled = _compile(pattern)
        if compiled is not None and compiled.fullmatch(norm):
            return True
    return False


def is_test_like_path(path: str | None) -> bool:
    """True for test files, fixtures, examples and vendored or built code."""
    if not path:
        return False
    norm = _normalise(path)
    if not norm:
        return False
    parts = PurePosixPath(norm).parts
    if any(part in TEST_LIKE_DIR_NAMES for part in parts[:-1]):
        return True
    name = parts[-1] if parts else ""
    return (
        ".test." in name
        or ".spec." in name
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )
