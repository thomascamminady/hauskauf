"""Tests for the offer feed. Fixtures are small synthetic pages that mirror each portal's markup."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from hausfeed import store, track
from hausfeed.core import (
    Offer,
    Page,
    clean_location,
    de_number,
    in_area,
    is_catalogue_price,
    is_new_build,
    parse_area,
    parse_price,
    parse_rooms,
    squash,
)
from hausfeed.fetch import CrawlResult, crawl, http_getter
from hausfeed.purpose import is_leasehold, purpose
from hausfeed.repost import full_history
from hausfeed.sources.immowelt import Immowelt
from hausfeed.sources.kleinanzeigen import Kleinanzeigen, search_url
from hausfeed.sources.ohnemakler import OhneMakler
from hausfeed.sources.sz import SzImmobilien

# --- helpers -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [("499.000 €", 499000.0), ("118,5 m²", 118.5), ("1.245,25", 1245.25), ("kein", None)],
)
def test_de_number(text: str, value: float | None) -> None:
    assert de_number(text) == value


def test_parsers() -> None:
    assert parse_price("549.000\xa0€ VB") == 549000
    assert parse_price("Preis auf Anfrage") is None
    assert parse_area("5 Zimmer · 165 m² · 429 m² Grundstück") == 165
    assert parse_rooms("4,5 Zimmer") == 4.5
    assert parse_rooms("215 m² · 9 Zi.") == 9


@pytest.mark.parametrize(
    ("raw", "zip_code", "district"),
    [
        ("Breite Str. 68, Zentrum, Bonn (53111)", "53111", "Zentrum"),
        ("Mehlem, Bonn (53179)", "53179", "Mehlem"),
        ("53125 Brüser Berg", "53125", "Brüser Berg"),
        ("53179 Bonn (Lannesdorf)", "53179", "Lannesdorf"),
        ("53343 Wachtberg-Niederbachem", "53343", "Wachtberg"),
        ("Röttgener Straße 12, Ippendorf, Bonn (53127)", "53127", "Ippendorf"),
        ("53111 Bonn", "53111", None),
    ],
)
def test_clean_location_drops_streets(raw: str, zip_code: str, district: str | None) -> None:
    assert clean_location(raw) == (zip_code, district)


def test_street_named_after_district_is_not_used() -> None:
    # "Röttgener Straße" must not map to Röttgen when the district part says otherwise.
    assert clean_location("Mehlemer Str. 3, Friesdorf, Bonn (53175)")[1] == "Friesdorf"


@pytest.mark.parametrize(
    "text",
    [
        "Wohn- und Geschäftshaus in der Rheingasse 4 mit Mieterträgen",
        "Ihre Beraterin: Frau Marie Muster | Objektnummer K1",
        "Ruf an: 0178 123 4567 oder mail@example.org",
        "Haus Am Hang 3a mit Garten",
    ],
)
def test_squash_scrubs_personal_bits(text: str) -> None:
    out = squash(text)
    for bad in ["Rheingasse 4", "Marie", "Muster", "4567", "example", "Hang 3a"]:
        assert bad not in out


@pytest.mark.parametrize(
    ("text", "new"),
    [
        ("Neubauwohnung mit Garten – Teil eines Neubauprojektes", True),
        ("In gefragter Lage entsteht ein Mehrfamilienhaus", True),
        ("Das projektierte Einfamilienhaus", True),
        ("Fertigstellung voraussichtlich Ende 2027", True),
        ("Reihenmittelhaus zum Kauf - Erstbezug · provisionsfrei", True),
        ("Doppelhauspartner gesucht Eine Haushälfte ist bereits reserviert", True),
        ("Individuell geplant - Ihr maßgeschneidertes Reihenhaus von Hanse Haus", True),
        ("Erstbezug nach Kernsanierung – modernes Apartment", False),
        ("Gepflegtes Einfamilienhaus aus 1986 mit Garten", False),
    ],
)
def test_new_build_detection(text: str, new: bool) -> None:
    assert is_new_build(text) is new


def test_merge_drops_new_builds() -> None:
    feed = store.load(Path("/nonexistent"))
    nb = Offer("kleinanzeigen", "n", "u", "flat", "t", 500000, 120, 4, "53127", "Ippendorf", new_build=True)
    store.merge(feed, [CrawlResult("kleinanzeigen", [nb], 1)], "2026-11-15", {})
    assert feed["offers"] == {}


def test_in_area() -> None:
    assert in_area("53127") and in_area("53229") and in_area("53343")
    assert not in_area("51545") and not in_area(None)


# --- Immowelt ------------------------------------------------------------------------------------

IMMOWELT = """
<div data-testid="serp-core-classified-card-testid">
  <a data-testid="card-mfe-covering-link-testid" href="https://www.immowelt.de/expose/abc-123"
     title="Haus zum Kauf - Bonn - 549.000 € - 5 Zimmer, 165 m²"></a>
  <img src="https://mms.immowelt.de/a/b.jpg?h=50">
  <img src="https://mms.immowelt.de/c/d.jpg?w=626&h=470">
  <span data-testid="cardmfe-agency-publisher-xl-test-id">Frau Erika Muster</span>
  <div data-testid="cardmfe-description-box-text-test-id">
    <div data-testid="cardmfe-price-testid"><span>549.000&nbsp;€</span><span>3.327&nbsp;€/m²</span></div>
    <div>Einfamilienhaus zum Kauf</div>
    <div>5 Zimmer · 165 m² · 429 m² Grundstück</div>
    <span data-testid="card-mfe-energy-performance-class">D</span>
    <div data-testid="cardmfe-description-box-address">Musterweg 7, Mehlem, Bonn (53179)</div>
  </div>
  <div data-testid="cardmfe-description-text-test-id">Massive Doppelhaushälfte aus 1986.</div>
