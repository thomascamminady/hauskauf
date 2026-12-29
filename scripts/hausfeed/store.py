"""data/feed.json: every offer ever seen, with first/last seen dates, price history and active flag."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from hausfeed.core import EAST, Offer, is_catalogue_price, is_new_build
from hausfeed.fetch import CrawlResult
from hausfeed.repost import link_reposts

FeedDict = dict[str, Any]
KEEP_GONE_DAYS = 60
MAX_RUNS = 60
COPY_SOURCES = {"sz"}  # portals that republish other portals' ads


def load(path: Path) -> FeedDict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"updated": None, "runs": [], "offers": {}}


def write_atomic(path: Path, text: str) -> None:
    """Write via a temp file + rename, so a killed run never leaves a half-written file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save(feed: FeedDict, path: Path) -> None:
    feed["offers"] = dict(sorted(feed["offers"].items()))
    write_atomic(path, json.dumps(feed, ensure_ascii=False, indent=1, sort_keys=False) + "\n")


def keep(offer: Offer, config: dict[str, Any]) -> bool:
    """Apply the coarse filters from data/feed_config.json (the page filters further)."""
    if offer.kind == "flat" and offer.zip in EAST:
        return False
    if offer.size_m2 is not None and offer.size_m2 < config.get("min_size_m2", 0):
        return False
    if offer.price is not None and offer.price > config.get("max_price", 10**9):
        return False
    if offer.price is not None and offer.price < config.get("min_price", 0):
        return False
    catalogue = is_catalogue_price(offer.kind, offer.price, offer.title)
    if (offer.new_build or catalogue) and config.get("exclude_new_build", True):
        return False
    pattern = config.get("exclude_title_regex")
    return not (pattern and re.search(pattern, offer.title, re.IGNORECASE))


def keep_record(rec: FeedDict, config: dict[str, Any]) -> bool:
    """`keep` for a stored record (title-based new-build check, since the card text isn't stored)."""
    title = rec.get("title", "")
    catalogue = is_catalogue_price(rec.get("kind", ""), rec.get("price"), title)
    if config.get("exclude_new_build", True) and (is_new_build(title) or catalogue):
        return False
    pattern = config.get("exclude_title_regex")
    return not (pattern and re.search(pattern, rec.get("title", ""), re.IGNORECASE))


def _days_between(a: str, b: str) -> int:
    from datetime import date

    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def merge(feed: FeedDict, results: list[CrawlResult], today: str, config: dict[str, Any]) -> dict[str, int]:
    """Fold one run into ``feed`` in place. Returns counts for the run log; re-posted ads aren't new or gone."""
    offers: dict[str, FeedDict] = feed["offers"]
    stats = {"new": 0, "reposted": 0, "price_changed": 0, "gone": 0, "seen": 0}
    added: set[str] = set()
    dropped: set[str] = set()
    # Filters apply retroactively: drop stored offers that today's rules would reject.
    for key in [k for k, r in offers.items() if not keep_record(r, config)]:
        del offers[key]
    for res in results:
        seen_now: set[str] = set()
        for o in res.offers:
            if not keep(o, config):
                offers.pop(o.key, None)  # filtered out (e.g. new build): drop it entirely
                continue
            seen_now.add(o.key)
            stats["seen"] += 1
            facts = o.to_dict()
            old = offers.get(o.key)
            if old is None:
                offers[o.key] = {
                    **facts,
                    "first_seen": today,
                    "last_seen": today,
                    "active": True,
                    "price_history": [[today, o.price]] if o.price else [],
                }
                added.add(o.key)
                continue
            if o.price and old.get("price") and o.price != old["price"]:
                old.setdefault("price_history", []).append([today, o.price])
                stats["price_changed"] += 1
            # Keep facts a page sometimes omits.
            for k, v in facts.items():
                if v is not None or k not in old:
                    old[k] = v
            old["last_seen"] = today
            if not old.get("active", True):
                old["reappeared"] = today
            old["active"] = True
        if res.ok:
            for key, rec in offers.items():
                if rec["source"] == res.source and rec.get("active") and key not in seen_now:
                    rec["active"] = False
                    rec["gone"] = today
                    dropped.add(key)
        feed["runs"].append(
            {
                "date": today,
                "source": res.source,
                "ok": res.ok,
                "requests": res.requests,
                "offers": len(seen_now),
                "errors": res.errors[:5],
            }
        )
    for key in [
        k
        for k, r in offers.items()
        if not r.get("active") and _days_between(r.get("gone", today), today) > KEEP_GONE_DAYS
    ]:
        del offers[key]
    feed["runs"] = feed["runs"][-MAX_RUNS:]
    feed["updated"] = today
    hide_stale_copies(offers, today)
    continues = link_reposts(offers)
    link_duplicates(offers, continues)
    stats["reposted"] = len(added & continues.keys())
    stats["new"] = len(added) - stats["reposted"]
    stats["gone"] = len(dropped - {k for key in added for k in continues.get(key, ())})
    return stats


