"""DFIR file timeline analyzer.

Collects MACB (Modified, Accessed, Changed, Born/Created) file metadata
from a target directory, optionally filters by extension or time window,
computes SHA-256 hashes, exports to CSV or JSONL, and generates an
interactive Plotly timeline graph.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import sys
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Literal

from rich.console import Console
from rich.prompt import Confirm

if TYPE_CHECKING:
    from plotly import graph_objects as go

console = Console()
logger = logging.getLogger(__name__)

SortField = Literal["atime", "mtime", "ctime", "btime"]
OutputFormat = Literal["csv", "jsonl"]

SORT_FIELD_LABELS: dict[SortField, str] = {
    "btime": "Created Time",
    "mtime": "Modified Time",
    "atime": "Access Time",
    "ctime": "Changed Time",
}

SORT_FIELD_ATTRS: dict[SortField, str] = {
    "btime": "birthtime",
    "mtime": "mtime",
    "atime": "atime",
    "ctime": "ctime",
}


@dataclass(slots=True)
class FileRecord:
    """Metadata record for a single file."""

    path: Path
    size: int
    birthtime: float | None
    mtime: float
    atime: float
    ctime: float
    sha256: str | None = None

    def get_timestamp(self, field: SortField) -> float | None:
        """Return the raw epoch timestamp for the given MACB sort field."""
        return getattr(self, SORT_FIELD_ATTRS[field])


@dataclass(slots=True)
class ScanResult:
    """Container for collected file records and scan diagnostics."""

    records: list[FileRecord]
    skipped: int = 0


def parse_iso_timestamp(value: str) -> float:
    """Parse an ISO-8601 date or datetime string into a UTC epoch timestamp.

    Naive timestamps (without a timezone offset) are interpreted as UTC.

    Returns:
        float: The UTC epoch timestamp corresponding to the input ISO-8601 string.

    Raises:
        argparse.ArgumentTypeError: If the input string is not a valid ISO-8601 timestamp.
    """
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as err:
        msg = f"Invalid ISO-8601 timestamp: '{value}' (expected e.g. '2026-01-01' or '2026-01-01T12:00:00Z')"
        raise argparse.ArgumentTypeError(msg) from err

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def normalize_extensions(raw_extensions: list[str] | None) -> set[str] | None:
    """Normalize user-supplied file extensions to lowercase with a leading dot.

    Accepts repeated flags and/or comma-separated values (e.g. ``['.pdf', 'txt,docx']``).

    Returns:
        set[str] | None: A set of normalized file extensions, or None if no valid extensions were provided.
    """
    if not raw_extensions:
        return None

    normalized: set[str] = set()
    for item in raw_extensions:
        for part in item.split(","):
            ext = part.strip().lower()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = f".{ext}"
            normalized.add(ext)
    return normalized or None


def format_timestamp(ts: float | None, human_readable: bool) -> str:
    """Format an epoch timestamp as ISO-8601 UTC or raw float string.

    Args:
        ts: The epoch timestamp to format.
        human_readable: Whether to format as ISO-8601 UTC (True) or raw float string (False).

    Returns:
        str: The formatted timestamp, or an empty string if ts is None.
    """
    if ts is None:
        return ""
    if human_readable:
        return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return str(ts)


def compute_sha256(filepath: Path) -> str | None:
    """Compute the SHA-256 hex digest of a file without loading it all into memory.

    Args:
        filepath: Path to the file to hash.

    Returns:
        str | None: The SHA-256 hex digest, or None if the file could not be read.
    """
    try:
        with filepath.open("rb") as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    except OSError as err:
        logger.warning("Failed to hash %s: %s", filepath, err)
        return None


def stat_entry(entry: os.DirEntry[str]) -> FileRecord | None:
    """Extract MACB metadata from a directory entry without following symlinks.

    Args:
        entry: The directory entry to extract metadata from.

    Returns:
        FileRecord | None: A FileRecord containing the MACB metadata, or None if the entry could not be read.
    """
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError as err:
        logger.warning("Error reading metadata for %s: %s", entry.path, err)
        return None

    birthtime: float | None = getattr(st, "st_birthtime", None)
    return FileRecord(
        path=Path(entry.path),
        size=st.st_size,
        birthtime=birthtime,
        mtime=st.st_mtime,
        atime=st.st_atime,
        ctime=st.st_ctime,
    )


def scan_files(
    base_path: Path,
    *,
    max_depth: int | None = None,
    extensions: set[str] | None = None,
    sort_field: SortField = "atime",
    after: float | None = None,
    before: float | None = None,
    compute_hash: bool = False,
) -> ScanResult:
    """Scan ``base_path`` using ``os.scandir`` without following directory symlinks.

    Args:
        base_path: Root directory to scan.
        max_depth: Maximum subdirectory depth (``0`` = root only, ``-1`` or ``None`` = unlimited).
        extensions: Optional set of normalized lowercase extensions (e.g. ``{'.pdf'}``).
        sort_field: MACB field used when evaluating ``after``/``before`` bounds.
        after: Optional lower-bound UTC epoch timestamp (inclusive).
        before: Optional upper-bound UTC epoch timestamp (inclusive).
        compute_hash: Whether to compute SHA-256 hashes for matching files.

    Returns:
        ScanResult containing matching ``FileRecord`` items and skipped entry count.
    """
    unlimited = max_depth is None or max_depth < 0
    records: list[FileRecord] = []
    skipped = 0

    def _walk(current_dir: Path, depth: int) -> None:
        nonlocal skipped
        try:
            with os.scandir(current_dir) as it:
                entries = list(it)
        except OSError as err:
            logger.warning("Cannot scan directory %s: %s", current_dir, err)
            skipped += 1
            return

        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError as err:
                logger.warning("Cannot inspect %s: %s", entry.path, err)
                skipped += 1
                continue

            if is_file:
                if extensions is not None and Path(entry.name).suffix.lower() not in extensions:
                    continue

                record = stat_entry(entry)
                if record is None:
                    skipped += 1
                    continue

                ts = record.get_timestamp(sort_field)
                if after is not None and (ts is None or ts < after):
                    continue
                if before is not None and (ts is None or ts > before):
                    continue

                if compute_hash:
                    record.sha256 = compute_sha256(record.path)

                records.append(record)
            elif is_dir and (unlimited or depth < max_depth):  # type: ignore[operator]
                _walk(Path(entry.path), depth + 1)

    _walk(base_path, 0)
    return ScanResult(records=records, skipped=skipped)


def sort_records(records: list[FileRecord], sort_field: SortField) -> None:
    """Sort file records in-place by the specified MACB timestamp (ascending, None last)."""
    records.sort(key=lambda rec: (rec.get_timestamp(sort_field) is None, rec.get_timestamp(sort_field) or 0.0))


def write_to_csv(
    output_path: Path,
    records: list[FileRecord],
    *,
    human_readable: bool,
    include_hash: bool,
    delimiter: str = ",",
) -> None:
    """Write file metadata records to a CSV file."""
    headers = [
        "Path",
        "Size",
        "Created Time",
        "Modified Time",
        "Access Time",
        "Changed Time",
    ]
    if include_hash:
        headers.append("SHA256")

    with output_path.open(mode="w", newline="", encoding="utf-8") as csvfile:
        writer = csv.writer(csvfile, delimiter=delimiter)
        writer.writerow(headers)
        for rec in records:
            row = [
                str(rec.path),
                str(rec.size),
                format_timestamp(rec.birthtime, human_readable),
                format_timestamp(rec.mtime, human_readable),
                format_timestamp(rec.atime, human_readable),
                format_timestamp(rec.ctime, human_readable),
            ]
            if include_hash:
                row.append(rec.sha256 or "")
            writer.writerow(row)


def write_to_jsonl(
    output_path: Path,
    records: list[FileRecord],
    *,
    human_readable: bool,
    include_hash: bool,
) -> None:
    """Write file metadata records to a JSON Lines (.jsonl) file."""
    with output_path.open(mode="w", encoding="utf-8") as fh:
        for rec in records:
            payload: dict[str, str | int | float | None] = {
                "path": str(rec.path),
                "size": rec.size,
                "created_time": format_timestamp(rec.birthtime, True) if human_readable else rec.birthtime,
                "modified_time": format_timestamp(rec.mtime, True) if human_readable else rec.mtime,
                "access_time": format_timestamp(rec.atime, True) if human_readable else rec.atime,
                "changed_time": format_timestamp(rec.ctime, True) if human_readable else rec.ctime,
            }
            if include_hash:
                payload["sha256"] = rec.sha256
            fh.write(json.dumps(payload) + "\n")


def build_figure(records: list[FileRecord], sort_field: SortField, *, include_hash: bool = False) -> go.Figure:
    """Build an interactive Plotly scatter plot of file sizes over time.

    Args:
        records: A list of FileRecord objects containing file metadata.
        sort_field: The field by which to sort the x-axis (e.g., created, modified, access, changed time).
        include_hash: Whether to include the SHA-256 hash in the hover tooltip.

    Returns:
        go.Figure: A Plotly Figure object representing the scatter plot.
    """
    import pandas as pd
    from plotly import graph_objects as go

    sort_header = SORT_FIELD_LABELS[sort_field]
    rows = [
        {
            "Path": str(rec.path),
            "Size": float(rec.size),
            "Created Time": rec.birthtime,
            "Modified Time": rec.mtime,
            "Access Time": rec.atime,
            "Changed Time": rec.ctime,
            "SHA256": rec.sha256 or "",
        }
        for rec in records
    ]
    df = pd.DataFrame(rows)

    time_cols = ["Created Time", "Modified Time", "Access Time", "Changed Time"]
    for col in time_cols:
        df[col] = pd.to_datetime(df[col], unit="s", utc=True, errors="coerce")

    custom_cols = [*time_cols, "SHA256"] if include_hash else time_cols
    hovertemplate = (
        "<b>Path</b>: %{text}<br>"
        "<b>Size</b>: %{y:,.0f} bytes<br>"
        "<b>Created Time</b>: %{customdata[0]}<br>"
        "<b>Modified Time</b>: %{customdata[1]}<br>"
        "<b>Access Time</b>: %{customdata[2]}<br>"
        "<b>Changed Time</b>: %{customdata[3]}<br>"
    )
    if include_hash:
        hovertemplate += "<b>SHA256</b>: %{customdata[4]}<br>"
    hovertemplate += "<extra></extra>"

    fig = go.Figure()
    fig.add_trace(
        go.Scattergl(
            x=df[sort_header],
            y=df["Size"],
            mode="markers",
            marker={
                "color": "rgba(135, 206, 250, 0.5)",
                "line": {"color": "MediumPurple", "width": 1},
                "opacity": 0.8,
            },
            text=df["Path"],
            hovertemplate=hovertemplate,
            customdata=df[custom_cols],
            name="",
        ),
    )

    fig.update_layout(
        title="File Timeline",
        xaxis_title=f"{sort_header} (UTC)",
        yaxis_title="Size (bytes)",
    )
    return fig


def create_graph(
    records: list[FileRecord],
    sort_field: SortField,
    *,
    show: bool = True,
    output_html: Path | None = None,
    include_hash: bool = False,
) -> go.Figure:
    """Create the Plotly timeline figure, optionally saving to HTML and/or displaying it.

    Args:
        records: A list of FileRecord objects containing file metadata.
        sort_field: The field by which to sort the x-axis (e.g., created, modified, access, changed time).
        show: Whether to display the figure interactively.
        output_html: Path to save the figure as an HTML file, or None to skip saving.
        include_hash: Whether to include the SHA-256 hash in the hover tooltip.

    Returns:
        go.Figure: A Plotly Figure object representing the scatter plot.
    """
    from plotly import io as pio

    fig = build_figure(records, sort_field, include_hash=include_hash)
    if output_html is not None:
        fig.write_html(output_html)
    if show:
        pio.show(fig)
    return fig


def confirm_overwrite(filepath: Path) -> bool:
    """Prompt user for confirmation to overwrite an existing file.

    Args:
        filepath: The path of the file to check for overwriting.

    Returns:
        bool: True if the user confirms overwriting or the file does not exist, False otherwise.
    """
    try:
        if filepath.exists():
            return Confirm.ask(f"Output file '{filepath}' already exists. Overwrite?", default=False)
    except KeyboardInterrupt:
        return False
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: List of command-line arguments to parse, or None to use sys.argv.

    Returns:
        argparse.Namespace: The parsed command-line arguments.
    """
    parser = argparse.ArgumentParser(description="Create a MACB timeline of files in a directory.")
    parser.add_argument("PATH", help="Path of the folder to create the timeline")
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output file path. Defaults to 'file_timeline.<format>' in the current directory.",
    )
    parser.add_argument(
        "--format",
        choices=["csv", "jsonl"],
        default="csv",
        help="Output format (default: csv)",
    )
    parser.add_argument(
        "--delimiter",
        default=",",
        help="CSV field delimiter (default: ',')",
    )
    parser.add_argument(
        "-s",
        "--sort",
        choices=["atime", "mtime", "ctime", "btime"],
        default="atime",
        help="Sort by Access (atime), Modified (mtime), Changed (ctime), or Born/Created (btime) time",
    )
    parser.add_argument(
        "-H",
        "--human-readable",
        action="store_true",
        help="Format timestamps as ISO-8601 UTC instead of Unix epoch seconds",
    )
    parser.add_argument(
        "-d",
        "--max-depth",
        default=-1,
        type=int,
        help="Maximum subdirectory recursion depth (0 = root only, -1 = unlimited; default: -1)",
    )
    parser.add_argument(
        "-e",
        "--filter-extension",
        action="append",
        help="Filter by file extension (case-insensitive; repeatable or comma-separated, e.g. -e .pdf,.docx)",
    )
    parser.add_argument(
        "--after",
        type=parse_iso_timestamp,
        help="Include only files with sort timestamp >= ISO-8601 UTC date/time (e.g. 2026-01-01)",
    )
    parser.add_argument(
        "--before",
        type=parse_iso_timestamp,
        help="Include only files with sort timestamp <= ISO-8601 UTC date/time (e.g. 2026-12-31T23:59:59Z)",
    )
    parser.add_argument(
        "--hash",
        action="store_true",
        help="Compute SHA-256 hash for each matching file",
    )
    parser.add_argument(
        "-g",
        "--graph",
        action="store_true",
        help="Generate and open an interactive graph of file sizes over time",
    )
    parser.add_argument(
        "--graph-output",
        type=Path,
        default=None,
        help="Save the interactive Plotly graph to an HTML file (implies graph generation)",
    )
    parser.add_argument(
        "-y",
        "--force",
        action="store_true",
        help="Overwrite existing output file without prompting",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose warning logs for skipped or unreadable files",
    )
    return parser.parse_args(argv)