</div>
<div data-testid="serp-core-classified-card-testid">
  <a data-testid="card-mfe-covering-link-testid" href="/expose/far-away"></a>
  <div data-testid="cardmfe-description-box-address">Köln (51149)</div>
</div>
"""


def test_immowelt_card() -> None:
    url = "https://www.immowelt.de/suche/kaufen/haus/nordrhein-westfalen/bonn-53111/ad08de2178"
    page = Immowelt().parse(IMMOWELT, url)
    assert len(page.offers) == 1
    o = page.offers[0]
    assert (o.source_id, o.kind, o.price, o.size_m2, o.rooms, o.plot_m2) == ("abc-123", "house", 549000, 165, 5, 429)
    assert (o.zip, o.district, o.energy_class) == ("53179", "Mehlem", "D")
    assert o.image == "https://mms.immowelt.de/c/d.jpg?w=480&h=360"
    assert o.title == "Einfamilienhaus"
    # No street, no contact name anywhere in the stored record.
    blob = str(o.to_dict())
    assert "Musterweg" not in blob and "Erika" not in blob


# --- Kleinanzeigen -------------------------------------------------------------------------------

KLEINANZEIGEN = """
<ul>
<li><article data-adid="111" data-href="/s-anzeige/schoene-wohnung/111-196-1">
  <img src="https://img.kleinanzeigen.de/x.jpg">
  <div>53127 Ippendorf</div><h2>Schöne 4-Zimmer-Wohnung</h2><p>Text</p>
  <p>118 m² · 4 Zi.</p><p>499.000 €</p><p>Muster Immobilien GmbH</p>
</article></li>
<li><article data-adid="222" data-href="/s-anzeige/privat/222-196-1">
  <div>53175 Friesdorf</div><h2>Von privat: Maisonette</h2>
  <p>134 m² · 5 Zi.</p><p>498.000 € VB</p>
</article></li>
<li><article data-adid="333" data-href="/s-anzeige/weit/333-196-1"><div>51545 Waldbröl</div><p>1 €</p></article></li>
</ul>
<a href="/s-wohnung-kaufen/bonn/seite:2/c196l1038">2</a>
"""


def test_kleinanzeigen_cards_and_paging() -> None:
    url = search_url("flat", "bonn")
    page = Kleinanzeigen().parse(KLEINANZEIGEN, url)
    assert [o.source_id for o in page.offers] == ["111", "222"]
    a, b = page.offers
    assert (a.price, a.size_m2, a.rooms, a.district, a.seller) == (499000, 118, 4, "Ippendorf", "agent")
    assert (b.price, b.seller, b.image) == (498000, "private", None)
    assert page.follow == ["https://www.kleinanzeigen.de/s-wohnung-kaufen/bonn/seite:2/c196l1038"]
    assert "Muster" not in str(a.to_dict())


# --- ohne-makler ---------------------------------------------------------------------------------

OHNEMAKLER = """
<div class="grid">
 <div class="col-span-12"><a href="/immobilie/515530/"><img src="https://media.ohne-makler.net/p.jpg"></a>
  <div>465.000 €</div><div>Von Privat: 2,5 Zimmer in Lengsdorf</div><div>53127 Bonn-Lengsdorf</div>
  <div>2,5</div><div>88m²</div><div>E</div><div>Monatsrate ca.</div></div>
 <div class="col-span-12"><a href="/immobilie/9/"></a><div>1 €</div><div>Woanders</div><div>50667 Köln</div></div>
