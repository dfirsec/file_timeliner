# File Timeliner

A DFIR file timeline analyzer that collects MACB (Modified, Accessed, Changed, Born/Created) file metadata from a target directory, optionally filters by extension or time window, computes SHA-256 hashes, exports to CSV or JSONL, and generates an interactive Plotly timeline graph.

## Installation

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

1. Clone the repository:

```text
git clone https://github.com/dfirsec/file_timeliner.git
```

1. Change to the project directory:

```text
cd file_timeliner
```

1. Install required packages using `uv`:

```text
uv sync
```

## Usage

Run using `uv`:

```text
uv run file_timeliner.py [PATH] [OPTIONS]
```

### Arguments

**PATH**: The path to the folder for which you want to create the file timeline.

### Options

- `-o`, `--output`: Output file path. Defaults to `file_timeline.<format>` in the current directory.
- `--format {csv,jsonl}`: Output format (default: `csv`).
- `--delimiter`: CSV field delimiter (default: `,`).
- `-s`, `--sort {atime,mtime,ctime,btime}`: Sort by Access (`atime`), Modified (`mtime`), Changed (`ctime`), or Born/Created (`btime`) time.
- `-H`, `--human-readable`: Format timestamps as ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SS.ffffffZ`) instead of Unix epoch seconds.
- `-d`, `--max-depth`: Maximum subdirectory recursion depth (`0` = root only, `-1` = unlimited; default: `-1`).
- `-e`, `--filter-extension`: Case-insensitive extension filter; repeatable or comma-separated (e.g., `-e .pdf,.docx`).
- `--after`: Include only files with sort timestamp >= ISO-8601 UTC date/time (e.g., `2026-01-01`).
- `--before`: Include only files with sort timestamp <= ISO-8601 UTC date/time (e.g., `2026-12-31T23:59:59Z`).
- `--hash`: Compute SHA-256 hash for each matching file.
- `-g`, `--graph`: Generate and open an interactive graph of file sizes over time.
- `--graph-output`: Save the interactive Plotly graph to an HTML file without needing a browser.
- `-y`, `--force`: Overwrite existing output file without prompting.
- `-v`, `--verbose`: Enable verbose warning logs for skipped or unreadable files.

## Examples

### Generate a timeline and open an interactive graph

```text
uv run file_timeliner.py "<PATH>" -s mtime -H -d 2 -e .pdf -g
```

This generates a timeline of `.pdf` files up to 2 subdirectories deep, sorted by modification time with ISO-8601 UTC timestamps, and opens an interactive scatter plot of file sizes over time.

### Export a hashed JSONL timeline for a specific time window and save an HTML graph

```text
uv run file_timeliner.py "<PATH>" -s mtime -H --after 2026-01-01 --before 2026-12-31 -e .exe,.dll --hash --format jsonl --graph-output timeline.html -y
```

![Graph of file sizes over time](images/screenshot1.png "Graph of file sizes over time")

![Zoom in to a selected file object](images/screenshot2.png "Zoom in to a selected file object")

## Development

Run the test suite with:

```text
uv run pytest
```

## Contributing

Contributions are welcome! If you find any issues or have suggestions for improvement, please create an issue or submit a pull request.

### License

This project is licensed under the terms of the MIT license.
