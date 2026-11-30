"""Adversarial tests for storage path guards, atomic writes, and .eng/.csv parsers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hefesto.storage import (
    atomic_write_bytes,
    atomic_write_text,
    parse_csv_text,
    parse_eng_text,
    resolve_safe_relative_path,
    validate_safe_slug,
)


@pytest.mark.parametrize(
    "bad_slug",
    [
        "",
        "   ",
        ".",
        "..",
        ".hidden",
        "../escape",
        "a/../b",
        "sub/name",
        r"sub\name",
        "C:drive",
        "null\x00byte",
    ],
)
def test_validate_safe_slug_rejects_traversal_and_unsafe_characters(bad_slug: str) -> None:
    with pytest.raises(ValueError):
        validate_safe_slug(bad_slug)


def test_resolve_safe_relative_path_rejects_absolute_path_objects_and_traversals(
    tmp_path: Path,
) -> None:
    base = tmp_path / "root"
    base.mkdir()
    with pytest.raises(ValueError, match="relative"):
        resolve_safe_relative_path(base, Path("/etc/passwd"))
    with pytest.raises(ValueError, match="traversal"):
        resolve_safe_relative_path(base, "a/b/../../../escape.txt")
    with pytest.raises(ValueError, match="null"):
        resolve_safe_relative_path(base, "ok/bad\x00.txt")


def test_atomic_write_text_and_bytes_leave_no_orphan_tmp_files_on_io_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target_txt = tmp_path / "config.json"
    target_txt.write_text('{"version": 1}\n', encoding="utf-8")

    def _boom_replace(_src: object, _dst: object) -> None:
        raise OSError("Simulated disk full on os.replace")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(OSError, match="Simulated disk full"):
        atomic_write_text(target_txt, '{"version": 2}\n')

    # Original file intact and zero .tmp leftovers.
    assert target_txt.read_text(encoding="utf-8") == '{"version": 1}\n'
    assert list(tmp_path.glob("*.tmp")) == []

    target_bin = tmp_path / "payload.bin"
    target_bin.write_bytes(b"original")
    with pytest.raises(OSError, match="Simulated disk full"):
        atomic_write_bytes(target_bin, b"corrupted-partial")

    assert target_bin.read_bytes() == b"original"
    assert list(tmp_path.glob("*.tmp")) == []


def test_atomic_write_cleans_up_when_fsync_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "fresh.json"

    def _boom_fsync(_fd: int) -> None:
        raise OSError("Simulated fsync I/O error")

    monkeypatch.setattr(os, "fsync", _boom_fsync)
    with pytest.raises(OSError, match="fsync"):
        atomic_write_text(target, '{"ok": true}\n')

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "bad_eng",
    [
        "M100 50 500 0 1.0 2.0 Team\n0.0 inf\n1.0 10.0\n",
        "M100 50 500 0 1.0 2.0 Team\n0.0 -inf\n1.0 10.0\n",
        "M100 50 500 0 1.0 2.0 Team\n-0.1 0.0\n1.0 10.0\n",
        "M100 50 500 0 1.0 2.0 Team\n0.1 10.0 20.0\n1.0 0.0\n",
        "M100 50 500 0 1.0 2.0 Team\n; only comments\n",
    ],
)
def test_parse_eng_text_rejects_non_finite_negative_and_malformed_rows(bad_eng: str) -> None:
    with pytest.raises(ValueError):
        parse_eng_text(bad_eng)


@pytest.mark.parametrize(
    "bad_csv",
    [
        "0.0,inf\n1.0,0.5\n",
        "0.0,-inf\n1.0,0.5\n",
        "-0.1,0.4\n1.0,0.5\n",
        "0.5,0.4\n0.4,0.5\n",
        "0.1,\n1.0,0.5\n",
    ],
)
def test_parse_csv_text_rejects_non_finite_negative_and_non_monotonic_rows(bad_csv: str) -> None:
    with pytest.raises(ValueError):
        parse_csv_text(bad_csv)
