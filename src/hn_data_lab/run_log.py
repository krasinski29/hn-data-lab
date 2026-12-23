"""Log of the runs, one JSON object per line: how each one started and ended.

The summary on the terminal is gone when the window closes. This file stays, so a
run that failed can be understood later. It has IDs, counts and error messages,
never the text of an item.
"""

import json
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from hn_data_lab.new_stories import Cursor

LOG_NAME = "runs.jsonl"


@dataclass
class RunReport:
    """How the run ended: a crash, unless the command gets to say otherwise."""

    cursor: Cursor | None
    outcome: Literal["ok", "failures", "stopped", "refused", "crashed"] = "crashed"
    exit_code: int | None = None
    """None in a crash: the command never got to choose one."""

    error: str | None = None
    new_stories: dict[str, Any] | None = None
    """The counts of this step. Each step of the command has its own field, so a
    new step does not change the lines that are already there."""


@contextmanager
def log_run(raw_dir: Path, command: str, cursor: Cursor | None) -> Iterator[RunReport]:
    """Write a line now and another at the end, with what the caller reported.

    Ctrl-C and unexpected errors still get their end line. After a `kill -9` or a
    power cut nothing can be written: a start with no end is the trace, and `pid`
    tells it from a run that is still going.
    """
    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}_{uuid.uuid4().hex[:8]}"
    report = RunReport(cursor)
    start = {
        "command": command,
        "pid": os.getpid(),
        "cursor": cursor and asdict(cursor),
    }
    _append(raw_dir, "start", run_id, start)
    try:
        yield report
    except BaseException as error:  # Ctrl-C included
        report.error = report.error or repr(error)
        raise
    finally:
        _append(raw_dir, "end", run_id, asdict(report))


def _append(raw_dir: Path, event: str, run_id: str, fields: dict[str, Any]) -> None:
    now = datetime.now(UTC).isoformat()
    line = json.dumps({"event": event, "run_id": run_id, "at": now, **fields})
    with open(raw_dir / LOG_NAME, "a", encoding="utf-8") as log:
        log.write(f"{line}\n")
        log.flush()
        os.fsync(log.fileno())
