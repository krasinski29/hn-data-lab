"""Acceptance tests for KRA-39: `hn-lab daily` collects the new stories.

They run the whole command against a fake API and look only at what it leaves on
the disk, prints and returns. No network, no real wait, and every item is made up.

The IDs used all over: the first run finds `maxitem` at 1000 and puts the cursor
there. By the next run it is 1350. The command stays 100 IDs behind it, so that
run covers 1001 to 1250.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import duckdb
import httpx
import pytest

from hn_data_lab.cli import main
from hn_data_lab.hn_client import HNClient

DEAD, DELETED, JOB = 1030, 1040, 1055


def make_item(item_id):
    """Every tenth ID is a story. The others are comments, and one is a job."""
    if item_id == JOB:
        return {"id": item_id, "type": "job", "title": f"Title of {item_id}"}
    if item_id % 10:
        return {"id": item_id, "type": "comment", "parent": 1, "text": "Nice"}
    if item_id == DELETED:
        return {"id": item_id, "type": "story", "deleted": True}
    story = {"id": item_id, "type": "story", "title": f"Title of {item_id}"}
    return story | {"dead": True} if item_id == DEAD else story


def stories(first, last):
    """The IDs of the stories from `first` to `last`, both included."""
    return [i for i in range(first, last + 1) if i % 10 == 0]


class FakeAPI:
    """Answers items and maxitem. What is in `failing` always gets a 500."""

    def __init__(self):
        self.max_item = 1000
        self.nulls = set()
        self.failing = set()
        self.on_request = lambda key: None
        self.requests = []  # (what was asked, when)

    def __call__(self, request):
        name = PurePosixPath(request.url.path).stem
        key = int(name) if name.isdigit() else name
        self.requests.append((key, datetime.now(UTC)))
        self.on_request(key)
        if key in self.failing:
            return httpx.Response(500)
        if key == "maxitem":
            return httpx.Response(200, text=str(self.max_item))
        payload = None if key in self.nulls else make_item(key)
        return httpx.Response(200, text=json.dumps(payload))

    @property
    def asked(self):
        """The item IDs asked for, repeated ones included."""
        return sorted(key for key, _ in self.requests if key != "maxitem")


class Killed(BaseException):
    """The process dies here. Not an Exception, so no `except Exception` hides it."""


@pytest.fixture(autouse=True)
def api(monkeypatch):
    """Every HNClient talks to the fake API, wherever the code creates it."""
    fake = FakeAPI()
    original_init = HNClient.__init__

    def init(self, **options):
        options["transport"] = httpx.MockTransport(fake)
        original_init(self, **options)

    monkeypatch.setattr(HNClient, "__init__", init)
    monkeypatch.setattr("hn_data_lab.hn_client.time.sleep", lambda seconds: None)
    return fake


@pytest.fixture
def raw_dir(tmp_path):
    return tmp_path / "raw"  # does not exist yet


@pytest.fixture
def started(api, raw_dir, capsys):
    """The first run is done and 350 items were created since."""
    assert daily(raw_dir, "--init") == 0
    api.max_item = 1350
    api.requests.clear()
    capsys.readouterr()


@pytest.fixture
def small_writes(monkeypatch):
    """Write every 200 IDs, to see several writes without thousands of items."""
    monkeypatch.setattr("hn_data_lab.new_stories.WRITE_SIZE", 200)


def daily(raw_dir, *options):
    """Run the command and return its exit code, however it exits."""
    try:
        return main(["daily", "--raw-dir", str(raw_dir), *options])
    except SystemExit as exit_:
        return exit_.code


def read_raw(raw_dir):
    """Every row of the raw, as (id, fetched_at, payload)."""
    if not list(raw_dir.glob("items/*.parquet")):
        return []
    with duckdb.connect() as con:
        rows = con.execute(
            "SELECT id, fetched_at, payload FROM read_parquet($glob)",
            {"glob": str(raw_dir / "items" / "*.parquet")},
        ).fetchall()
    return [(item_id, at, json.loads(payload)) for item_id, at, payload in rows]


def stored_ids(raw_dir):
    return sorted(item_id for item_id, _, _ in read_raw(raw_dir))


def read_cursor(raw_dir):
    return json.loads((raw_dir / "cursor.json").read_text())


def cursor_at(last_id, *pending):
    return {"last_id": last_id, "pending": list(pending)}


def read_log(raw_dir):
    return [json.loads(line) for line in (raw_dir / "runs.jsonl").open()]


# --- The first run ---------------------------------------------------------


def test_first_run_only_writes_the_cursor(api, raw_dir):
    assert daily(raw_dir, "--init") == 0

    assert read_cursor(raw_dir) == cursor_at(1000)
    assert stored_ids(raw_dir) == []
    assert api.asked == []


@pytest.mark.usefixtures("started")
def test_init_never_replaces_a_cursor(api, raw_dir, capsys):
    """It would skip everything between the old cursor and now."""
    assert daily(raw_dir, "--init") == 2

    assert "cursor.json" in capsys.readouterr().err
    assert read_cursor(raw_dir) == cursor_at(1000)
    assert api.requests == []


# --- The interval ----------------------------------------------------------


@pytest.mark.usefixtures("started")
def test_second_run_stores_the_stories_created_in_between(api, raw_dir):
    assert daily(raw_dir) == 0

    assert stored_ids(raw_dir) == stories(1001, 1250)
    # As the API sent them, dead and deleted included.
    assert all(payload == make_item(i) for i, _, payload in read_raw(raw_dir))
    assert api.asked == list(range(1001, 1251))
    assert read_cursor(raw_dir) == cursor_at(1250)
    # One file for the whole run, and nothing temporary left behind.
    assert len(list(raw_dir.glob("items/*.parquet"))) == 1
    assert {p.name for p in raw_dir.iterdir()} == {"items", "cursor.json", "runs.jsonl"}


@pytest.mark.usefixtures("started")
def test_item_too_recent_to_be_available_is_not_lost(api, raw_dir):
    """The API answers `null` for some seconds after an item is created."""
    api.nulls = set(range(1320, 1351))
    assert daily(raw_dir) == 0

    api.nulls = set()
    api.max_item = 1500
    assert daily(raw_dir) == 0

    assert stored_ids(raw_dir) == stories(1001, 1400)
    assert api.asked == list(range(1001, 1401))  # no gap, and no ID asked twice


@pytest.mark.usefixtures("started")
def test_cursor_never_goes_back(api, raw_dir):
    """Run again right away: maxitem minus the margin is behind the cursor."""
    api.max_item = 1050

    assert daily(raw_dir) == 0

    assert read_cursor(raw_dir) == cursor_at(1000)
    assert api.asked == []


@pytest.mark.usefixtures("started")
def test_null_older_than_the_margin_is_stored(api, raw_dir):
    """We cannot tell if it was a story, so the raw keeps the trace."""
    api.nulls = {1015}

    assert daily(raw_dir) == 0

    assert stored_ids(raw_dir) == sorted([1015, *stories(1001, 1250)])
    assert [p for i, _, p in read_raw(raw_dir) if i == 1015] == [None]


@pytest.mark.usefixtures("started", "small_writes")
def test_fetched_at_is_when_the_collection_of_that_write_started(api, raw_dir):
    """An item may be newer than its fetched_at says, never older (ADR-0002)."""
    api.max_item = 1500  # two writes: 1001 to 1200 and 1201 to 1400

    daily(raw_dir)

    rows = read_raw(raw_dir)
    for first, last in ((1001, 1200), (1201, 1400)):
        stamps = {at for item_id, at, _ in rows if first <= item_id <= last}
        times = [at for key, at in api.requests if key in range(first, last + 1)]
        assert len(stamps) == 1
        assert stamps.pop() <= min(times)
    assert len({at for _, at, _ in rows}) == 2


# --- Interrupted runs ------------------------------------------------------


@pytest.mark.usefixtures("started")
def test_dying_between_the_data_and_the_cursor_loses_and_repeats_nothing(
    raw_dir, monkeypatch
):
    """The worst moment to die: the stories are stored, the cursor is still old."""
    real_replace = os.replace

    def replace(source, target):
        if Path(target).name == "cursor.json":
            raise Killed
        real_replace(source, target)

    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(os, "replace", replace)
        daily(raw_dir)
    assert stored_ids(raw_dir) == stories(1001, 1250)  # the data came first
    assert read_cursor(raw_dir) == cursor_at(1000)

    assert daily(raw_dir) == 0

    assert stored_ids(raw_dir) == stories(1001, 1250)
    assert read_cursor(raw_dir) == cursor_at(1250)


def press_ctrl_c_at(item_id):
    def on_request(key):
        if key == item_id:
            raise KeyboardInterrupt

    return on_request


@pytest.mark.usefixtures("started", "small_writes")
def test_run_interrupted_midway_continues_from_the_last_write(api, raw_dir):
    api.max_item = 1700
    api.on_request = press_ctrl_c_at(1450)
    with pytest.raises(KeyboardInterrupt):
        daily(raw_dir)
    assert stored_ids(raw_dir) == stories(1001, 1400)
    assert read_cursor(raw_dir) == cursor_at(1400)

    api.on_request = lambda key: None
    api.requests.clear()
    assert daily(raw_dir) == 0

    assert api.asked == list(range(1401, 1601))
    assert stored_ids(raw_dir) == stories(1001, 1600)


# --- Failures --------------------------------------------------------------


@pytest.mark.usefixtures("started")
def test_failed_item_is_reported_and_the_next_run_gets_it(api, raw_dir, capsys):
    api.failing = {1020}

    assert daily(raw_dir) == 1

    assert "failed: 1 (1020)" in capsys.readouterr().out
    assert stored_ids(raw_dir) == [i for i in stories(1001, 1250) if i != 1020]
    assert read_cursor(raw_dir) == cursor_at(1250, 1020)

    api.failing = set()
    api.requests.clear()
    assert daily(raw_dir) == 0

    assert api.asked == [1020]
    assert stored_ids(raw_dir) == stories(1001, 1250)
    assert read_cursor(raw_dir) == cursor_at(1250)


@pytest.mark.usefixtures("started")
def test_item_that_always_fails_does_not_hold_the_collection(api, raw_dir):
    api.failing = {1020}
    daily(raw_dir)
    api.max_item = 1500
    api.requests.clear()

    assert daily(raw_dir) == 1

    # Of what was already covered, only the pending item is asked for again.
    assert set(api.asked) == {1020, *range(1251, 1401)}
    assert stored_ids(raw_dir) == [i for i in stories(1001, 1400) if i != 1020]
    assert read_cursor(raw_dir) == cursor_at(1400, 1020)


@pytest.mark.usefixtures("started")
def test_stops_early_when_the_api_goes_down(api, raw_dir, capsys):
    """Retrying every item of the interval could take hours."""
    api.max_item = 5000
    api.failing = {1005, *range(1120, 5000)}  # an unlucky item, then the outage

    assert daily(raw_dir) == 1

    assert "Stopped early" in capsys.readouterr().out
    assert max(api.asked) <= 1200
    # What was complete is kept. The outage is not a list of pending items: the
    # cursor stays before it.
    assert stored_ids(raw_dir) == stories(1001, 1100)
    assert read_cursor(raw_dir) == cursor_at(1100, 1005)

    api.max_item = 1350
    api.failing = set()
    assert daily(raw_dir) == 0

    assert stored_ids(raw_dir) == stories(1001, 1250)
    assert read_cursor(raw_dir) == cursor_at(1250)


@pytest.mark.usefixtures("started")
def test_api_down_from_the_start_changes_nothing(api, raw_dir, capsys):
    api.failing = {"maxitem"}

    assert daily(raw_dir) == 1

    assert "maxitem" in capsys.readouterr().err
    assert read_cursor(raw_dir) == cursor_at(1000)
    assert api.asked == []


def test_api_down_on_the_first_run_leaves_no_cursor(api, raw_dir):
    api.failing = {"maxitem"}

    assert daily(raw_dir, "--init") == 1

    assert not (raw_dir / "cursor.json").exists()


# --- Lost cursor -----------------------------------------------------------


@pytest.mark.usefixtures("started")
def test_refuses_to_guess_when_the_cursor_is_gone(api, raw_dir, capsys):
    """As after restoring a backup without it. Starting over from now would leave
    a gap that nobody notices."""
    daily(raw_dir)
    (raw_dir / "cursor.json").unlink()
    api.max_item = 9000
    api.requests.clear()
    capsys.readouterr()

    assert daily(raw_dir) == 2

    message = capsys.readouterr().err
    assert "cursor.json" in message
    assert "--init" in message  # the way out when it really is the first run
    assert api.requests == []
    assert stored_ids(raw_dir) == stories(1001, 1250)
    assert not (raw_dir / "cursor.json").exists()


@pytest.mark.usefixtures("started")
@pytest.mark.parametrize(
    "content",
    ["", '{"last_id": 10', '{"pending": []}', '{"last_id": "1000", "pending": []}'],
    ids=["empty", "cut short", "no last_id", "last_id is text"],
)
def test_refuses_a_damaged_cursor(api, raw_dir, capsys, content):
    (raw_dir / "cursor.json").write_text(content)

    assert daily(raw_dir) == 2

    assert "cursor.json" in capsys.readouterr().err
    assert api.requests == []
    assert (raw_dir / "cursor.json").read_text() == content  # left for us to look


def test_a_mistyped_folder_is_not_created(raw_dir, capsys):
    assert daily(raw_dir) == 2

    assert str(raw_dir) in capsys.readouterr().err
    assert not raw_dir.exists()


def test_refuses_to_run_outside_the_project(api, tmp_path, monkeypatch, capsys):
    """Without --raw-dir, the folder is found the same way `backfill` does it."""
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as refusal:
        main(["daily", "--init"])

    assert refusal.value.code == 2
    assert "hn-data-lab" in capsys.readouterr().err
    assert api.requests == []
    assert list(tmp_path.iterdir()) == []


# --- Summary ---------------------------------------------------------------


@pytest.mark.usefixtures("started")
def test_summary_shows_the_counts_and_the_cursor(raw_dir, capsys):
    daily(raw_dir)

    out = capsys.readouterr().out
    assert "fetched: 250" in out
    assert "written: 25" in out
    assert "failed: 0" in out
    assert "cursor: 1000 -> 1250" in out


# --- The log of the runs ---------------------------------------------------


@pytest.mark.usefixtures("started")
def test_each_run_adds_a_start_and_an_end_to_the_log(raw_dir):
    before = (raw_dir / "runs.jsonl").read_text()

    daily(raw_dir)

    after = (raw_dir / "runs.jsonl").read_text()
    assert after.startswith(before)  # old lines are never touched
    assert "Title" not in after  # what people wrote stays in the raw

    init_start, init_end, start, end = read_log(raw_dir)
    assert (init_start["event"], init_end["event"]) == ("start", "end")
    assert init_start["command"] == "daily --init"
    assert (init_end["outcome"], init_end["exit_code"]) == ("ok", 0)
    assert init_end["cursor"] == cursor_at(1000)

    assert (start["event"], end["event"]) == ("start", "end")
    assert start["command"] == "daily"
    assert start["cursor"] == cursor_at(1000)
    assert (end["outcome"], end["exit_code"]) == ("ok", 0)
    assert end["cursor"] == cursor_at(1250)
    assert end["new_stories"] == {
        "fetched": 250,
        "written": 25,
        "unchanged": 0,
        "failed": {},
    }
    assert init_start["run_id"] == init_end["run_id"]
    assert start["run_id"] == end["run_id"] != init_end["run_id"]
    started_at, ended_at = (datetime.fromisoformat(e["at"]) for e in (start, end))
    assert started_at.utcoffset() is not None
    assert started_at <= ended_at


@pytest.mark.usefixtures("started")
def test_log_says_why_each_item_failed(api, raw_dir):
    api.failing = {1020}

    daily(raw_dir)

    end = read_log(raw_dir)[-1]
    assert (end["outcome"], end["exit_code"]) == ("failures", 1)
    assert end["cursor"] == cursor_at(1250, 1020)
    assert list(end["new_stories"]["failed"]) == ["1020"]
    assert "500" in end["new_stories"]["failed"]["1020"]


@pytest.mark.usefixtures("started")
def test_log_tells_an_outage_from_a_failed_item(api, raw_dir):
    api.failing = set(range(1120, 1351))

    daily(raw_dir)

    end = read_log(raw_dir)[-1]
    assert (end["outcome"], end["exit_code"]) == ("stopped", 1)
    assert end["cursor"] == cursor_at(1100)
    assert len(end["new_stories"]["failed"]) > 20


@pytest.mark.usefixtures("started")
def test_log_of_a_run_that_could_not_even_read_maxitem(api, raw_dir):
    api.failing = {"maxitem"}

    daily(raw_dir)

    end = read_log(raw_dir)[-1]
    assert (end["outcome"], end["exit_code"]) == ("stopped", 1)
    assert "maxitem" in end["error"]


@pytest.mark.usefixtures("started")
def test_start_is_in_the_log_before_the_first_request(api, raw_dir):
    """A killed process writes nothing more: a start with no end is the trace."""
    last_lines = []
    api.on_request = lambda key: last_lines.append(read_log(raw_dir)[-1])

    daily(raw_dir)

    first = last_lines[0]
    assert first["event"] == "start"
    assert first["cursor"] == cursor_at(1000)
    assert first["pid"] == os.getpid()  # to check if it is still running


@pytest.mark.usefixtures("started", "small_writes")
def test_log_of_a_run_stopped_with_ctrl_c(api, raw_dir):
    api.max_item = 1700
    api.on_request = press_ctrl_c_at(1450)

    with pytest.raises(KeyboardInterrupt):
        daily(raw_dir)

    end = read_log(raw_dir)[-1]
    assert (end["event"], end["outcome"]) == ("end", "crashed")
    assert "KeyboardInterrupt" in end["error"]
    assert end["cursor"] == cursor_at(1400)  # how far it got


def test_log_of_a_refused_run(raw_dir):
    raw_dir.mkdir()

    daily(raw_dir)

    start, end = read_log(raw_dir)
    assert start["cursor"] is None
    assert (end["outcome"], end["exit_code"]) == ("refused", 2)
    assert "cursor.json" in end["error"]
