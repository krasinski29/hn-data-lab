"""Acceptance tests for KRA-38: `hn-lab backfill` collects the hiring threads.

They run the whole command against a fake API and read the raw back with DuckDB,
so they say nothing about how the code is split inside. No network, no real wait,
and every text here is made up: none comes from an item deleted on Hacker News.
"""

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import PurePosixPath

import duckdb
import httpx
import pytest

from hn_data_lab.cli import main
from hn_data_lab.hn_client import HNClient

NEWEST = 13  # the fake user posted for 13 months, one more than the command wants


def hiring_id(month):
    return month * 1000 + 1


def tree_ids(month):
    """Every item of that month's thread, the thread itself included."""
    return {month * 1000 + n for n in (1, 10, 11, 12, 13, 20, 21, 30)}


def make_items(month):
    """One month: a "Who is hiring?" thread and the one we do not want.

    hiring thread (1)
    ├── comment (10)
    │   └── reply (11)
    │       ├── reply (12)
    │       └── the API answers `null` (13)
    ├── deleted comment (20)
    │   └── reply (21)
    └── dead comment (30)
    """
    base = month * 1000

    def story(item_id, title, kids):
        return {
            "id": item_id,
            "type": "story",
            "by": "whoishiring",
            "title": f"Ask HN: {title} (Month {month})",
            "kids": kids,
        }

    def comment(n, parent, **fields):
        return {"id": base + n, "type": "comment", "parent": base + parent, **fields}

    items = [
        story(base, "Who wants to be hired?", [base + 90]),
        comment(90, 0, by="ana", text="Hire me"),
        story(base + 1, "Who is hiring?", [base + 10, base + 20, base + 30]),
        comment(10, 1, by="acme", text="Data engineer", kids=[base + 11]),
        comment(11, 10, by="bia", text="Remote?", kids=[base + 12, base + 13]),
        comment(12, 11, by="acme", text="Yes"),
        comment(20, 1, deleted=True, kids=[base + 21]),
        comment(21, 20, by="caio", text="Is it still open?"),
        comment(30, 1, by="spam", text="Buy now", dead=True),
    ]
    return {item["id"]: item for item in items} | {base + 13: None}


class FakeAPI:
    """Answers items and the user. What is in `failing` always gets a 500."""

    def __init__(self):
        self.items = {}
        for month in range(1, NEWEST + 1):
            self.items |= make_items(month)
        self.failing = set()
        self.requests = []  # (what was asked, when)

    def __call__(self, request):
        name = PurePosixPath(request.url.path).stem
        key = int(name) if name.isdigit() else name
        self.requests.append((key, datetime.now(UTC)))
        if key in self.failing:
            return httpx.Response(500)
        if key == "whoishiring":
            stories = [i for i, p in self.items.items() if p and p["type"] == "story"]
            user = {"id": key, "submitted": sorted(stories, reverse=True)}
            return httpx.Response(200, json=user)
        # Not json=: httpx turns json=None into an empty body, and the API says `null`.
        return httpx.Response(200, text=json.dumps(self.items[key]))

    @property
    def asked(self):
        return {key for key, _ in self.requests}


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


def backfill(raw_dir, *options):
    return main(["backfill", "--raw-dir", str(raw_dir), *options])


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


# --- The 12 threads, every level -------------------------------------------


def test_stores_the_12_most_recent_hiring_threads_with_every_level(api, tmp_path):
    """Exactly those trees: not the 13th thread, not "Who wants to be hired?"."""
    expected = set().union(*(tree_ids(month) for month in range(2, NEWEST + 1)))

    assert backfill(tmp_path) == 0

    assert stored_ids(tmp_path) == sorted(expected)
    # As the API sent them, deleted, dead and null included.
    assert all(payload == api.items[i] for i, _, payload in read_raw(tmp_path))


def test_first_level_comments_match_the_kids_of_each_thread(tmp_path):
    backfill(tmp_path)

    payloads = [payload for _, _, payload in read_raw(tmp_path) if payload]
    comments_by_parent = Counter(p["parent"] for p in payloads if "parent" in p)
    threads = [p for p in payloads if p["type"] == "story"]
    assert len(threads) == 12
    for thread in threads:
        assert comments_by_parent[thread["id"]] == len(thread["kids"])


@pytest.mark.parametrize(
    ("failing", "options", "message"),
    [
        (set(), ["--threads", "14"], "13"),
        ({hiring_id(NEWEST)}, [], str(hiring_id(NEWEST))),
        ({"whoishiring"}, [], "whoishiring"),
    ],
    ids=["fewer threads than asked", "a post cannot be fetched", "no user"],
)
def test_stores_nothing_when_it_cannot_tell_which_threads(
    api, tmp_path, capsys, failing, options, message
):
    """Better no backfill than one that is silently missing a month."""
    api.failing = failing

    assert backfill(tmp_path, *options) == 1

    assert message in capsys.readouterr().err
    assert stored_ids(tmp_path) == []


# --- Running again ---------------------------------------------------------


