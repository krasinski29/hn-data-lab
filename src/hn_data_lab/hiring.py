"""Collection of the monthly "Ask HN: Who is hiring?" threads (ADR-0001)."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path

from hn_data_lab.hn_client import HNClient, ItemBatch
from hn_data_lab.raw_store import write_items

HIRING_USER = "whoishiring"
HIRING_TITLE = "Ask HN: Who is hiring?"

BLOCK_SIZE = 100
"""IDs asked at once. We only notice that the API is down between blocks."""

MAX_FAILURES = 20
"""Failures we accept in a run. Each one already went through all the retries,
so more than this means the API is down, not that an item is unlucky."""


class ThreadsNotFoundError(Exception):
    """The user has fewer hiring threads than we want."""


@dataclass(frozen=True)
class ThreadResult:
    """What happened to one thread."""

    thread_id: int
    title: str
    kids: int
    """First-level comments the thread says it has."""

    first_level: int
    """How many of them we got."""

    fetched: int
    written: int
    unchanged: int
    failed: list[int]
    stopped: bool
    """There were too many failures: part of the thread was never asked for."""


def find_hiring_threads(client: HNClient, count: int) -> list[int]:
    """The IDs of the `count` most recent hiring threads, newest first.

    The same user also posts "Who wants to be hired?", so the title decides. If
    a post cannot be fetched we cannot tell what it is, and HNFetchError goes up:
    skipping it could silently leave a month out.
    """
    user = client.fetch_user(HIRING_USER) or {}
    newest_first = sorted(user.get("submitted", []), reverse=True)
    found: list[int] = []
    # The user has posted at most three threads a month.
    for block in batched(newest_first, 3 * count):
        batch = client.fetch_items(block)
        for item_id in block:
            if item_id in batch.failures:
                raise batch.failures[item_id]
            item = batch.items[item_id] or {}
            if item.get("title", "").startswith(HIRING_TITLE):
                found.append(item_id)
            if len(found) == count:
                return found
    raise ThreadsNotFoundError(
        f"found only {len(found)} of the {count} hiring threads wanted"
    )


def walk_tree(
    client: HNClient, root_id: int, *, max_failures: int = MAX_FAILURES
) -> ItemBatch:
    """Fetch an item and everything below it, one level at a time.

    Deleted and dead comments are walked too, because they can have replies. The
    replies to an item that failed stay unknown. With more than `max_failures`
    failures it gives up and returns what it has.
    """
    tree = ItemBatch(items={}, failures={})
    level = [root_id]
    while level:
        next_level: list[int] = []
        for block in batched(level, BLOCK_SIZE):
            batch = client.fetch_items(block)
            tree.items.update(batch.items)
            tree.failures.update(batch.failures)
            if len(tree.failures) > max_failures:
                return tree
            for item in batch.items.values():
                next_level.extend((item or {}).get("kids", []))
        level = next_level
    return tree


def collect_threads(
    client: HNClient, raw_dir: Path, thread_ids: Iterable[int]
) -> Iterator[ThreadResult]:
    """Fetch and store the threads one by one, yielding each result as it is done.

    Each thread is one write: small enough to lose little if the run dies, large
    enough not to fill the raw with small files (ADR-0002). It stops after the
    thread in which the failures of the whole run go over MAX_FAILURES.
    """
    failures_left = MAX_FAILURES
    for thread_id in thread_ids:
        # Taken before the first request: an item may be newer than its
        # fetched_at says, never older.
        fetched_at = datetime.now(UTC)
        tree = walk_tree(client, thread_id, max_failures=failures_left)
        result = write_items(tree.items, raw_dir, fetched_at=fetched_at)

        failures_left -= len(tree.failures)
        stopped = failures_left < 0
        thread = tree.items.get(thread_id) or {}
        kids = thread.get("kids", [])
        yield ThreadResult(
            thread_id=thread_id,
            title=thread.get("title", "(no title)"),
            kids=len(kids),
            first_level=sum(kid in tree.items for kid in kids),
            fetched=len(tree.items),
            written=result.written,
            unchanged=result.unchanged,
            failed=sorted(tree.failures),
            stopped=stopped,
        )
        if stopped:
            return
