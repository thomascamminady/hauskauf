"""Follow hand-picked homes (data/listings.json) through the offer feed: still listed, new price, or gone?

The hand-picked homes mostly link to ImmoScout24, which can't be fetched, but many are cross-listed elsewhere.
A feed offer counts as the same home when kind, living area (±1 m²) and rooms (±1) fit and it either
- is in the same district with an asking price within 3 % of one the home is known to have had, or
- is in the district's postcode with exactly such a price (portals disagree about district names).
Homes in a village of a neighbouring town are followed through their linked ad and its copies only.
While the linked ad is online, other live ads on the same portal are different homes.
Matches are likely, not certain, and a home that's offline here may still be on ImmoScout24.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

from hausfeed.core import TOWNS

Record = dict[str, Any]
SIZE_TOLERANCE_M2 = 1.0
PRICE_TOLERANCE = 0.03
ONLINE_VALID_DAYS = 14


def _fits(home: Record, offer: Record) -> bool:
    size, kind = offer.get("size_m2"), home.get("type")
    if not size or abs(size - home["size_m2"]) > SIZE_TOLERANCE_M2:
        return False
    if kind in ("flat", "house") and offer.get("kind") != kind:
        return False
    rooms, offer_rooms = home.get("rooms"), offer.get("rooms")
    return not (isinstance(rooms, int | float) and offer_rooms and abs(rooms - offer_rooms) > 1)


def _feed_district(district: str | None) -> str | None:
    """ "Wachtberg-Pech" → "Wachtberg": portals and feed only name the town, not its villages."""
    return next((t for t in TOWNS.values() if district and district.startswith(f"{t}-")), district)


def _prices(offer: Record) -> set[float]:
    return {p for _, p in offer.get("price_history") or [] if p} | ({offer["price"]} if offer.get("price") else set())


def _district_zip(district: str | None, offers: dict[str, Record]) -> str | None:
    """The postcode most offers in this district have."""
    zips = Counter(o["zip"] for o in offers.values() if district and o.get("district") == district and o.get("zip"))
    return zips.most_common(1)[0][0] if zips else None


def match(home: Record, offers: dict[str, Record], known: list[str] | None = None) -> list[str]:
    """Feed keys of the same home, including re-posts under a new id. ``known`` are matches from earlier runs."""
    if not home.get("size_m2") or not home.get("asking"):
        return []
    district = _feed_district(home.get("district"))
    own = {k for k, o in offers.items() if o["url"] == home.get("url")}
    live_portals = {offers[k]["source"] for k in own if offers[k].get("active")}
    # While a home's own ad is online, another live ad on the same portal is a different home.
    others = {k for k, o in offers.items() if k not in own and o.get("active") and o["source"] in live_portals}
    found = own | {k for k in known or [] if k in offers and k not in others}
    candidates = {k: o for k, o in offers.items() if k not in others and _fits(home, o)}
    if home.get("district") != district:
        # A village home: the feed only knows the town, where similar homes at similar prices are common.
        # So follow the ad's own copies on other portals, not everything with a similar size and price.
        copies = {c for k in found for c in offers[k].get("same_as") or []}
        return sorted(found | {k for k in copies if k in offers and k not in others})
    zip_code = _district_zip(district, offers)
    while True:
        prices = {home["asking"]}.union(*(_prices(offers[k]) for k in found))
        more = set()
        for k, o in candidates.items():
            if k in found:
                continue
            near = any(abs(p - q) <= PRICE_TOLERANCE * q for p in _prices(o) for q in prices)
            same_district = o.get("district") == district
            if (same_district and near) or (zip_code and o.get("zip") == zip_code and _prices(o) & prices):
                more.add(k)
        if not more:
            return sorted(found)
        found |= more


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def status(home: Record, offers: dict[str, Record], previous: Record | None = None, today: str = "") -> Record:
    """{"status": listed | gone | unknown, ...}. A "gone" result outlives the feed's own clean-up of old offers."""
    keys = match(home, offers, (previous or {}).get("keys"))
    if home.get("offline") and not any(offers[k].get("active") for k in keys):
        # Checked by hand on a portal the feed doesn't cover: "offline": "YYYY-MM-DD" in listings.json.
        return {"status": "gone", "checked": home["offline"], "keys": keys}
    checked = home.get("online")
    if (
        checked
        and today
        and not any(offers[k].get("active") for k in keys)
        and _days(checked, today) <= ONLINE_VALID_DAYS
    ):
        # Seen online by hand; counts for two weeks, then the home is unconfirmed again.
        return {"status": "listed", "price": home.get("asking"), "checked": checked, "keys": keys}
    if not keys:
        return previous if previous and previous["status"] == "gone" else {"status": "unknown"}
    group = [offers[k] for k in keys]
    active = [o for o in group if o.get("active")]
    pool = active or group

    def newest(o: Record) -> tuple[str, str, float]:
        history = o.get("price_history") or []
        return ("" if active else o["last_seen"], history[-1][0] if history else "", -(o.get("price") or 0))

    best = max(pool, key=newest)
    out: Record = {
        "status": "listed" if active else "gone",
        "price": best.get("price"),
        "price_since": best["price_history"][-1][0] if best.get("price_history") else None,
        "last_seen": max(o["last_seen"] for o in pool),
        "source": best["source"],
        "sources": sorted({o["source"] for o in pool}),
        "url": best["url"],
        "keys": keys,
    }
    if not active:
        out["gone"] = max(o.get("gone") or o["last_seen"] for o in group)
    return out


def track(
    homes: list[Record], offers: dict[str, Record], previous: dict[str, Record], today: str = ""
) -> dict[str, Record]:
    wanted = [h for h in homes if h.get("category") in ("shortlist", "screened", "investment")]
    return {h["id"]: status(h, offers, previous.get(h["id"]), today) for h in wanted}
