"""immobilienmarkt.sueddeutsche.de – own ads plus ads republished from other portals; ``?page=N`` pagination."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from hausfeed.core import (
    Kind,
    Offer,
    Page,
    clean_location,
    in_area,
    is_new_build,
    match_district,
    parse_area,
    parse_price,
    parse_rooms,
    squash,
)

BASE = "https://immobilienmarkt.sueddeutsche.de"
PLACES = ("bonn", "wachtberg", "alfter", "meckenheim")
EAST_PLACES = (
    "koenigswinter",
    "bad-honnef",
    "sankt-augustin",
    "siegburg",
    "hennef-sieg",
    "lohmar",
    "much",
    "neunkirchen-seelscheid",
    "ruppichteroth",
    "eitorf",
    "windeck",
    "troisdorf",
    "niederkassel",
)  # houses only
SLUGS: dict[Kind, str] = {"flat": "wohnung", "house": "haus"}
MAX_PAGES = 40
# Foreclosure directories sell access to auction data; the price is a court valuation, not an asking price.
AUCTION = re.compile(
    r"argetra|zwangsversteiger|versteigerung|amtsgericht|verkehrswert|innenbesichtigung fand nicht|von außen erkennbar",
    re.IGNORECASE,
)

# Prefab-house catalogues without the word "Neubau": model names and "our villa 16" phrasing.
CATALOGUE = re.compile(
    r"\b(?:life|twin|family|lite|city|village)style \d|\bunser(?:e|en)? (?:stadtvilla|bungalow|doppelhaus|einfamilienhaus)"
    r"|\bdesign[- ](?:haus|\d)|stadtvilla \d|traumgrundstück|grundstücksgerecht|schönes grundstück in|xxl-reihenhaus",
    re.IGNORECASE,
)


def _title_district(title: str) -> str | None:
    """Republished ads only carry the postcode. Trust the title only where it says 'Bonn-X' or 'in X'."""
    m = re.search(r"(?:Bonn\s*[-–/]\s*|\b[Ii]n\s+(?:Bonn[\s-]+)?)([A-ZÄÖÜ][\wäöüß-]+(?: Berg)?)", title)
    return match_district(m.group(1)) if m else None


class SzImmobilien:
    name = "sz"
    label = "SZ Immobilienmarkt"

    def seeds(self) -> list[str]:
        near = [f"{BASE}/suche/kaufen-{s}-in-{p}" for s in SLUGS.values() for p in PLACES]
        return near + [f"{BASE}/suche/kaufen-haus-in-{p}" for p in EAST_PLACES]

    def parse(self, html: str, url: str) -> Page:
        tree = LexborHTMLParser(html)
        kind: Kind = "house" if "/kaufen-haus-" in url else "flat"
        page = Page()
        for card in tree.css(".js-serp-item"):
            button = card.css_first("button[data-id]")
            link = card.css_first("a.js-item-title-link")
            href = link.attributes.get("href") if link else None
            if button is None or not href:
                continue
            data = {k: v or "" for k, v in button.attributes.items()}
            text = card.text(separator=" ", strip=True)
            if AUCTION.search(card.html or ""):
                continue
            zip_code, district = clean_location(data.get("data-address", ""))
            if not in_area(zip_code):
                continue
            title = data.get("data-title", "")
            image = data.get("data-image", "")
            price = parse_price(data.get("data-price", "").split(":")[0])
            page.offers.append(
                Offer(
                    source=self.name,
                    source_id=data["data-id"],
                    url=urljoin(BASE, href.split("?")[0]),
                    kind=kind,
                    title=squash(title),
                    price=price,
                    size_m2=parse_area(f"{data.get('data-space', '')} m²"),
                    rooms=parse_rooms(f"{data.get('data-rooms', '')} Zimmer") or None,
                    zip=zip_code,
                    district=district or _title_district(title),
                    image=re.sub(r";safescale=.*$", ";safescale=543x407,crop=543x407", image) or None,
                    new_build=is_new_build(f"{title} {text}") or bool(CATALOGUE.search(f"{title} {text}")),
                )
            )
        if url in self.seeds():
            pages = max((int(n) for n in re.findall(r'href="/suche/[^"?]+\?page=(\d+)"', html)), default=1)
            page.follow = [f"{url}?page={n}" for n in range(2, min(pages, MAX_PAGES) + 1)]
        return page