def main(args: argparse.Namespace) -> int:
    """Run the file timeliner CLI workflow.

    Args:
        args: The parsed command-line arguments.

    Returns:
        int: Exit code (0 for success, 1 for failure).
    """
    logging.basicConfig(
        level=logging.WARNING if args.verbose else logging.ERROR,
        format="%(levelname)s: %(message)s",
    )

    base_path = Path(args.PATH)
    if not base_path.exists():
        console.print(f"[red]Error:[/red] Path does not exist: {base_path}")
        return 1
    if not base_path.is_dir():
        console.print(f"[red]Error:[/red] Path is not a directory: {base_path}")
        return 1

    extensions = normalize_extensions(args.filter_extension)
    sort_field: SortField = args.sort

    with console.status("Collecting file metadata..."):
        result = scan_files(
            base_path,
            max_depth=args.max_depth,
            extensions=extensions,
            sort_field=sort_field,
            after=args.after,
            before=args.before,
            compute_hash=args.hash,
        )

    if not result.records:
        console.print("[yellow]No files found matching the criteria.[/yellow]")
        if result.skipped:
            console.print(f"  Skipped {result.skipped} unreadable entries (re-run with --verbose for details).")
        return 1

    sort_records(result.records, sort_field)

    output_path = Path(args.output) if args.output else Path(f"file_timeline.{args.format}")
    if output_path.exists() and not args.force and not confirm_overwrite(output_path):
        console.print("Operation cancelled.")
        return 1

    if args.format == "jsonl":
        write_to_jsonl(
            output_path,
            result.records,
            human_readable=args.human_readable,
            include_hash=args.hash,
        )
    else:
        write_to_csv(
            output_path,
            result.records,
            human_readable=args.human_readable,
            include_hash=args.hash,
            delimiter=args.delimiter,
        )

    console.print(f"  :gear: Metadata collected on [bold]{len(result.records)}[/bold] files.")
    if result.skipped:
        console.print(f"  :warning: Skipped [yellow]{result.skipped}[/yellow] unreadable entries.")
    console.print(f"  :gear: Timeline written to: [yellow]{output_path}[/yellow]")

    if args.graph or args.graph_output is not None:
        with console.status("Creating graph..."):
            create_graph(
                result.records,
                sort_field,
                show=args.graph,
                output_html=args.graph_output,
                include_hash=args.hash,
            )
        if args.graph_output is not None:
            console.print(f"  :gear: Graph saved to: [yellow]{args.graph_output}[/yellow]")
        else:
            console.print("  :gear: Graph created.")

    return 0


def cli() -> None:
    """Console script entry point."""
    sys.exit(main(parse_args()))


if __name__ == "__main__":
    cli()
