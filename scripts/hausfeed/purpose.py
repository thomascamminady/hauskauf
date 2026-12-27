"""Is a home something to live in, or an investment? Judged from the titles of all its ads.

Search results don't say so outright, so this only flags clear cases. Two-family houses and homes with a
separate unit stay: they work well for long family visits.
"""

from __future__ import annotations

import re
from typing import Literal

Purpose = Literal["let", "multi", "commercial", "rights"]

_FLAGS = re.IGNORECASE
_VACANT = re.compile(
    r"nicht vermietet|unvermietet|bezugsfrei|sofort frei|eigennutz|selbstnutz|selbst(?:be)?woh|frei ?lieferbar|eine frei",
    _FLAGS,
)
_LET = re.compile(r"(?<!un)vermietet|nettomiete", _FLAGS)
# Sales talk: also used for homes that are free to move into, so family wording outweighs it.
_INVEST = re.compile(
    r"mieteinnahm|rendite|kapitalanlage(?! geeignet)|kapitalanleger|anlageobjekt|investieren|investment|investor",
    _FLAGS,
)
_FAMILY = re.compile(r"einfamilien|eine familie|(?<!mehr)(?<!-)familienhaus|zuhause", _FLAGS)
_TWO_UNITS = re.compile(
    r"zwei-?familien|2-?familien|zwei (?:wohnungen|wohneinheiten)|einlieger|mehrgenerationen", _FLAGS
)
_MULTI = re.compile(
    r"mehrfamilien|(?:[3-9]|\d\d|drei|vier|fünf|sechs|acht)[ -]?(?:familien|parteien|wohneinheiten|wohnungen)|wohnanlage"
    r"|wohn- und geschäfts",
    _FLAGS,
)
_COMMERCIAL = re.compile(r"gewerbeobjekt|gewerbeeinheit|ladenlokal|bürogebäude|praxisräume|hotel\b|gastronomie", _FLAGS)
_RIGHTS = re.compile(r"nießbrauch|niessbrauch|wohnrecht|leibrente|teilverkauf", _FLAGS)
LEASEHOLD = re.compile(r"erbpacht|erbbau", _FLAGS)
BIG_M2, MANY_ROOMS = 250, 10


def purpose(titles: list[str], size_m2: float | None, rooms: float | None) -> Purpose | None:
    """Why a home isn't one to move into, or None."""
    text = " / ".join(titles)
    if _RIGHTS.search(text):
        return "rights"
    if _COMMERCIAL.search(text):
        return "commercial"
    # Portals label many two-family houses "Mehrfamilienhaus"; only the big ones are apartment buildings.
    big = (size_m2 or 0) >= BIG_M2 or (rooms or 0) >= MANY_ROOMS
    suits_investors = "als kapitalanlage geeignet" in text.lower()
    if _MULTI.search(text) and not _TWO_UNITS.search(text) and (big or suits_investors):
        return "multi"
    if _VACANT.search(text):
        return None
    if _LET.search(text):
        return "let"
    if _INVEST.search(text) and not _TWO_UNITS.search(text) and not _FAMILY.search(text):
        return "let"
    return None


def is_leasehold(titles: list[str]) -> bool:
    """Erbpacht: the price excludes the land, for which a yearly rent is due."""
    return any(LEASEHOLD.search(t) for t in titles)
