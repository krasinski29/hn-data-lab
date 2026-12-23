"""Acceptance tests for KRA-37: raw items in Parquet files that never change.

Everything runs inside pytest's tmp_path, with no network. The files are read
back with DuckDB, the engine dbt-duckdb will use to read the raw in KRA-42.
"""

import fcntl
import hashlib
import json
import os
import threading
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path

import duckdb
import pytest

from hn_data_lab.raw_store import WriteResult, write_items

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


STORY = load("item_story")
COMMENT = load("item_comment")
DELETED = load("item_deleted")
NULL_ID = 9  # an ID the API answered `null` for

T1 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
T2 = T1 + timedelta(days=1)
T3 = T2 + timedelta(days=1)


def canonical(payload):
    """The serialization ADR-0002 fixes. The hash depends on it: it is a contract."""
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def parquet_files(raw_dir):
    return sorted((raw_dir / "items").glob("*.parquet"))


def read_raw(raw_dir):
    """Every row of the raw, as dbt will read it, oldest version first."""
    with duckdb.connect() as con:
        return con.execute(
            "SELECT id, fetched_at, payload_hash, payload"
            " FROM read_parquet($glob) ORDER BY fetched_at, id",
            {"glob": str(raw_dir / "items" / "*.parquet")},
        ).fetchall()


def payloads_of(raw_dir, item_id):
    return [json.loads(row[3]) for row in read_raw(raw_dir) if row[0] == item_id]


def test_writing_the_same_batch_twice_adds_nothing(tmp_path):
    batch = {STORY["id"]: STORY, COMMENT["id"]: COMMENT, DELETED["id"]: DELETED}

    first = write_items(batch, tmp_path, fetched_at=T1)
    second = write_items(batch, tmp_path, fetched_at=T2)

    assert (first.written, first.unchanged) == (3, 0)
    assert second == WriteResult(written=0, unchanged=3, path=None)
    assert parquet_files(tmp_path) == [first.path]
    assert len(read_raw(tmp_path)) == 3


def test_changed_item_gets_a_new_version(tmp_path):
    changed = {**STORY, "score": STORY["score"] + 1}
    write_items({STORY["id"]: STORY}, tmp_path, fetched_at=T1)

    result = write_items({STORY["id"]: changed}, tmp_path, fetched_at=T2)

    assert (result.written, result.unchanged) == (1, 0)
    assert payloads_of(tmp_path, STORY["id"]) == [STORY, changed]


def test_item_back_to_an_older_content_gets_a_new_version(tmp_path):
    """Compared with its latest version, not with any version: A, B, A is 3 rows.

    Otherwise staging, which keeps the latest version, would show B forever. Here
    a comment is killed and then vouched back to life.
    """
    dead = {**COMMENT, "dead": True}
    write_items({COMMENT["id"]: COMMENT}, tmp_path, fetched_at=T1)
    write_items({COMMENT["id"]: dead}, tmp_path, fetched_at=T2)

    result = write_items({COMMENT["id"]: COMMENT}, tmp_path, fetched_at=T3)

    assert result.written == 1
    assert payloads_of(tmp_path, COMMENT["id"]) == [COMMENT, dead, COMMENT]


def test_result_counts_new_versions_and_unchanged_items(tmp_path):
    write_items({STORY["id"]: STORY, COMMENT["id"]: COMMENT}, tmp_path, fetched_at=T1)
    edited = {**COMMENT, "text": COMMENT["text"] + " Edit: typo."}
    batch = {STORY["id"]: STORY, COMMENT["id"]: edited, DELETED["id"]: DELETED}

    result = write_items(batch, tmp_path, fetched_at=T2)

    assert (result.written, result.unchanged) == (2, 1)
    new_rows = [row[0] for row in read_raw(tmp_path) if row[1] == T2]
    assert sorted(new_rows) == sorted([COMMENT["id"], DELETED["id"]])


@pytest.mark.parametrize(
    ("variant", "new_versions"),
    [
        # The client hands over decoded JSON: key order is not part of the content.
        pytest.param(dict(reversed(STORY.items())), 0, id="same keys, other order"),
        # The order of kids is how HN ranks the replies: a new order is new content.
        pytest.param({**STORY, "kids": STORY["kids"][::-1]}, 1, id="kids reordered"),
    ],
)
def test_hash_ignores_key_order_but_not_list_order(tmp_path, variant, new_versions):
    write_items({STORY["id"]: STORY}, tmp_path, fetched_at=T1)

    result = write_items({STORY["id"]: variant}, tmp_path, fetched_at=T2)

    assert result.written == new_versions


def test_null_deleted_and_dead_items_are_stored_as_received(tmp_path):
    # Derived here, so that no fixture keeps the text of a flagged item.
    dead = {**COMMENT, "dead": True}
    batch = {NULL_ID: None, DELETED["id"]: DELETED, COMMENT["id"]: dead}

    result = write_items(batch, tmp_path, fetched_at=T1)

    assert result.written == 3
    stored = {row[0]: row[3] for row in read_raw(tmp_path)}
    assert stored == {
        NULL_ID: "null",
        DELETED["id"]: canonical(DELETED),
        COMMENT["id"]: canonical(dead),
    }