</div>
"""


def test_ohnemakler_cards_and_paging() -> None:
    url = "https://www.ohne-makler.net/immobilien/wohnung-kaufen/nordrhein-westfalen/bonn/"
    page = OhneMakler().parse(OHNEMAKLER, url)
    assert len(page.offers) == 1
    o = page.offers[0]
    assert (o.price, o.rooms, o.size_m2, o.district, o.energy_class, o.seller) == (
        465000,
        2.5,
        88,
        "Lengsdorf",
        "E",
        "private",
    )
    assert page.follow == [url + "?page=2"]


# --- crawl + store -------------------------------------------------------------------------------


def _offer(source_id: str, price: int, source: str = "kleinanzeigen", size: float = 120) -> Offer:
    return Offer(source, source_id, f"https://x/{source_id}", "flat", "t", price, size, 4, "53127", "Ippendorf")


class FakeSource:
    name = "kleinanzeigen"
    label = "Fake"

    def seeds(self) -> list[str]:
        return ["seed"]

    def parse(self, html: str, url: str) -> Page:
        return Page(offers=[_offer(html, 400000)], follow=["p2"] if url == "seed" else [])


def test_crawl_follows_and_records_errors() -> None:
    pages = {"seed": "a", "p2": "b"}
    res = crawl(FakeSource(), lambda u: pages[u])
    assert sorted(o.source_id for o in res.offers) == ["a", "b"] and res.ok

    def boom(u: str) -> str:
        raise RuntimeError("blocked")

    bad = crawl(FakeSource(), boom)
    assert not bad.ok and bad.errors[0].startswith("seed")


def test_merge_tracks_new_price_change_and_gone() -> None:
    feed = store.load(Path("/nonexistent"))
    cfg: dict[str, object] = {"min_size_m2": 70}
    r1 = CrawlResult("kleinanzeigen", [_offer("a", 500000), _offer("b", 450000), _offer("tiny", 1, size=30)], 1)
    s1 = store.merge(feed, [r1], "2026-11-15", cfg)
    assert s1["new"] == 2 and "kleinanzeigen:tiny" not in feed["offers"]

    r2 = CrawlResult("kleinanzeigen", [_offer("a", 480000)], 1)
    s2 = store.merge(feed, [r2], "2026-11-16", cfg)
    a, b = feed["offers"]["kleinanzeigen:a"], feed["offers"]["kleinanzeigen:b"]
    assert s2 == {"new": 0, "reposted": 0, "price_changed": 1, "gone": 1, "seen": 1}
    assert a["price_history"] == [["2026-11-15", 500000], ["2026-11-16", 480000]]
    assert b["active"] is False and b["gone"] == "2026-11-16"

    # A failed run must not mark anything gone.
    failed = CrawlResult("kleinanzeigen", [], 1, ["seed x: blocked"])
    store.merge(feed, [failed], "2026-11-17", cfg)
    assert feed["offers"]["kleinanzeigen:a"]["active"] is True


def test_duplicates_across_portals() -> None:
    feed = store.load(Path("/nonexistent"))
    r1 = CrawlResult("kleinanzeigen", [_offer("a", 500000)], 1)
    r2 = CrawlResult("immowelt", [_offer("z", 505000, source="immowelt")], 1)
    store.merge(feed, [r1, r2], "2026-11-15", {})
    assert feed["offers"]["kleinanzeigen:a"]["same_as"] == ["immowelt:z"]


# --- amenities (OpenStreetMap summary) -----------------------------------------------------------


def test_amenities_summary() -> None:
    import amenities

    centre = (50.7155, 7.0645)
    pois = [
        {"type": "node", "lat": 50.7160, "lon": 7.0645, "tags": {"shop": "supermarket", "name": "Markt A"}},
        {"type": "node", "lat": 50.7300, "lon": 7.0645, "tags": {"shop": "supermarket", "name": "Markt B"}},
        {
            "type": "way",
            "center": {"lat": 50.7180, "lon": 7.0645},
            "tags": {"amenity": "school", "name": "KGS Grundschule"},
        },
        {"type": "node", "lat": 50.7155, "lon": 7.0700, "tags": {"amenity": "school", "name": "Städt. Gymnasium"}},
        {"type": "node", "lat": 50.7155, "lon": 7.0650, "tags": {"highway": "bus_stop"}},
        {"type": "node", "lat": 50.7200, "lon": 7.0645, "tags": {"railway": "tram_stop", "name": "Stop"}},
    ]
    # A ~1 km² square of forest starting ~330 m south of the centre, and a tiny copse right next to it.
    sq = [(50.7125, 7.06), (50.7125, 7.074), (50.7035, 7.074), (50.7035, 7.06), (50.7125, 7.06)]
    tiny = [(50.7156, 7.0646), (50.7156, 7.0647), (50.7157, 7.0647), (50.7156, 7.0646)]
    greens = [
        {
            "type": "way",
            "tags": {"landuse": "forest", "name": "Kottenforst"},
            "geometry": [{"lat": a, "lon": b} for a, b in sq],
        },
        {"type": "way", "tags": {"natural": "wood"}, "geometry": [{"lat": a, "lon": b} for a, b in tiny]},
    ]
    s = amenities.summarise(centre, pois, greens)
    assert s["supermarket"] == {"m": 56, "name": "Markt A"} and s["supermarkets_1km"] == 1
    assert s["primary_school"]["name"] == "KGS Grundschule" and s["secondary_school"]["name"] == "Städt. Gymnasium"
    assert s["forest"]["name"] == "Kottenforst" and 300 < s["forest"]["m"] < 360  # the copse is ignored
    assert s["rail"]["m"] == 500 and s["bus_stops_500m"] == 1
    assert 2 < s["hbf_km"] < 4
    # A forest relation: open member segments, sized by its bounding box.
    rel = {
        "type": "relation",
        "tags": {"landuse": "forest", "name": "Kottenforst"},
        "bounds": {"minlat": 50.61, "minlon": 7.02, "maxlat": 50.70, "maxlon": 7.13},
        "members": [{"geometry": [{"lat": 50.7125, "lon": 7.06}, {"lat": 50.7125, "lon": 7.074}]}],
    }
    s2 = amenities.summarise(centre, [], [rel])
    assert s2["forest"] is not None and s2["forest"]["name"] == "Kottenforst" and s2["forest"]["m"] < 400
    inside = amenities.ring_distance((50.708, 7.067), sq)
    assert inside == 0.0


def test_filters_apply_to_stored_offers_and_same_portal_duplicates() -> None:
    feed = store.load(Path("/nonexistent"))
    a = Offer("kleinanzeigen", "a", "u1", "house", "Schönes Haus", 600000, 150, 5, "53125", "Röttgen")
    b = Offer("kleinanzeigen", "b", "u2", "house", "Schönes Haus", 600000, 150, 5, "53125", "Röttgen")
    store.merge(feed, [CrawlResult("kleinanzeigen", [a, b], 1)], "2026-11-15", {})
    assert feed["offers"]["kleinanzeigen:a"]["same_as"] == ["kleinanzeigen:b"]
    feed["offers"]["kleinanzeigen:a"]["title"] = "Doppelhauspartner gesucht"
    store.merge(feed, [], "2026-11-16", {})
    assert "kleinanzeigen:a" not in feed["offers"]


# --- robustness: a stalling or broken portal never stops the run ---------------------------------


class SlowSource:
    """Every page links to a new page – an endless crawl unless something stops it."""

    name = "kleinanzeigen"
    label = "Slow"

    def seeds(self) -> list[str]:
        return ["p0"]

    def parse(self, html: str, url: str) -> Page:
        if url.startswith("x"):
            raise ValueError("markup changed")
        n = int(url[1:])
        return Page(offers=[_offer(url, 400000)], follow=[f"p{n + 1}", f"x{n}"])


def test_crawl_stops_on_time_budget_and_survives_parse_errors() -> None:
    t = [0.0]

    def clock() -> float:
        t[0] += 10
        return t[0]

    res = crawl(SlowSource(), lambda u: u, max_requests=1000, budget_s=55, clock=clock)
    assert not res.complete and not res.ok
    assert any("time budget" in e for e in res.errors) and any("parse failed" in e for e in res.errors)
    assert res.offers  # what it found before stopping is kept


def test_crawl_stops_on_page_cap() -> None:
    res = crawl(SlowSource(), lambda u: u, max_requests=4)
    assert res.requests == 4 and not res.complete and any("page cap" in e for e in res.errors)


def test_incomplete_crawl_marks_nothing_gone() -> None:
    feed = store.load(Path("/nonexistent"))
    store.merge(feed, [CrawlResult("kleinanzeigen", [_offer("a", 500000), _offer("b", 450000)], 1)], "2026-11-15", {})
    partial = CrawlResult("kleinanzeigen", [_offer("a", 500000)], 3, ["stopped: time budget"], complete=False)
    stats = store.merge(feed, [partial], "2026-11-17", {})
    assert stats["gone"] == 0 and feed["offers"]["kleinanzeigen:b"]["active"] is True


def test_save_is_atomic(tmp_path: Path) -> None:
    p = tmp_path / "feed.json"
    store.save({"updated": "x", "runs": [], "offers": {"b": {}, "a": {}}}, p)
    assert list(store.load(p)["offers"]) == ["a", "b"] and not list(tmp_path.glob("*.tmp"))


def test_build_skips_broken_data_file(tmp_path: Path) -> None:
    import build

    bad = tmp_path / "feed.json"
    bad.write_text("{not json", encoding="utf-8")
    assert build.optional_json(bad) is None and build.optional_json(tmp_path / "missing.json") is None


def _home(**kw: object) -> dict:
    return {
        "id": "h",
        "category": "shortlist",
        "type": "flat",
        "district": "Ippendorf",
        "asking": 500000,
        "size_m2": 120,
        "rooms": 4,
        "url": "https://immoscout/h",
    } | kw


def _feed_offer(**kw: object) -> dict:
    price = kw.pop("price", 500000)
    return {
        "source": "immowelt",
        "url": "https://immowelt/x",
        "kind": "flat",
        "district": "Ippendorf",
        "zip": "53127",
        "price": price,
        "size_m2": 120.4,
        "rooms": 4.0,
        "last_seen": "2026-12-01",
        "active": True,
        "price_history": [["2026-11-15", price]],
    } | kw


def test_track_follows_price_drop_and_repost() -> None:
    offers = {
        "a": _feed_offer(price=470000, price_history=[["2026-11-15", 500000], ["2026-12-01", 470000]], active=False),
        "b": _feed_offer(price=465000, url="https://immowelt/y", last_seen="2026-12-20"),  # re-post, near the new price
    }
    s = track.status(_home(), offers)
    assert (s["status"], s["price"], s["keys"]) == ("listed", 465000, ["a", "b"])


@pytest.mark.parametrize(
    "other",
    [
        {"kind": "house"},
        {"rooms": 6.0},
        {"size_m2": 122.0},
        {"price": 440000},
        {"district": "Venusberg", "price": 505000},  # other district name: only an exact price counts
        {"district": "Venusberg", "zip": "53115"},
    ],
)
def test_track_rejects_other_homes(other: dict) -> None:
    offers = {"x": _feed_offer(**other), "zip": _feed_offer(size_m2=80.0)}
    assert track.status(_home(), offers) == {"status": "unknown"}


def test_track_accepts_other_district_name_with_exact_price() -> None:
    offers = {"x": _feed_offer(district="Venusberg"), "zip": _feed_offer(size_m2=80.0)}
    assert track.status(_home(), offers)["keys"] == ["x"]


def test_track_gone_survives_feed_cleanup() -> None:
    gone = track.track([_home()], {"a": _feed_offer(active=False, gone="2026-12-03")}, {})
    assert (gone["h"]["status"], gone["h"]["gone"]) == ("gone", "2026-12-03")
    assert track.track([_home()], {}, gone) == gone


# --- re-posted ads -------------------------------------------------------------------------------


def _run(feed: dict, day: str, *offers: Offer) -> dict[str, int]:
    return store.merge(feed, [CrawlResult("kleinanzeigen", list(offers), 1)], day, {})


def test_repost_keeps_date_and_prices_and_is_not_new() -> None:
    feed = store.load(Path("/nonexistent"))
    _run(feed, "2026-11-15", _offer("a", 500000))
    s = _run(feed, "2026-11-20", _offer("b", 470000, size=120.3))
    assert (s["new"], s["reposted"], s["gone"]) == (0, 1, 0)
    _run(feed, "2026-11-25", _offer("c", 470000, size=120.9))
    c = feed["offers"]["kleinanzeigen:c"]
    assert (c["listed_since"], c["reposts"]) == ("2026-11-15", 2)
    assert full_history(c) == [["2026-11-15", 500000], ["2026-11-20", 470000]]
    assert feed["offers"]["kleinanzeigen:b"]["replaced_by"] == "kleinanzeigen:c"
    # The feed forgets old offers after 60 days; the history stays with the live ad.
    _run(feed, "2027-02-15", _offer("c", 470000, size=120.9))
    assert list(feed["offers"]) == ["kleinanzeigen:c"]
    assert feed["offers"]["kleinanzeigen:c"]["listed_since"] == "2026-11-15"
    assert feed["offers"]["kleinanzeigen:c"]["reposts"] == 2


@pytest.mark.parametrize("new", [_offer("b", 400000), _offer("b", 500000, size=123), _offer("b", 440000, size=120.8)])
def test_different_home_is_no_repost(new: Offer) -> None:
    feed = store.load(Path("/nonexistent"))
    _run(feed, "2026-11-15", _offer("a", 500000))
    s = _run(feed, "2026-11-20", new)
    assert (s["new"], s["reposted"], s["gone"]) == (1, 0, 1)


def test_ads_online_together_are_not_reposts_but_shared_ancestor_merges_them() -> None:
    feed = store.load(Path("/nonexistent"))
    _run(feed, "2026-11-15", _offer("a", 500000))
    _run(feed, "2026-11-16", _offer("a", 500000), _offer("b", 500000))
    assert "reposts" not in feed["offers"]["kleinanzeigen:b"]
    x, y = replace(_offer("x", 500000, size=120.4), title="other title"), _offer("y", 500000, size=120.6)
    _run(feed, "2026-11-20", x, y)
    assert feed["offers"]["kleinanzeigen:x"]["same_as"] == ["kleinanzeigen:y"]


def test_kleinanzeigen_reads_all_pages_from_total() -> None:
    url = search_url("house", "bonn")
    html = '<span>1 - 25 von 322 Ergebnissen</span><a href="/s-haus-kaufen/bonn/seite:2/c208l1038">2</a>'
    follow = Kleinanzeigen().parse(html, url).follow
    assert len(follow) == 12 and follow[-1] == search_url("house", "bonn", 13)
    assert Kleinanzeigen().parse(html.replace("1 - 25", "26 - 50"), search_url("house", "bonn", 2)).follow == []


def test_failed_page_marks_nothing_gone() -> None:
    assert not CrawlResult("kleinanzeigen", [_offer("a", 500000)], 3, ["page x: ReadTimeout"]).ok


def test_track_offline_flag_for_portals_outside_the_feed() -> None:
    home = _home(offline="2026-12-22")
    assert track.status(home, {}) == {"status": "gone", "checked": "2026-12-22", "keys": []}
    assert track.status(home, {"a": _feed_offer()})["status"] == "listed"


def test_track_online_flag_expires() -> None:
    home = _home(online="2026-12-01")
    assert track.status(home, {}, None, "2026-12-15")["status"] == "listed"
    assert track.status(home, {}, None, "2026-12-16")["status"] == "unknown"


def test_getter_retries_dropped_connections_but_not_refusals() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/blocked":
            return httpx.Response(403)
        if len(calls) < 3:
            raise httpx.ReadError("Connection reset by peer")
        return httpx.Response(200, text="ok")

    get = http_getter(httpx.Client(transport=httpx.MockTransport(handler)), 0.0, lambda _: None)
    assert get("https://example.test/list") == "ok"
    assert len(calls) == 3
    with pytest.raises(httpx.HTTPStatusError):
        get("https://example.test/blocked")
    assert calls.count("/blocked") == 1


def _sz_card(ad: str, title: str, price: str, address: str, extra: str = "") -> str:
    return f"""<div class="js-serp-item"><a class="js-item-title-link" href="/immobilien/x-{ad}?t=1">{title}</a>
      <button data-id="{ad}" data-title="{title}" data-price="{price}&nbsp;€ : ''" data-rooms="5" data-space="130,5"
       data-address="{address}" data-image="https://cmcdn.de/a;safescale=130x100,crop=130x100"></button>{extra}</div>"""


def test_sz_parses_ads_and_skips_auctions_and_catalogue_houses() -> None:
    url = "https://immobilienmarkt.sueddeutsche.de/suche/kaufen-haus-in-bonn"
    cards = [
        _sz_card("HAAAAA", "Bonn-Ippendorf: Familienhaus", "598.000,00", "53127 Bonn"),
        _sz_card("HBBBBB", "Haus in ruhiger Lage", "480.000,00", "53340 Meckenheim, Merl"),
        _sz_card("HCCCCC", "Einfamilienhaus", "650.000,00", "53119 Bonn", '<a href="/anbieter/argetra-gmbh-1"></a>'),
        _sz_card("HDDDDD", "Familienhaus", "650.000,00", "53229 Bonn", "zzgl. Baunebenkosten"),
        _sz_card("HEEEEE", "Haus", "500.000,00", "50667 Köln"),
    ]
    html = (
        "".join(cards)
        + '<a href="/suche/kaufen-haus-in-bonn?page=2">2</a><a href="/suche/kaufen-haus-in-bonn?page=3">3</a>'
    )
    page = SzImmobilien().parse(html, url)
    by_id = {o.source_id: o for o in page.offers}
    assert set(by_id) == {"HAAAAA", "HBBBBB", "HDDDDD"}
    first = by_id["HAAAAA"]
    assert (first.price, first.size_m2, first.rooms, first.district) == (598000, 130.5, 5.0, "Ippendorf")
    assert first.url == "https://immobilienmarkt.sueddeutsche.de/immobilien/x-HAAAAA"
    assert by_id["HBBBBB"].district == "Meckenheim"
    assert by_id["HDDDDD"].new_build and not first.new_build
    assert page.follow == [f"{url}?page=2", f"{url}?page=3"]


def test_republished_copy_is_hidden_once_the_original_is_gone() -> None:
    def rec(source: str, active: bool, size: float = 130.0) -> dict[str, object]:
        return {
            "source": source, "kind": "house", "zip": "53127", "size_m2": size, "price": 598000,
            "active": active, "gone": None if active else "2026-12-20",
        }  # fmt: skip

    offers = {"immowelt:1": rec("immowelt", False), "sz:1": rec("sz", True), "sz:2": rec("sz", True, 150.0)}
    store.hide_stale_copies(offers, "2026-12-27")
    assert (offers["sz:1"]["active"], offers["sz:1"]["gone"]) == (False, "2026-12-20")
    assert offers["sz:2"]["active"]  # no known original: nothing speaks against it
    offers = {
        "immowelt:1": rec("immowelt", False),
        "kleinanzeigen:1": rec("kleinanzeigen", True),
        "sz:1": rec("sz", True),
    }
    store.hide_stale_copies(offers, "2026-12-27")
    assert offers["sz:1"]["active"]


def test_homes_without_a_price_are_merged_across_portals() -> None:
    def rec(source: str, rooms: float, size: float = 119.1) -> dict[str, object]:
        return {
            "source": source, "kind": "house", "zip": "53177", "size_m2": size, "rooms": rooms, "price": None,
            "title": source, "active": True,
        }  # fmt: skip

    offers = {
        "immowelt:1": rec("immowelt", 4.5),
        "sz:1": rec("sz", 5.0),
        "sz:2": rec("sz", 8.0),
        "sz:3": rec("sz", 5.0, 99),
    }
    store.link_duplicates(offers)
    assert offers["immowelt:1"]["same_as"] == ["sz:1"]
    assert "same_as" not in offers["sz:2"] and "same_as" not in offers["sz:3"]


@pytest.mark.parametrize(
    ("kind", "price", "title", "expected"),
    [
        ("house", 684724, "Doppelhaushälfte mit Keller", True),
        ("house", 664990, "Wo Familie auf Eleganz trifft!", True),
        ("house", 447676, "Modernisiertes Einfamilienhaus", False),
        ("house", 299999, "Haus", False),
        ("house", 288750, "Reihenhaus", False),
        ("house", None, "Haus", False),
        ("flat", 243210, "Wohnung", False),
    ],
)
def test_catalogue_prices(kind: str, price: int | None, title: str, expected: bool) -> None:
    assert is_catalogue_price(kind, price, title) is expected


@pytest.mark.parametrize(
    ("titles", "size", "rooms", "expected"),
    [
        (["Mehrfamilienhaus"], 369.0, 12.0, "multi"),
        (["Mehrfamilienhaus", "Großzügiges Zweifamilienhaus"], 260.0, 8.0, None),
        (["Mehrfamilienhaus"], 180.0, 7.0, None),
        (["Einfamilienhaus · als Kapitalanlage geeignet"], 140.0, 5.0, None),
        (["Wohnung", "Solide vermietete 4-Zimmer-Wohnung"], 100.0, 4.0, "let"),
        (["Unvermietet: schöne Wohnung"], 100.0, 4.0, None),
        (["Für Kapitalanleger oder Selbstnutzer"], 100.0, 4.0, None),
        (["Gewerbeobjekt · als Kapitalanlage geeignet"], 710.0, None, "commercial"),
        (["Mehrfamilienhaus", "Wohnen & Kapitalanlage: Modernisiertes Zweifamilienhaus"], 173.0, 6.0, None),
        (["Mehrfamilienhaus", "Zwei Wohnungen, eine Familie / Rendite-Upgrade"], 183.0, 9.0, None),
        (["Attraktives Mehrfamilienhaus als solide Kapitalanlage"], 210.0, None, "let"),
        (["Vermietetes Zweifamilienhaus"], 173.0, 6.0, "let"),
        (["Haus mit Nießbrauchrecht"], 120.0, 5.0, "rights"),
        (["Familienhaus mit Garten"], 140.0, 5.0, None),
    ],
)
def test_purpose(titles: list[str], size: float, rooms: float | None, expected: str | None) -> None:
    assert purpose(titles, size, rooms) == expected


def test_leasehold_and_beuel_borough() -> None:
    assert is_leasehold(["Reihenhaus auf Erbpachtgrundstück"]) and not is_leasehold(["Reihenhaus"])
    assert clean_location("Beuel, Bonn (53225)") == ("53225", "Beuel-Mitte")
    assert clean_location("53229 Beuel") == ("53229", None)
    assert clean_location("53229 Pützchen/Bechlinghoven") == ("53229", "Pützchen")


def test_track_ignores_a_lookalike_on_the_same_portal() -> None:
    own = _feed_offer(source="kleinanzeigen", url="https://k/own")
    twin = _feed_offer(source="kleinanzeigen", url="https://k/twin")
    home = _home(url="https://k/own")
    assert track.match(home, {"own": own, "twin": twin}, ["own", "twin"]) == ["own"]
    own["active"] = False  # a re-post under a new id still counts
    assert track.match(home, {"own": own, "twin": twin}) == ["own", "twin"]


@pytest.mark.parametrize(
    ("title", "kept"),
    [
        ("Familie mit drei Kindern sucht freistehendes Einfamilienhaus", False),
        ("SUCHE 3 - 5 Zimmer Wohnung zum Kauf", False),
        ("Eigentumswohnung mit Balkon gesucht.", False),
        ("Haus sucht Familie!", True),
        ("Kapitalanlage gesucht? Solide 4-Zimmer-Wohnung mit Loggia", True),
    ],
)
def test_wanted_ads_are_dropped(title: str, kept: bool) -> None:
    config = store.load(Path(__file__).parent.parent / "data" / "feed_config.json")
    assert store.keep_record(_feed_offer(title=title), config) is kept


def test_east_of_the_rhine_is_searched_for_houses_only() -> None:
    assert clean_location("53773 Hennef (Sieg), Beispielweg 3") == ("53773", "Hennef")
    assert in_area("51570") and not in_area("51545")
    for src in (Immowelt(), Kleinanzeigen(), OhneMakler(), SzImmobilien()):
        east = [u for u in src.seeds() if "windeck" in u]
        assert len(east) == 1 and "haus" in east[0]
    house = replace(_offer("1", 500_000), kind="house", zip="53773")
    assert store.keep(house, {}) and not store.keep(replace(house, kind="flat"), {})


def test_track_follows_village_homes_through_copies_only() -> None:
    home = _home(district="Königswinter-Eudenbach", url="https://k/own")
    town = {"district": "Königswinter", "zip": "53639"}
    offers = {
        "own": _feed_offer(source="kleinanzeigen", url="https://k/own", same_as=["copy"], **town),
        "copy": _feed_offer(url="https://i/copy", **town),
        "lookalike": _feed_offer(url="https://i/other", **town),
    }
    assert track.match(home, offers) == ["copy", "own"]
    offers["own"]["active"] = False
    assert track.status(home, offers, {"keys": ["copy", "own"]})["status"] == "listed"
