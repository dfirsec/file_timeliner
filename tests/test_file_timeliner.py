"""Tests for file_timeliner."""

from __future__ import annotations

import csv
import hashlib
import json
import os
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import file_timeliner as ft
import pytest


@pytest.fixture
def sample_tree(tmp_path: Path) -> Path:
    """Create a nested directory structure with known timestamps and extensions.

    Returns:
        Path: The root path of the created directory structure.
    """
    root_txt = tmp_path / "root.txt"
    root_txt.write_text("hello root", encoding="utf-8")

    root_pdf = tmp_path / "REPORT.PDF"
    root_pdf.write_bytes(b"%PDF-1.4 sample")

    sub1 = tmp_path / "sub1"
    sub1.mkdir()
    sub1_txt = sub1 / "level1.txt"
    sub1_txt.write_text("level 1", encoding="utf-8")

    sub2 = sub1 / "sub2"
    sub2.mkdir()
    sub2_txt = sub2 / "level2.txt"
    sub2_txt.write_text("level 2", encoding="utf-8")

    sub3 = sub2 / "sub3"
    sub3.mkdir()
    sub3_txt = sub3 / "level3.txt"
    sub3_txt.write_text("level 3", encoding="utf-8")

    # Set distinct deterministic mtimes/atimes
    os.utime(root_txt, (1_700_000_100, 1_700_000_100))
    os.utime(root_pdf, (1_700_000_500, 1_700_000_500))
    os.utime(sub1_txt, (1_700_000_200, 1_700_000_200))
    os.utime(sub2_txt, (1_700_000_300, 1_700_000_300))
    os.utime(sub3_txt, (1_700_000_400, 1_700_000_400))

    return tmp_path


def test_max_depth_limits_recursion(sample_tree: Path) -> None:
    """Verify max_depth=0, 1, 2, and -1 (unlimited) behave accurately without infinite recursion."""
    res0 = ft.scan_files(sample_tree, max_depth=0)
    assert {r.path.name for r in res0.records} == {"root.txt", "REPORT.PDF"}

    res1 = ft.scan_files(sample_tree, max_depth=1)
    assert {r.path.name for r in res1.records} == {"root.txt", "REPORT.PDF", "level1.txt"}

    res2 = ft.scan_files(sample_tree, max_depth=2)
    assert {r.path.name for r in res2.records} == {"root.txt", "REPORT.PDF", "level1.txt", "level2.txt"}

    res_all = ft.scan_files(sample_tree, max_depth=-1)
    assert {r.path.name for r in res_all.records} == {
        "root.txt",
        "REPORT.PDF",
        "level1.txt",
        "level2.txt",
        "level3.txt",
    }


def test_extension_filtering_case_insensitive_and_multi(sample_tree: Path) -> None:
    """Extension filter handles case-insensitivity, missing leading dot, and multiple extensions."""
    exts = ft.normalize_extensions(["pdf"])
    res = ft.scan_files(sample_tree, max_depth=-1, extensions=exts)
    assert [r.path.name for r in res.records] == ["REPORT.PDF"]

    multi_exts = ft.normalize_extensions([".PDF", "txt"])
    res_multi = ft.scan_files(sample_tree, max_depth=0, extensions=multi_exts)
    assert {r.path.name for r in res_multi.records} == {"root.txt", "REPORT.PDF"}

    comma_exts = ft.normalize_extensions([".pdf, .txt"])
    assert comma_exts == {".pdf", ".txt"}


def test_time_range_filtering(sample_tree: Path) -> None:
    """--after and --before filter against the selected sort timestamp."""
    res = ft.scan_files(
        sample_tree,
        max_depth=-1,
        sort_field="mtime",
        after=1_700_000_200,
        before=1_700_000_400,
    )
    assert {r.path.name for r in res.records} == {"level1.txt", "level2.txt", "level3.txt"}


def test_parse_iso_timestamp() -> None:
    """ISO-8601 date and datetime strings parse to UTC epoch seconds."""
    ts_date = ft.parse_iso_timestamp("2026-01-01")
    assert ts_date == datetime(2026, 1, 1, tzinfo=UTC).timestamp()

    ts_z = ft.parse_iso_timestamp("2026-06-15T12:30:00Z")
    assert ts_z == datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC).timestamp()

    with pytest.raises(Exception):
        ft.parse_iso_timestamp("not-a-date")


