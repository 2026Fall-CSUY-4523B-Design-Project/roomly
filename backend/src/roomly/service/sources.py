"""Listing source adapters (SSDS §9.1 SourceAdapter, EXT-03): the only code that reads listing platforms.

Each adapter turns its source's own format into ``FetchedRecord``s: the item's id at the source,
its link, the raw values as received, and the normalized listing columns. Values the source does
not give stay None (Unknown), never zero or "no" (R-2.2). A failed fetch raises ``FetchError``.
A fetch says whether it is ``complete``: whether it holds everything the source currently lists,
so that an item missing from it is gone from the source rather than not read (an adapter that
pages through a source may stop early).

- ``SampleFeedAdapter``: the simulator of a feed (§16.1), standing in for a listings platform.
  Synthetic and offline, over the places in ``sample_catalog``; it can simulate a market that
  changes over time, and has an ``outage`` mode for the failure path.

A source picks its adapter with ``config["adapter"]`` ("samplefeed").
"""

import datetime as dt
import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from roomly.entity import ListingSource
from roomly.service.listing_service import normalize_address
from roomly.service.sample_catalog import ALWAYS_LISTED, SAMPLE_CATALOG

logger = logging.getLogger("roomly.sources")

ZIP = re.compile(r"^[0-9]{5}$")


class FetchError(Exception):
    """The source could not be read. The run records it and changes no listing (UC-2 alt. 2)."""


@dataclass(frozen=True)
class FetchedRecord:
    external_id: str
    original_url: str | None
    raw_values: dict[str, Any]
    values: dict[str, Any]     # listing columns; address_line is always present
    active: bool = True        # False: the source says the listing is no longer offered


@dataclass(frozen=True)
class Fetch:
    records: list[FetchedRecord]
    # True when ``records`` is everything the source lists now. False when the adapter stopped
    # early, so an item it did not return may still be listed.
    complete: bool = True


class SourceAdapter(Protocol):
    def fetch(self, source: ListingSource) -> Fetch: ...


# --- shared normalization -------------------------------------------------------------------

_UNIT_PREFIX = re.compile(r"^(apt\.?|apartment|unit|suite|ste\.?|#|no\.?)\s*", re.IGNORECASE)


def unit_of(text: str | None) -> str | None:
    """"Apt 3F" -> "3F". A unit longer than the column allows is Unknown rather than cut."""
    if not text:
        return None
    unit = " ".join(text.split())
    while (stripped := _UNIT_PREFIX.sub("", unit, count=1).strip()) != unit:   # "Unit #12" -> "12"
        unit = stripped
    return unit if 0 < len(unit) <= 20 else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def cents(value: Any) -> int | None:
    number = _number(value)
    return round(number * 100) if number is not None and 0 < number <= 100_000 else None


def whole(value: Any, low: int, high: int) -> int | None:
    number = _number(value)
    return int(number) if number is not None and number == int(number) and low <= number <= high else None


