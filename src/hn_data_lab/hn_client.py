"""Client for the official Hacker News API, the only source of the lab (ADR-0001).

Payloads come out exactly as the API sent them: cleaning is the job of dbt staging.
"""

import random
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import count
from typing import Any, Self

import httpx

BASE_URL = "https://hacker-news.firebaseio.com/v0/"

type Payload = dict[str, Any]


class HNFetchError(Exception):
    """We could not get an answer. Not the same as the API answering `null`."""


@dataclass(frozen=True)
class ItemBatch:
    """The outcome of fetching many items: every ID is in exactly one of the two."""

    items: dict[int, Payload | None]
    """What the API answered. None means it answered `null`, which is data."""

    failures: dict[int, HNFetchError]
    """IDs we could not fetch: gaps the caller has to deal with."""


class HNClient:
    """Use it as a context manager, so that its connections are closed at the end."""

    def __init__(
        self,
        *,
        concurrency: int = 10,
        max_attempts: int = 5,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._concurrency = concurrency
        self._max_attempts = max_attempts
        self._http = httpx.Client(
            base_url=BASE_URL,
            timeout=timeout,
            # One open connection per thread. httpx keeps only 20 by default, so
            # a higher concurrency would keep reconnecting.
            limits=httpx.Limits(
                max_connections=concurrency, max_keepalive_connections=concurrency
            ),
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._http.close()

    def fetch_items(self, item_ids: Iterable[int]) -> ItemBatch:
        """Fetch many items at once. A failed item never takes down the others."""

        def fetch(item_id: int) -> Payload | HNFetchError | None:
            try:
                return self.fetch_item(item_id)
            except HNFetchError as error:
                return error

        ids = list(dict.fromkeys(item_ids))  # drops repeated IDs, keeps the order
        batch = ItemBatch(items={}, failures={})
        with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
            # map, not submit: on Ctrl-C it cancels the items still in the queue.
            for item_id, result in zip(ids, pool.map(fetch, ids), strict=True):
                if isinstance(result, HNFetchError):
                    batch.failures[item_id] = result
                else:
                    batch.items[item_id] = result
        return batch

    def fetch_item(self, item_id: int) -> Payload | None:
        return self._get_json(f"item/{item_id}")

    def fetch_user(self, username: str) -> Payload | None:
        return self._get_json(f"user/{username}")

    def fetch_list(self, name: str) -> list[int]:
        """Fetch a list of IDs in ranking order, such as `topstories`."""
        return self._get_json(name)

    def fetch_max_item(self) -> int:
        return self._get_json("maxitem")

    def _get_json(self, path: str) -> Any:
        for attempt in count(1):
            try:
                response = self._http.get(f"{path}.json")
                response.raise_for_status()
                return response.json()
            # ValueError: the body is not valid JSON.
            except (httpx.HTTPError, ValueError) as error:
                if attempt >= self._max_attempts or not _is_transient(error):
                    message = f"{path}: gave up after {attempt} attempt(s): {error!r}"
                    raise HNFetchError(message) from error
            # Exponential backoff: up to 1, 2, 4, 8... seconds. The random part
            # keeps threads that failed together from coming back together.
            time.sleep(2 ** (attempt - 1) * random.uniform(0.5, 1))


def _is_transient(error: Exception) -> bool:
    """Tell whether the same request could succeed if we tried again."""
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status == httpx.codes.TOO_MANY_REQUESTS or status >= 500
    return True
