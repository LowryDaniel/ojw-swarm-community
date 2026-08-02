#!/usr/bin/env python3
"""Shared isolated-project copying for CLI-backed OJW workers.

CLI workers (Copilot, Claude) cannot use the app-server's virtual overlay, so
they run against a throwaway copy of the project instead of the live tree. This
module owns that copy so every CLI worker enforces the same limits and the same
sensitive-path exclusions, rather than each worker carrying its own variant.

The copy deliberately refuses to follow symlinks, skips build/cache directories,
skips paths flagged sensitive by ``redaction``, and fails closed on file-count,
byte, or wall-clock limits.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

try:
    from .appserver_worker import SKIP_DIRS
    from .redaction import is_sensitive_relative_path
except ImportError:  # direct script execution
    from appserver_worker import SKIP_DIRS
    from redaction import is_sensitive_relative_path

WORKSPACE_SKIP_DIRS = SKIP_DIRS | {
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".uv-cache",
    "coverage",
}
MAX_PROJECT_FILES = 10_000
MAX_PROJECT_BYTES = 200_000_000
MAX_COPY_SECONDS = 30.0


class ProjectIsolationError(RuntimeError):
    """Raised when an isolated project copy cannot be produced safely."""


def copy_project(
    project_root: Path,
    destination: Path,
    *,
    deadline: float,
    monotonic: Callable[[], float] = time.monotonic,
    skip_dirs: frozenset[str] | set[str] = WORKSPACE_SKIP_DIRS,
    max_files: int = MAX_PROJECT_FILES,
    max_bytes: int = MAX_PROJECT_BYTES,
    error_factory: Callable[[str], Exception] = ProjectIsolationError,
) -> None:
    """Copy ``project_root`` into ``destination`` under hard safety limits."""
    copied_files = 0
    copied_bytes = 0
    for current, dirs, files in os.walk(project_root, followlinks=False):
        if monotonic() >= deadline:
            raise error_factory("project_copy_timeout")
        current_path = Path(current)
        relative_dir = current_path.relative_to(project_root)
        dirs[:] = [
            name
            for name in dirs
            if name not in skip_dirs
            and not (current_path / name).is_symlink()
            and not is_sensitive_relative_path((relative_dir / name).as_posix())
        ]
        target_dir = destination / relative_dir
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in files:
            if monotonic() >= deadline:
                raise error_factory("project_copy_timeout")
            source = current_path / name
            relative = relative_dir / name
            if (
                source.is_symlink()
                or not source.is_file()
                or is_sensitive_relative_path(relative.as_posix())
            ):
                continue
            try:
                file_bytes = source.stat().st_size
            except OSError as exc:
                raise error_factory("project_copy_failed") from exc
            copied_files += 1
            copied_bytes += file_bytes
            if copied_files > max_files or copied_bytes > max_bytes:
                raise error_factory("project_copy_limit")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(source, target)


def isolate_project(
    project_root: Path,
    task_dir: Path,
    *,
    prefix: str,
    monotonic: Callable[[], float] = time.monotonic,
    workspace_root: Path | None = None,
    error_factory: Callable[[str], Exception] = ProjectIsolationError,
    **copy_kwargs: object,
) -> Path:
    """Create a temporary copy of ``project_root`` beneath ``task_dir``."""
    if workspace_root is not None and project_root == workspace_root:
        # Copying the whole multi-project workspace is never a bounded task.
        raise error_factory("workspace_root_copy_denied")
    task_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    isolated = Path(tempfile.mkdtemp(prefix=prefix, dir=task_dir))
    try:
        copy_project(
            project_root,
            isolated,
            deadline=monotonic() + MAX_COPY_SECONDS,
            monotonic=monotonic,
            error_factory=error_factory,
            **copy_kwargs,  # type: ignore[arg-type]
        )
    except OSError as exc:
        shutil.rmtree(isolated, ignore_errors=True)
        raise error_factory("project_copy_failed") from exc
    except Exception:
        shutil.rmtree(isolated, ignore_errors=True)
        raise
    return isolated