def test_files_follow_the_contract_dbt_will_read(tmp_path):
    """Columns, types and hash of ADR-0002, read the way dbt-duckdb will."""
    story = {**STORY, "title": "Combinador Y, versão café"}  # not ASCII on purpose
    write_items({STORY["id"]: story, NULL_ID: None}, tmp_path, fetched_at=T1)

    with duckdb.connect() as con:
        columns = con.execute(
            "DESCRIBE SELECT * FROM read_parquet($glob)",
            {"glob": str(tmp_path / "items" / "*.parquet")},
        ).fetchall()

    assert [column[:2] for column in columns] == [
        ("id", "BIGINT"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("payload_hash", "VARCHAR"),
        ("payload", "VARCHAR"),
    ]
    rows = read_raw(tmp_path)
    assert {row[0]: row[3] for row in rows} == {
        STORY["id"]: canonical(story),
        NULL_ID: "null",
    }
    assert all(row[1] == T1 for row in rows)
    assert all(row[2] == sha256(row[3]) for row in rows)


def test_batch_without_items_writes_no_file(tmp_path):
    result = write_items({}, tmp_path, fetched_at=T1)

    assert result == WriteResult(written=0, unchanged=0, path=None)
    assert parquet_files(tmp_path) == []


def test_fetched_at_without_timezone_is_refused(tmp_path):
    """A plain datetime.now() is local time: stored as UTC, it would be hours off."""
    with pytest.raises(ValueError, match="timezone"):
        write_items({STORY["id"]: STORY}, tmp_path, fetched_at=datetime(2026, 12, 21))

    assert parquet_files(tmp_path) == []


def test_file_gets_its_final_name_only_when_complete(tmp_path, monkeypatch):
    real_replace = os.replace
    renames = []

    def spy(src, dst):
        src, dst = Path(src), Path(dst)
        with duckdb.connect() as con:
            (rows,) = con.execute(
                "SELECT count(*) FROM read_parquet($path)", {"path": str(src)}
            ).fetchone()
        renames.append(
            {
                "rows already in the temporary file": rows,
                "temporary file visible to readers": fnmatch(src.name, "*.parquet"),
                "same folder, so the rename is atomic": src.parent == dst.parent,
                "final name already taken": dst.exists(),
            }
        )
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)

    result = write_items({STORY["id"]: STORY, COMMENT["id"]: COMMENT}, tmp_path)

    assert renames == [
        {
            "rows already in the temporary file": 2,
            "temporary file visible to readers": False,
            "same folder, so the rename is atomic": True,
            "final name already taken": False,
        }
    ]
    assert parquet_files(tmp_path) == [result.path]


@pytest.mark.parametrize(
    "error",
    [OSError("disk full"), KeyboardInterrupt()],
    ids=["error", "Ctrl-C"],  # Ctrl-C is a BaseException, not an Exception
)
def test_interrupted_write_leaves_no_file_behind(tmp_path, monkeypatch, error):
    def fail(src, dst):
        raise error

    monkeypatch.setattr(os, "replace", fail)

    with pytest.raises(type(error)):
        write_items({STORY["id"]: STORY}, tmp_path, fetched_at=T1)

    # Only the lock file stays: it is never removed, see ADR-0002.
    assert [path.name for path in (tmp_path / "items").iterdir()] == [".lock"]


def test_leftover_of_a_crashed_run_is_removed_by_the_next_write(tmp_path):
    """kill -9 or a power cut skip the cleanup, so the next writer does it."""
    items_dir = tmp_path / "items"
    items_dir.mkdir()
    leftover = items_dir / ".20261220T120000000000Z_0badf00d.parquet.tmp"
    leftover.write_bytes(b"PAR1, then nothing: the run died here")

    write_items({STORY["id"]: STORY}, tmp_path, fetched_at=T1)

    assert not leftover.exists()
    assert len(read_raw(tmp_path)) == 1


def test_simultaneous_writes_of_the_same_batch_do_not_duplicate(tmp_path):
    """The lock makes the second writer wait, and then it sees the first one's file."""
    items_dir = tmp_path / "items"
    items_dir.mkdir()
    batch = {STORY["id"]: STORY, COMMENT["id"]: COMMENT}
    results = []

    def run(fetched_at):
        results.append(write_items(batch, tmp_path, fetched_at=fetched_at))

    writers = [threading.Thread(target=run, args=(when,)) for when in (T1, T2)]
    with open(items_dir / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a third run is in the middle of a write
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join(timeout=0.5)
        assert all(writer.is_alive() for writer in writers), "they must wait"
        assert parquet_files(tmp_path) == []
    # Closing the file released the lock.
    for writer in writers:
        writer.join(timeout=10)

    assert sorted((r.written, r.unchanged) for r in results) == [(0, 2), (2, 0)]
    assert len(read_raw(tmp_path)) == 2