def test_second_run_adds_nothing(tmp_path, capsys):
    def snapshot():
        return {path: path.read_bytes() for path in tmp_path.glob("items/*.parquet")}

    backfill(tmp_path)
    before = snapshot()
    capsys.readouterr()

    assert backfill(tmp_path) == 0

    assert before
    assert snapshot() == before
    assert "written: 0" in capsys.readouterr().out


def test_fetched_at_is_when_the_collection_of_that_thread_started(api, tmp_path):
    """An item may be newer than its fetched_at says, never older."""
    backfill(tmp_path, "--threads", "2")

    rows = read_raw(tmp_path)
    for month in (NEWEST, NEWEST - 1):
        ids = tree_ids(month)
        stamps = {at for item_id, at, _ in rows if item_id in ids}
        first_comment = min(
            at for key, at in api.requests if key in ids - {hiring_id(month)}
        )
        assert len(stamps) == 1
        assert stamps.pop() <= first_comment
    assert len({at for _, at, _ in rows}) == 2  # one per thread, not one per run


# --- Summary, failures and exit code ---------------------------------------


def test_summary_counts_the_items_of_the_run(tmp_path, capsys):
    assert backfill(tmp_path) == 0

    out = capsys.readouterr().out
    total = 12 * len(tree_ids(NEWEST))
    assert f"fetched: {total}" in out
    assert f"written: {total}" in out
    assert "failed: 0" in out


def test_failed_item_is_reported_and_the_next_run_fills_the_gap(api, tmp_path, capsys):
    failed = NEWEST * 1000 + 10
    unknown = {failed + 1, failed + 2, failed + 3}  # its replies: never heard of
    everything = tree_ids(NEWEST) | tree_ids(NEWEST - 1)
    api.failing = {failed}

    assert backfill(tmp_path, "--threads", "2") == 1
    assert f"failed: 1 ({failed})" in capsys.readouterr().out
    assert stored_ids(tmp_path) == sorted(everything - {failed} - unknown)

    api.failing = set()
    assert backfill(tmp_path, "--threads", "2") == 0
    assert "written: 4" in capsys.readouterr().out
    assert stored_ids(tmp_path) == sorted(everything)


def test_stops_early_when_the_api_goes_down(api, tmp_path, capsys):
    """Retrying every item of every thread could take hours."""
    newest, previous = hiring_id(NEWEST), hiring_id(NEWEST - 1)
    comments = set(range(13_100, 13_400))
    api.items[newest]["kids"] = sorted(comments)
    api.failing = comments | tree_ids(NEWEST - 1) - {previous}

    assert backfill(tmp_path, "--threads", "2") == 1

    assert len(api.asked & comments) <= 100
    assert not api.asked & (tree_ids(NEWEST - 1) - {previous})
    assert stored_ids(tmp_path) == [newest]  # what had arrived is not lost
    assert f"not completed: {newest}, {previous}" in capsys.readouterr().out


# --- Where the raw goes ----------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A checkout of the project. The current folder is a subfolder of it."""
    root = tmp_path / "checkout"
    subfolder = root / "tools" / "other"
    subfolder.mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "hn-data-lab"\n')
    # Another project inside this one: the search has to go past it.
    (subfolder / "pyproject.toml").write_text('[project]\nname = "other"\n')
    monkeypatch.chdir(subfolder)
    return root


def make_worktree(root):
    """In a linked worktree, git makes .git a file that points to the real one."""
    (root / ".git").rmdir()
    (root / ".git").write_text("gitdir: /main/checkout/.git/worktrees/checkout\n")


def assert_refused(api, capsys, message):
    with pytest.raises(SystemExit) as refusal:
        main(["backfill"])
    assert refusal.value.code == 2
    assert message in capsys.readouterr().err
    assert api.requests == []  # refused before spending minutes on the API


def test_raw_goes_to_the_project_root_from_any_subfolder(project):
    assert main(["backfill", "--threads", "1"]) == 0

    assert stored_ids(project / "data" / "raw") == sorted(tree_ids(NEWEST))
    assert not (project / "tools" / "other" / "data").exists()


def test_refuses_to_run_outside_the_project(api, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert_refused(api, capsys, "hn-data-lab")

    assert list(tmp_path.iterdir()) == []


def test_refuses_a_worktree_because_its_raw_can_be_deleted(api, project, capsys):
    make_worktree(project)

    assert_refused(api, capsys, "worktree")

    assert not (project / "data").exists()


def test_a_worktree_can_write_to_an_explicit_folder(project, tmp_path):
    make_worktree(project)

    assert backfill(tmp_path / "raw", "--threads", "1") == 0

    assert stored_ids(tmp_path / "raw") == sorted(tree_ids(NEWEST))
    assert not (project / "data").exists()


# --- Wrong usage -----------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "message"),
    [([], "required"), (["backfill", "--threads", "0"], "argument --threads")],
    ids=["no subcommand", "zero threads"],
)
def test_wrong_usage_exits_2(capsys, argv, message):
    """Doing nothing and exiting 0 would look like a run that worked."""
    with pytest.raises(SystemExit) as error:
        main(argv)

    assert error.value.code == 2
    assert message in capsys.readouterr().err
