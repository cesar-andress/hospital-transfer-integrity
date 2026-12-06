"""Path-traversal guards for per-tenant VM storage roots."""

import ntpath
import os
from pathlib import Path
from typing import Union

PathLike = Union[str, os.PathLike]


def assert_under_root(root: PathLike, path: PathLike) -> str:
    """Resolve symlinks and verify ``path`` sits strictly inside ``root``."""
    real_root = os.path.realpath(os.fspath(root))
    real_target = os.path.realpath(os.fspath(path))

    if real_target == real_root or not real_target.startswith(real_root + os.sep):
        raise ValueError(f"Path '{path}' escapes storage root '{root}'")

    return real_target


def safe_join(root: PathLike, name: str) -> str:
    """Join a single untrusted filename onto ``root`` without allowing traversal."""
    if not isinstance(name, str) or not name or not name.strip():
        raise ValueError("Filename cannot be empty")

    if "\x00" in name:
        raise ValueError("Filename contains null byte")

    # Reject absolute paths, Windows drive prefixes, and any directory separators
    if (
        os.path.isabs(name)
        or name.startswith(("/", "\\"))
        or ntpath.splitdrive(name)[0]
        or "/" in name
        or "\\" in name
    ):
        raise ValueError(f"Unsafe path separators or absolute path in '{name}'")

    if name in (".", ".."):
        raise ValueError(f"Unsafe relative segment '{name}'")

    candidate = os.path.join(os.fspath(root), name)
    return assert_under_root(root, candidate)