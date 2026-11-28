"""Which paths count as tests, fixtures, examples or vendored code.

The scanner skips these by default (Settings.scan_exclude_patterns), and any
finding that still comes from such a path is low confidence and never drives
the verdict.
"""

from collections.abc import Iterable
from fnmatch import fnmatchcase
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


def _normalise(path: str) -> str:
    return str(PurePosixPath(path.replace("\\", "/").lstrip("./")))


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    """True when `path` (repo-relative) matches one of the glob patterns."""
    norm = _normalise(path)
    return any(
        fnmatchcase(norm, pattern) or fnmatchcase("/" + norm, "/" + pattern) for pattern in patterns
    )


def is_test_like_path(path: str | None) -> bool:
    """True for test files, fixtures, examples and vendored or built code."""
    if not path:
        return False
    parts = PurePosixPath(_normalise(path)).parts
    if any(part in TEST_LIKE_DIR_NAMES for part in parts[:-1]):
        return True
    name = parts[-1] if parts else ""
    return (
        ".test." in name
        or ".spec." in name
        or name.startswith("test_")
        or name.endswith("_test.py")
    )