def bathrooms(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and 0 <= number <= 20 else None


def coordinates(lat: Any, lon: Any) -> tuple[float | None, float | None]:
    lat, lon = _number(lat), _number(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    return lat, lon


def postal_code(value: Any) -> str | None:
    return value if isinstance(value, str) and ZIP.match(value) else None


# --- SampleFeed simulator ----------------------------------------------------------------------

SAMPLE_FEED_URL = "https://samplefeed.example/listings/"

# The places the simulator lists, and the moments of its simulated market. Market time is counted
# in periods (a day by default) from SIM_EPOCH; within a period a fetch returns the same thing.
SIM_EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
SIM_PERIOD_HOURS = 24
# Where a listing's rent sits relative to its catalog rent: mostly at or below it, as asking rents
# drift down the longer an apartment stays on the market.
SIM_RENT_STEPS = (-0.08, -0.05, -0.03, -0.02, 0.0, 0.0, 0.0, 0.02, 0.04)
SIM_OFF_MARKET_PERCENT = 10   # share of listings off the market in any period
SIM_OFF_MARKET_PERIODS = 5    # a listing is on or off the market for this many periods at a time


def _draw(*parts: Any) -> int:
    """A stable pseudo-random number: the same parts give the same number in every process."""
    digest = hashlib.sha256(":".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(digest[:8], "big")


def market_period(now: dt.datetime, period_hours: Any = None) -> int:
    try:
        hours = float(period_hours) if period_hours is not None else SIM_PERIOD_HOURS
    except (TypeError, ValueError):
        hours = SIM_PERIOD_HOURS
    return int((now - SIM_EPOCH) // dt.timedelta(hours=max(hours, 1 / 60)))


def market_item(item: dict[str, Any], period: int) -> dict[str, Any] | None:
    """``item`` as the simulated market lists it in ``period``, or None while it is off the market.

    Each listing keeps a rent for 3 to 8 periods, then moves to another step around its catalog
    rent (rounded to $25), and spends about one stretch in ten off the market. Every listing has
    its own phase, so changes are spread over time rather than all landing at once.
    """
    external_id = item["id"]
    phase = _draw(external_id, "phase")
    if external_id not in ALWAYS_LISTED:
        stretch = (period + phase) // SIM_OFF_MARKET_PERIODS
        if _draw(external_id, "listed", stretch) % 100 < SIM_OFF_MARKET_PERCENT:
            return None
    hold = 3 + _draw(external_id, "hold") % 6
    step = SIM_RENT_STEPS[_draw(external_id, "rent", (period + phase) // hold) % len(SIM_RENT_STEPS)]
    return {**item, "rent": int(round(item["rent"] * (1 + step) / 25) * 25)}


class SampleFeedAdapter:
    """The feed simulator, offline and free: it stands in for a paid listings API.

    ``config`` keys:

    - ``mode``: "normal" (default) or "outage", which fails every fetch (the failure path).
    - ``market``: true to simulate a live market: rents change and listings leave and return over
      time (``market_item``), so runs produce price-change and removal alerts. Off by default:
      the plain catalog, the same on every run.
    - ``period_hours``: how long one market period lasts (default 24). Lower it to see the market
      move sooner, e.g. 0.1 for a new period every 6 minutes.
    """

    def __init__(self, clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)) -> None:
        self.clock = clock

    def fetch(self, source: ListingSource) -> Fetch:
        if source.config.get("mode") == "outage":
            raise FetchError("SampleFeed simulator outage mode")
        items: list[dict[str, Any]] = SAMPLE_CATALOG
        if source.config.get("market"):
            period = market_period(self.clock(), source.config.get("period_hours"))
            items = [listed for item in SAMPLE_CATALOG if (listed := market_item(item, period)) is not None]
        return Fetch([self._record(item) for item in items])

    @staticmethod
    def _record(item: dict[str, Any]) -> FetchedRecord:
        lat, lon = coordinates(item.get("lat"), item.get("lon"))
        move_in = item.get("move_in")
        values = {
            "title": item.get("title"), "address_line": normalize_address(item["address"]),
            "unit": unit_of(item.get("unit")), "borough": item.get("borough"), "postal_code": postal_code(item.get("zip")),
            "latitude": lat, "longitude": lon, "advertised_rent_cents": cents(item.get("rent")),
            "bedrooms": whole(item.get("beds"), 0, 20), "bathrooms": bathrooms(item.get("baths")),
            "area_sqft": whole(item.get("sqft"), 1, 100_000),
            "move_in_date": dt.date.fromisoformat(move_in) if move_in else None,
            "min_lease_days": item.get("lease_days"), "amenities": list(item.get("amenities", [])),
            "availability": item.get("availability", "available"), "is_synthetic": True,
        }
        return FetchedRecord(external_id=item["id"], original_url=SAMPLE_FEED_URL + item["id"],
                             raw_values=dict(item), values=values)


# --- choosing an adapter ----------------------------------------------------------------------------

# How often the collector runs a source whose config gives no "interval_minutes".
DEFAULT_INTERVAL_MINUTES = 60


def adapter_name(source: ListingSource) -> str | None:
    name = source.config.get("adapter")
    if name is None and source.name == "SampleFeed":
        return "samplefeed"     # the seeded source predates the "adapter" key
    return name if isinstance(name, str) else None


class AdapterRegistry:
    """The adapters by name. A new listing platform is one more adapter registered here."""

    def __init__(self, clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)) -> None:
        self.adapters: dict[str, SourceAdapter] = {"samplefeed": SampleFeedAdapter(clock)}

    def for_source(self, source: ListingSource) -> SourceAdapter:
        adapter = self.adapters.get(adapter_name(source) or "")
        if adapter is None:
            raise FetchError(f'Unknown adapter: set config "adapter" to one of {", ".join(self.adapters)}')
        return adapter
