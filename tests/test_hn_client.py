"""Acceptance tests for KRA-36: the Hacker News API client.

Nothing here touches the network or really waits: httpx.MockTransport plays the
server, and time.sleep is replaced by a list that records the requested waits.
"""

import json
import threading
from pathlib import Path

import httpx
import pytest

from hn_data_lab.hn_client import HNClient, HNFetchError

FIXTURES = Path(__file__).parent / "fixtures"
API = "https://hacker-news.firebaseio.com/v0"


class FakeServer:
    """Answers the Nth request with the Nth step: a response, or an error to raise.

    The last step repeats forever, so `FakeServer(httpx.Response(500))` is a
    server that never recovers.
    """

    def __init__(self, *steps):
        self.steps = steps
        self.urls = []

    def __call__(self, request):
        step = self.steps[min(len(self.urls), len(self.steps) - 1)]
        self.urls.append(str(request.url))
        if isinstance(step, Exception):
            raise step
        return step


def make_client(server, **options):
    return HNClient(transport=httpx.MockTransport(server), **options)


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    recorded = []
    monkeypatch.setattr("hn_data_lab.hn_client.time.sleep", recorded.append)
    return recorded


# --- Success ---------------------------------------------------------------


@pytest.mark.parametrize(
    "fixture", ["item_story.json", "item_comment.json", "item_deleted.json"]
)
def test_item_payload_comes_out_unchanged(fixture):
    body = (FIXTURES / fixture).read_text(encoding="utf-8")
    expected = json.loads(body)
    server = FakeServer(httpx.Response(200, text=body))

    assert make_client(server).fetch_item(expected["id"]) == expected
    assert server.urls == [f"{API}/item/{expected['id']}.json"]


@pytest.mark.parametrize(
    ("fetch", "path", "payload"),
    [
        (
            lambda client: client.fetch_user("whoishiring"),
            "user/whoishiring",
            {"id": "whoishiring", "submitted": [3, 2, 1]},
        ),
        (lambda client: client.fetch_list("topstories"), "topstories", [30, 10, 20]),
        (lambda client: client.fetch_max_item(), "maxitem", 50992791),
    ],
    ids=["user", "list", "maxitem"],
)
def test_other_endpoints(fetch, path, payload):
    server = FakeServer(httpx.Response(200, json=payload))

    assert fetch(make_client(server)) == payload
    assert server.urls == [f"{API}/{path}.json"]


# --- Retry with backoff ----------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("too slow"),
        httpx.ConnectError("connection refused"),
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(200, text="<html>not JSON</html>"),
    ],
    ids=["timeout", "connection", "500", "503", "429", "invalid-json"],
)
def test_retries_after_a_transient_failure(failure, waits):
    server = FakeServer(failure, failure, httpx.Response(200, json={"id": 1}))

    assert make_client(server).fetch_item(1) == {"id": 1}
    assert len(server.urls) == 3
    assert len(waits) == 2


def test_gives_up_after_five_attempts_waiting_longer_each_time(waits):
    server = FakeServer(httpx.Response(503))

    with pytest.raises(HNFetchError, match="item/1"):
        make_client(server).fetch_item(1)

    assert len(server.urls) == 5
    # Four waits, not five: there is no point in waiting after the last attempt.
    # Jitter picks each wait between half and all of 1, 2, 4 and 8 seconds.
    assert len(waits) == 4
    for wait, longest in zip(waits, [1, 2, 4, 8], strict=True):
        assert longest / 2 <= wait <= longest


def test_number_of_attempts_is_configurable(waits):
    server = FakeServer(httpx.ReadTimeout("too slow"))

    with pytest.raises(HNFetchError):
        make_client(server, max_attempts=2).fetch_item(1)

    assert len(server.urls) == 2
    assert len(waits) == 1


@pytest.mark.parametrize("status", [401, 404])
def test_does_not_retry_a_request_that_is_wrong(status, waits):
    server = FakeServer(httpx.Response(status))

    with pytest.raises(HNFetchError):
        make_client(server).fetch_list("nosuchlist")

    assert len(server.urls) == 1
    assert waits == []


# --- Many items ------------------------------------------------------------


def test_batch_keeps_null_and_failure_apart():
    def server(request):
        return {
            "/v0/item/1.json": httpx.Response(200, json={"id": 1}),
            "/v0/item/2.json": httpx.Response(200, text="null"),
            "/v0/item/3.json": httpx.Response(500),
            "/v0/item/4.json": httpx.Response(200, json={"id": 4}),
        }[request.url.path]

    batch = make_client(server).fetch_items([1, 2, 3, 4])

    # 2 is data (the API said null); 3 is a gap, and it did not take 4 with it.
    assert batch.items == {1: {"id": 1}, 2: None, 4: {"id": 4}}
    assert list(batch.failures) == [3]
    assert isinstance(batch.failures[3], HNFetchError)


def test_batch_fetches_a_repeated_id_only_once():
    server = FakeServer(httpx.Response(200, json={"id": 1}))

    batch = make_client(server).fetch_items([1, 1])

    assert batch.items == {1: {"id": 1}}
    assert len(server.urls) == 1


@pytest.mark.parametrize(
    ("options", "expected"),
    [({}, 10), ({"concurrency": 3}, 3)],
    ids=["default", "configured"],
)
def test_concurrency(options, expected):
    # The barrier only opens when `expected` requests are in flight together, so
    # a client that is less concurrent than that breaks it and fails the test.
    barrier = threading.Barrier(expected, timeout=5)
    lock = threading.Lock()
    in_flight = 0
    peak = 0

    def server(request):
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        barrier.wait()
        # Hold the request for a moment, so that one too many would overlap.
        # Not time.sleep: the `waits` fixture replaced it.
        threading.Event().wait(0.02)
        with lock:
            in_flight -= 1
        return httpx.Response(200, text="null")

    ids = range(expected * 2)
    batch = make_client(server, **options).fetch_items(ids)

    assert len(batch.items) == expected * 2
    assert peak == expected
