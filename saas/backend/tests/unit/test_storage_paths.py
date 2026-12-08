"""Unit tests for path-guard helpers (milestone 2026-12-02)."""

import os
from pathlib import Path

import pytest

from app import storage_paths

pytestmark = [
    pytest.mark.unit,
]


def test_safe_join_keeps_result_under_root(tmp_path):
    root = (tmp_path / "tenant_a").resolve()
    root.mkdir()
    out = Path(storage_paths.safe_join(str(root), "doc.pdf")).resolve()
    assert str(out).startswith(str(root) + os.sep) or out.parent == root


def test_safe_join_rejects_parent_segments(tmp_path):
    root = tmp_path / "tenant_a"
    root.mkdir()
    with pytest.raises((ValueError, OSError)):
        storage_paths.safe_join(str(root), "../../etc/passwd")


def test_assert_under_root_accepts_nested_file(tmp_path):
    root = tmp_path / "tenant_a"
    nested = root / "a" / "b.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("ok")
    storage_paths.assert_under_root(str(root), str(nested))


def test_assert_under_root_rejects_outside(tmp_path):
    root = tmp_path / "tenant_a"
    root.mkdir()
    outside = tmp_path / "evil.txt"
    outside.write_text("nope")
    with pytest.raises((ValueError, OSError, PermissionError)):
        storage_paths.assert_under_root(str(root), str(outside))