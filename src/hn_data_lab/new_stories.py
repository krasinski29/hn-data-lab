"""Collection of the stories created since the last run (ADR-0001).

The API has no "stories since yesterday", so we ask for every ID after the cursor
and keep the stories. Everything up to the cursor was either collected or is in
its list of pending items: that is why moving it never loses a story in silence.
"""

import json
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path

from hn_data_lab.hiring import BLOCK_SIZE, MAX_FAILURES
from hn_data_lab.hn_client import HNClient, HNFetchError, Payload
from hn_data_lab.raw_store import write_items

CURSOR_NAME = "cursor.json"

MARGIN = 100
"""How many IDs we stay behind `maxitem`. The API announces an ID some seconds
before the item is available, and until then it answers `null`. A hundred IDs are
6 to 10 minutes of Hacker News. The next run collects them."""

WRITE_SIZE = 5_000
"""New IDs covered by each write, about 90 seconds of requests: small enough to
lose little if the run dies, large enough not to fill the raw with small files."""


class DamagedCursorError(Exception):
    """The cursor file is there, but we cannot trust what it says."""


@dataclass(frozen=True)
class Cursor:
    """How far the collection got."""

    last_id: int
    """The last ID already covered."""

    pending: tuple[int, ...] = ()
    """IDs up to `last_id` that failed. The next run tries them first."""


@dataclass(frozen=True)
class StoriesResult:
    """What happened up to one write."""

    cursor: Cursor
    """Where the cursor is now, already on the disk."""

    fetched: int
    """Items of every type, not only stories."""

    written: int
    unchanged: int
    failed: dict[int, HNFetchError]
    stopped: bool
    """There were too many failures: the rest was never asked for."""


def load_cursor(raw_dir: Path) -> Cursor | None:
    """The cursor of the last run, or None if there is no file."""
    path = raw_dir / CURSOR_NAME
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        cursor = Cursor(content["last_id"], tuple(content["pending"]))
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as error:
        raise DamagedCursorError(f"{path} is damaged: {error!r}") from error
    if not all(type(item_id) is int for item_id in (cursor.last_id, *cursor.pending)):
        raise DamagedCursorError(f"{path} is damaged: an ID is not a whole number")
    return cursor


def save_cursor(raw_dir: Path, cursor: Cursor) -> None:
    """Replace the cursor file in one step: it is never seen half written."""
    path = raw_dir / CURSOR_NAME
    # The process ID keeps two runs at the same time from sharing the file.
    temp = raw_dir / f".{CURSOR_NAME}.{os.getpid()}.tmp"
    try:
        with open(temp, "w", encoding="utf-8") as file:
            json.dump(asdict(cursor), file)
            file.flush()
            os.fsync(file.fileno())  # or a power cut could leave an empty cursor
        os.replace(temp, path)
    except BaseException:  # Ctrl-C included
        temp.unlink(missing_ok=True)
        raise


def collect_new_stories(
    client: HNClient, raw_dir: Path, cursor: Cursor
) -> Iterator[StoriesResult]:
    """Fetch what was created since the cursor, yielding after each write.

    The cursor is saved after the data. If the run dies in between, the next one
    repeats that part and the raw store drops what it already has.

    With more than MAX_FAILURES new failures the API is down: it stops, and the
    cursor stays before the block where that happened. Items that were already
    pending do not count, or a few that always fail could stop every run.
    """
    new_ids = range(cursor.last_id + 1, client.fetch_max_item() - MARGIN + 1)
    last_id = cursor.last_id
    new_failures = 0
    stopped = False

    # Taken before the first request of each write: an item may be newer than its
    # fetched_at says, never older (ADR-0002).
    fetched_at = datetime.now(UTC)
    retried = client.fetch_items(cursor.pending)
    items, failed = retried.items, retried.failures
    pending = list(failed)

    # With no new ID there is still one write, for the pending items.
    for ids in list(batched(new_ids, WRITE_SIZE)) or [()]:
        for block in batched(ids, BLOCK_SIZE):
            batch = client.fetch_items(block)
            failed.update(batch.failures)
            new_failures += len(batch.failures)
            if new_failures > MAX_FAILURES:
                stopped = True
                break
            items.update(batch.items)
            pending.extend(batch.failures)
            last_id = block[-1]

        result = write_items(_only_stories(items), raw_dir, fetched_at=fetched_at)
        cursor = Cursor(last_id, tuple(sorted(pending)))
        save_cursor(raw_dir, cursor)
        yield StoriesResult(
            cursor=cursor,
            fetched=len(items),
            written=result.written,
            unchanged=result.unchanged,
            failed=failed,
            stopped=stopped,
        )
        if stopped:
            return
        fetched_at, items, failed = datetime.now(UTC), {}, {}


def _only_stories(items: dict[int, Payload | None]) -> dict[int, Payload | None]:
    """The stories, plus what came as `null`: that could have been a story, and
    this far behind `maxitem` it is not just late. The raw keeps the trace."""
    return {
        item_id: item
        for item_id, item in items.items()
        if item is None or item.get("type") == "story"
    }
