"""Recognise re-posted ads: the same home put online again under a new id, on the same portal.

A new ad continues an older one when the old ad was last seen before the new one appeared, kind, postcode and rooms
are equal, living area (±1 m²) and plot (±2 m²) fit, and the price is within 3 % – or within 15 % if the area is
practically the same. Some agents re-post every few days with a slightly different size. Matches are likely, not
certain: two identical flats in one building look the same.

The result is stored on the new record, so it survives the feed's clean-up of old offers:
``listed_since`` (first time the home was seen), ``earlier_prices`` ([[date, price]]) and ``reposts`` (count).
The old record gets ``replaced_by``.
"""

from __future__ import annotations

from typing import Any

Record = dict[str, Any]


def same_home(old: Record, new: Record) -> bool:
    if old["source"] != new["source"] or old["kind"] != new["kind"] or old.get("rooms") != new.get("rooms"):
        return False
    if not (new.get("zip") and old.get("zip") == new["zip"]):
        return False
    a, b, p, q = old.get("size_m2"), new.get("size_m2"), old.get("price"), new.get("price")
    if not (a and b and p and q) or abs(a - b) > 1:
        return False
    if old.get("plot_m2") and new.get("plot_m2") and abs(old["plot_m2"] - new["plot_m2"]) > 2:
        return False
    change = abs(q / p - 1)
    return change <= 0.03 or (change <= 0.15 and abs(a - b) <= 0.5 and new.get("rooms") is not None)


def price_steps(points: list[list[Any]]) -> list[list[Any]]:
    """Dated prices in order, without repeats of the same price."""
    out: list[list[Any]] = []
    for day, price in sorted(points, key=lambda p: p[0]):
        if not out or out[-1][1] != price:
            out.append([day, price])
    return out


def full_history(rec: Record) -> list[list[Any]]:
    return price_steps([*rec.get("earlier_prices", []), *(rec.get("price_history") or [])])


def link_reposts(offers: dict[str, Record]) -> dict[str, set[str]]:
    """Carry dates and prices over to re-posted ads. Safe to run repeatedly. Returns {key: keys it continues}."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for key, r in offers.items():
        r.pop("replaced_by", None)
        if r.get("zip"):
            groups.setdefault((r["source"], r["kind"], r["zip"]), []).append(key)
    continues: dict[str, set[str]] = {}
    for keys in groups.values():
        keys.sort(key=lambda k: (offers[k]["first_seen"], k))  # oldest first, so chains add up
        for i, key in enumerate(keys):
            new = offers[key]
            old = [
                k
                for k in keys[:i]
                if not offers[k].get("active")
                and offers[k]["last_seen"] < new["first_seen"]
                and same_home(offers[k], new)
            ]
            if not old:
                continue
            continues[key] = set(old)
            before = [offers[k] for k in old]
            new["listed_since"] = min(
                [new.get("listed_since", new["first_seen"]), *(r.get("listed_since", r["first_seen"]) for r in before)]
            )
            points = [*new.get("earlier_prices", []), *(p for r in before for p in full_history(r))]
            new["earlier_prices"] = price_steps([p for p in points if p[0] < new["first_seen"]])
            new["reposts"] = max(new.get("reposts", 0), *(r.get("reposts", 0) + 1 for r in before))
            for k in old:
                offers[k]["replaced_by"] = key
    return continues