def test_sorting_numeric_order(sample_tree: Path) -> None:
    """Records sort accurately by numeric timestamp."""
    res = ft.scan_files(sample_tree, max_depth=-1)
    ft.sort_records(res.records, "mtime")
    assert [r.path.name for r in res.records] == [
        "root.txt",
        "level1.txt",
        "level2.txt",
        "level3.txt",
        "REPORT.PDF",
    ]


def test_sha256_hashing(sample_tree: Path) -> None:
    """--hash computes accurate SHA-256 digests."""
    res = ft.scan_files(sample_tree, max_depth=0, extensions={".txt"}, compute_hash=True)
    assert len(res.records) == 1
    expected = hashlib.sha256(b"hello root").hexdigest()
    assert res.records[0].sha256 == expected


def test_permission_error_is_skipped_gracefully(sample_tree: Path) -> None:
    """Unreadable directories increment skipped count instead of crashing."""
    real_scandir = os.scandir

    def flaky_scandir(path: Path) -> Iterator[os.DirEntry[str]]:
        """Simulate a flaky scandir that raises PermissionError for 'sub1'.

        Returns:
            The result of the real scandir call for other paths.

        Raises:
            PermissionError: If the path is 'sub1'.
        """
        if Path(path).name == "sub1":
            raise PermissionError("Access denied")
        return real_scandir(path)

    with patch("file_timeliner.os.scandir", side_effect=flaky_scandir):
        res = ft.scan_files(sample_tree, max_depth=-1)

    assert res.skipped == 1
    assert {r.path.name for r in res.records} == {"root.txt", "REPORT.PDF"}


def test_symlink_loop_is_not_followed(tmp_path: Path) -> None:
    """Directory symlinks are not followed, preventing infinite loops."""
    f = tmp_path / "a.txt"
    f.write_text("data", encoding="utf-8")
    link = tmp_path / "loop_dir"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this Windows host")

    res = ft.scan_files(tmp_path, max_depth=-1)
    assert [r.path.name for r in res.records] == ["a.txt"]


def test_csv_and_jsonl_exports(sample_tree: Path, tmp_path: Path) -> None:
    """CSV and JSONL exports write expected MACB columns and optional SHA-256."""
    res = ft.scan_files(sample_tree, max_depth=0, compute_hash=True)
    ft.sort_records(res.records, "mtime")

    csv_out = tmp_path / "out.csv"
    ft.write_to_csv(csv_out, res.records, human_readable=True, include_hash=True)
    with csv_out.open(encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["Path", "Size", "Created Time", "Modified Time", "Access Time", "Changed Time", "SHA256"]
    assert len(rows) == 3
    assert rows[1][3].endswith("Z")
    assert len(rows[1][6]) == 64

    jsonl_out = tmp_path / "out.jsonl"
    ft.write_to_jsonl(jsonl_out, res.records, human_readable=True, include_hash=True)
    lines = [json.loads(line) for line in jsonl_out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert set(lines[0].keys()) == {
        "path",
        "size",
        "created_time",
        "modified_time",
        "access_time",
        "changed_time",
        "sha256",
    }


def test_cli_flags_and_graph_html_export(sample_tree: Path, tmp_path: Path) -> None:
    """CLI accepts -g, --graph-output, -e, -d, -H, --hash, -y and writes HTML graph."""
    csv_out = tmp_path / "timeline.csv"
    html_out = tmp_path / "timeline.html"

    args = ft.parse_args([
        str(sample_tree),
        "-s",
        "mtime",
        "-H",
        "-d",
        "2",
        "-e",
        ".pdf",
        "-e",
        ".txt",
        "--hash",
        "-o",
        str(csv_out),
        "--graph-output",
        str(html_out),
        "-y",
    ])
    assert args.graph is False
    assert args.graph_output == html_out

    exit_code = ft.main(args)
    assert exit_code == 0
    assert csv_out.exists()
    assert html_out.exists()
    assert "File Timeline" in html_out.read_text(encoding="utf-8")


def test_cli_accepts_short_graph_flag() -> None:
    """-g flag is recognized by argparse."""
    args = ft.parse_args([".", "-s", "mtime", "-H", "-d", "2", "-e", ".pdf", "-g"])
    assert args.graph is True
    assert args.sort == "mtime"
    assert args.human_readable is True
    assert args.max_depth == 2
    assert args.filter_extension == [".pdf"]


def test_cli_rejects_file_as_path(tmp_path: Path) -> None:
    """Passing a file instead of a directory returns exit code 1 cleanly."""
    f = tmp_path / "single.txt"
    f.write_text("hi", encoding="utf-8")
    args = ft.parse_args([str(f)])
    assert ft.main(args) == 1
