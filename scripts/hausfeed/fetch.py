"""HTTP side of the feed: a polite breadth-first crawl of one source."""

from __future__ import annotations

import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from hausfeed.core import Offer, Source

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "de-DE,de;q=0.9,en;q=0.8", "Accept": "text/html"}

Getter = Callable[[str], str]
RETRY_WAITS = (5.0, 20.0, 60.0)  # seconds before each new try after a dropped connection


@dataclass(slots=True)
class CrawlResult:
    source: str
    offers: list[Offer] = field(default_factory=list)
    requests: int = 0
    errors: list[str] = field(default_factory=list)
    complete: bool = True  # False if the crawl stopped early (page cap or time budget)

    @property
    def ok(self) -> bool:
        """Only a complete crawl without a single failed page may mark missing offers as gone."""
        return self.complete and self.requests > 0 and not self.errors


def http_getter(client: httpx.Client, delay: float, sleep: Callable[[float], None] = time.sleep) -> Getter:
    """Dropped connections (Mac asleep, network just back) are retried. An answer from the portal never is:
    a 403 or 429 means it doesn't want the request."""

    def get(url: str) -> str:
        sleep(delay * (0.75 + random.random() / 2))
        for wait in RETRY_WAITS:
            try:
                r = client.get(url)
                break
            except httpx.TransportError:
                sleep(wait)
        else:
            r = client.get(url)
        r.raise_for_status()
        return r.text

    return get


def crawl(
    source: Source,
    get: Getter,
    max_requests: int = 150,
    budget_s: float = 600.0,
    clock: Callable[[], float] = time.monotonic,
) -> CrawlResult:
    """Breadth-first crawl of one portal. Never raises: fetch and parse failures are recorded and skipped,
    and the crawl stops (incomplete) when it hits the page cap or its time budget."""
    res = CrawlResult(source=source.name)
    start = clock()
    try:
        seeds = source.seeds()
    except Exception as e:  # noqa: BLE001
        res.errors.append(f"seed list: {type(e).__name__} {e}")
        return res
    queue: deque[str] = deque(seeds)
    seen: set[str] = set(seeds)
    found: dict[str, Offer] = {}
    while queue:
        if res.requests >= max_requests:
            res.complete = False
            res.errors.append(f"stopped: page cap {max_requests} reached, {len(queue)} pages left")
            break
        if clock() - start > budget_s:
            res.complete = False
            res.errors.append(f"stopped: time budget {budget_s:.0f}s used up, {len(queue)} pages left")
            break
        url = queue.popleft()
        kind = "seed" if url in seeds else "page"
        res.requests += 1
        try:
            html = get(url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404 and kind == "page":
                continue  # paged past the last result page
            res.errors.append(f"{kind} {url}: HTTP {e.response.status_code}")
            continue
        except Exception as e:  # noqa: BLE001 – any failure is recorded, the crawl continues
            res.errors.append(f"{kind} {url}: {type(e).__name__} {str(e)[:120]}")
            continue
        try:
            page = source.parse(html, url)
        except Exception as e:  # noqa: BLE001 – a markup change must not kill the run
            res.errors.append(f"{kind} {url}: parse failed – {type(e).__name__} {str(e)[:120]}")
            continue
        for o in page.offers:
            found.setdefault(o.key, o)
        for nxt in page.follow:
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    res.offers = list(found.values())
    return res
