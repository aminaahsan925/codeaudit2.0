"""Startup maintenance for audit runs.

Stub created by the release lead; the run-pipeline work implements it (fail
runs left queued or running by a previous process, with a reason).
"""

from app.core.config import Settings


def run_startup_maintenance(settings: Settings) -> None:
    """Called once when the API starts. Must never raise."""
    return None
