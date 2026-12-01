"""Parse one bronze gzip on the Spark worker that opens the file."""

from __future__ import annotations

import gzip
import zlib

from catalog.parse import RejectedEvent, parse_line


def parse_hour_spec(spec: tuple) -> list[tuple]:
    """Return tagged rows for one hour: event, quarantine, or a read error."""
    path, source_path, archive_hour, ingested_at = spec
    rows: list[tuple] = []
    line_no = 0
    try:
        with gzip.open(path, "rb") as handle:
            for raw in handle:
                line_no += 1
                if raw.endswith(b"\n"):
                    raw = raw[:-1]
                if raw.endswith(b"\r"):
                    raw = raw[:-1]
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    rows.append(
                        (
                            "q",
                            "malformed_json",
                            source_path,
                            archive_hour,
                            line_no,
                            raw.decode("utf-8", "replace")[:500],
                        )
                    )
                    continue
                parsed = parse_line(
                    text,
                    archive_hour=archive_hour,
                    ingested_at=ingested_at,
                    source_path=source_path,
                    line_no=line_no,
                )
                if parsed is None:
                    continue
                if isinstance(parsed, RejectedEvent):
                    rows.append(("q",) + parsed.to_row())
                else:
                    rows.append(("e",) + parsed.to_row())
    except (OSError, EOFError, zlib.error, gzip.BadGzipFile) as exc:
        return [("err", f"cannot read archive {path}: {exc}")]
    return rows


def is_event_row(row: tuple) -> bool:
    return row[0] == "e"


def is_reject_row(row: tuple) -> bool:
    return row[0] == "q"


def is_error_row(row: tuple) -> bool:
    return row[0] == "err"


def row_values(row: tuple) -> tuple:
    return row[1:]
