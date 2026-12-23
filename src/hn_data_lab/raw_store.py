"""Raw store: Hacker News items in Parquet files that are never changed.

An item gets a new row only when its payload differs from its latest version, so
writing the same batch twice adds nothing (ADR-0001). Layout, schema, hash and
locking are fixed by ADR-0002.
"""

import fcntl
import hashlib
import json
import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from hn_data_lab.hn_client import Payload

ITEMS_DIR = "items"
LOCK_NAME = ".lock"
TEMP_SUFFIX = ".tmp"


@dataclass(frozen=True)
class WriteResult:
    """What one call to write_items did."""

    written: int
    """New versions written."""

    unchanged: int
    """Items skipped: their hash is the one of their latest version."""

    path: Path | None
    """The file written, or None when nothing was new."""


def write_items(
    items: Mapping[int, Payload | None],
    raw_dir: Path,
    *,
    fetched_at: datetime | None = None,
) -> WriteResult:
    """Write the items that changed since their latest version, as one new file.

    `items` is `ItemBatch.items`: None means the API answered `null`, which is
    data and is stored too. `fetched_at` is when the batch was fetched and needs
    a timezone; it defaults to now. Only one call writes at a time, even across
    processes: the others wait.
    """
    if fetched_at is None:
        fetched_at = datetime.now(UTC)
    elif fetched_at.utcoffset() is None:
        raise ValueError("fetched_at needs a timezone, such as datetime.now(UTC)")

    payloads = {item_id: _canonical_json(item) for item_id, item in items.items()}
    hashes = {item_id: _sha256(text) for item_id, text in payloads.items()}

    items_dir = Path(raw_dir) / ITEMS_DIR
    items_dir.mkdir(parents=True, exist_ok=True)
    # In memory: the ingestion never opens the .duckdb file (ADR-0001).
    with _exclusive_lock(items_dir), duckdb.connect() as con:
        con.execute("SET TimeZone = 'UTC'")
        _remove_leftovers(items_dir)
        latest = _latest_hashes(con, items_dir, list(hashes))
        new_ids = sorted(i for i, digest in hashes.items() if latest.get(i) != digest)
        unchanged = len(hashes) - len(new_ids)
        if not new_ids:
            return WriteResult(written=0, unchanged=unchanged, path=None)
        rows = [(i, hashes[i], payloads[i]) for i in new_ids]
        path = _write_file(con, items_dir, fetched_at.astimezone(UTC), rows)
    return WriteResult(written=len(new_ids), unchanged=unchanged, path=path)


def _canonical_json(payload: Payload | None) -> str:
    """Same content, same text: sorted keys and no spaces. None becomes `null`.

    The hash is taken over this text, so changing it would give every item a
    false new version: it is a contract (ADR-0002).
    """
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@contextmanager
def _exclusive_lock(items_dir: Path) -> Iterator[None]:
    """Wait until no other writer holds the lock, then hold it.

    flock, not a lock file created and deleted by hand: the kernel releases it
    when the process dies, even on kill -9, so it never gets stuck. Closing the
    file releases it too. The file itself is never deleted.
    """
    with open(items_dir / LOCK_NAME, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _remove_leftovers(items_dir: Path) -> None:
    """Delete what a run that died mid-write left. Safe only under the lock."""
    for leftover in items_dir.glob(f".*.parquet{TEMP_SUFFIX}"):
        leftover.unlink()


def _latest_hashes(
    con: duckdb.DuckDBPyConnection, items_dir: Path, item_ids: list[int]
) -> dict[int, str]:
    """The hash of the latest version of each item that is already in the raw."""
    files = sorted(str(path) for path in items_dir.glob("*.parquet"))
    if not files or not item_ids:
        return {}
    # Parquet stores each column apart: this reads id, fetched_at and the hash,
    # never the payload.
    rows = con.execute(
        """
        SELECT id, arg_max(payload_hash, fetched_at)
        FROM read_parquet($files)
        WHERE id IN (SELECT unnest($ids::BIGINT[]))
        GROUP BY id
        """,
        {"files": files, "ids": item_ids},
    ).fetchall()
    return dict(rows)


def _write_file(
    con: duckdb.DuckDBPyConnection,
    items_dir: Path,
    fetched_at: datetime,
    rows: list[tuple[int, str, str]],
) -> Path:
    """Write the rows to a temporary file and give it its final name when complete.

    Readers look for *.parquet, so they never see the temporary file. The rename
    is atomic because both names are in the same folder.
    """
    name = f"{fetched_at:%Y%m%dT%H%M%S%fZ}_{uuid.uuid4().hex[:8]}.parquet"
    path = items_dir / name
    temp = items_dir / f".{name}{TEMP_SUFFIX}"
    ids, hashes, payloads = (list(column) for column in zip(*rows, strict=True))
    try:
        con.execute(
            """
            COPY (
                SELECT
                    unnest($ids::BIGINT[]) AS id,
                    $fetched_at::TIMESTAMPTZ AS fetched_at,
                    unnest($hashes::VARCHAR[]) AS payload_hash,
                    unnest($payloads::VARCHAR[]) AS payload
                ORDER BY id
            ) TO $temp (FORMAT parquet, COMPRESSION zstd)
            """,
            {
                "ids": ids,
                "fetched_at": fetched_at,
                "hashes": hashes,
                "payloads": payloads,
                "temp": str(temp),
            },
        )
        _fsync(temp)  # the data reaches the disk before the final name points to it
        os.replace(temp, path)
    except BaseException:  # Ctrl-C included
        temp.unlink(missing_ok=True)
        raise
    _fsync(items_dir)  # and the rename too, before the caller moves its cursor
    return path


def _fsync(path: Path) -> None:
    """Push a file, or a folder's list of names, from the OS cache to the disk."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