def hide_stale_copies(offers: dict[str, FeedDict], today: str) -> None:
    """SZ republishes ads from other portals and keeps some after the original is gone: treat those as gone too."""

    def twins(r: FeedDict) -> list[FeedDict]:
        return [
            o
            for o in by_sig.get(_sig(r) or ("", "", 0), [])
            if o["source"] not in COPY_SOURCES and abs(o["price"] - r["price"]) <= 0.03 * r["price"]
        ]

    by_sig: dict[tuple[str, str, int], list[FeedDict]] = {}
    for r in offers.values():
        sig = _sig(r)
        if sig:
            by_sig.setdefault(sig, []).append(r)
    for r in offers.values():
        if r["source"] in COPY_SOURCES and r.get("active"):
            originals = twins(r)
            if originals and not any(o.get("active") for o in originals):
                r["active"] = False
                r["gone"] = max((o.get("gone") or today for o in originals), default=today)


def _sig(r: FeedDict) -> tuple[str, str, int] | None:
    if not (r.get("zip") and r.get("size_m2") and r.get("price")):
        return None
    return (r["kind"], r["zip"], round(r["size_m2"]))


def link_duplicates(offers: dict[str, FeedDict], continues: dict[str, set[str]] | None = None) -> None:
    """Mark the same home listed twice: same kind, zip, rounded m² and price within 3 % on another portal or with
    the same title, or two live ads on one portal that both continue the same older ad (``link_reposts``)."""
    mates: dict[str, set[str]] = {}
    groups: dict[tuple[str, str, int], list[str]] = {}
    for key, r in offers.items():
        r.pop("same_as", None)
        sig = _sig(r)
        if sig and r.get("active"):
            groups.setdefault(sig, []).append(key)
    for keys in groups.values():
        if len(keys) < 2:
            continue
        for k in keys:
            mates.setdefault(k, set()).update(
                m
                for m in keys
                if m != k
                and (offers[m]["source"] != offers[k]["source"] or offers[m]["title"] == offers[k]["title"])
                and abs(offers[m]["price"] - offers[k]["price"]) <= 0.03 * offers[k]["price"]
            )
    # "Price on request": the same home if size and rooms agree exactly enough on another portal.
    unpriced: dict[tuple[str, str, float], list[str]] = {}
    for key, r in offers.items():
        if r.get("active") and not r.get("price") and r.get("zip") and r.get("size_m2") and r.get("rooms"):
            unpriced.setdefault((r["kind"], r["zip"], round(r["size_m2"])), []).append(key)
    for keys in unpriced.values():
        for k in keys:
            mates.setdefault(k, set()).update(
                m
                for m in keys
                if offers[m]["source"] != offers[k]["source"] and abs(offers[m]["rooms"] - offers[k]["rooms"]) <= 0.5
            )
    live = [k for k in continues or {} if offers[k].get("active")]
    for k in live:
        mates.setdefault(k, set()).update(m for m in live if m != k and (continues or {})[k] & (continues or {})[m])
    done: set[str] = set()
    for start in mates:
        home, todo = {start}, [start]
        while todo:  # everything connected is one home, so each copy lists all the others
            for m in mates.get(todo.pop(), set()) - home:
                home.add(m)
                todo.append(m)
        if start not in done and len(home) > 1:
            for k in home:
                offers[k]["same_as"] = sorted(home - {k})
        done |= home
