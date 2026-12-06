"""Listing source adapters (SSDS §9.1 SourceAdapter, EXT-03): the only code that reads listing platforms.

Each adapter turns its source's own format into ``FetchedRecord``s: the item's id at the source,
its link, the raw values as received, and the normalized listing columns. Values the source does
not give stay None (Unknown), never zero or "no" (R-2.2). A failed fetch raises ``FetchError``.
A fetch says whether it is ``complete``: whether it holds everything the source currently lists,
so that an item missing from it is gone from the source rather than on a page not read.

- ``SampleFeedAdapter``: the simulator of a feed (§16.1). Synthetic and offline, over the places
  in ``sample_catalog``; it can simulate a market that changes over time, and has an ``outage``
  mode for the failure path.
- ``RentCastAdapter``: RentCast's long-term rental listings API (https://developers.rentcast.io).
  The API key comes from ROOMLY_RENTCAST_API_KEY, never from the source's config, which is stored
  in the database and shown to administrators.

A source picks its adapter with ``config["adapter"]`` ("samplefeed" or "rentcast").
"""

import datetime as dt
import hashlib
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from roomly.entity import ListingSource
from roomly.service.listing_service import MIN_LEASE_DAYS, normalize_address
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
    # Columns the adapter fills with a default rather than a value the source reported. A default
    # never replaces or contradicts a known value from another record.
    assumed: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Fetch:
    records: list[FetchedRecord]
    # True when ``records`` is everything the source lists now. False when the adapter stopped
    # early (a page cap), so an item it did not return may still be listed.
    complete: bool = True


class SourceAdapter(Protocol):
    def fetch(self, source: ListingSource) -> Fetch: ...


# --- shared normalization -------------------------------------------------------------------

BOROUGH_BY_COUNTY = {
    "new york": "manhattan", "kings": "brooklyn", "queens": "queens", "bronx": "bronx", "richmond": "staten_island",
}
BOROUGH_BY_CITY = {
    "manhattan": "manhattan", "new york": "manhattan", "brooklyn": "brooklyn", "bronx": "bronx",
    "the bronx": "bronx", "staten island": "staten_island", "queens": "queens",
}
_UNIT_PREFIX = re.compile(r"^(apt\.?|apartment|unit|suite|ste\.?|#|no\.?)\s*", re.IGNORECASE)


def borough_of(county: str | None, city: str | None, state: str | None) -> str | None:
    """The NYC borough, or None (Unknown, so out of search scope) outside New York City."""
    if state is not None and state.strip().upper() != "NY":
        return None
    if county:
        name = county.strip().lower().removesuffix(" county").strip()
        if name in BOROUGH_BY_COUNTY:
            return BOROUGH_BY_COUNTY[name]
    return BOROUGH_BY_CITY.get((city or "").strip().lower())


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


# --- RentCast ------------------------------------------------------------------------------------

RENTCAST_URL = "https://api.rentcast.io/v1/listings/rental/long-term"
RENTCAST_MAX_LIMIT = 500
RENTCAST_MAX_PAGES = 10
# Lower Manhattan, 12 miles: all five boroughs in one search. One page of 500 is one request, which
# matters on RentCast's free plan (50 requests a month). Places outside NYC come back too; they are
# stored without a borough and stay out of search.
RENTCAST_DEFAULTS: dict[str, Any] = {
    "latitude": 40.7128, "longitude": -74.0060, "radius": 12, "status": "Active", "limit": RENTCAST_MAX_LIMIT,
    "max_pages": 1,
}
_RENTCAST_QUERY = ("city", "state", "zipCode", "latitude", "longitude", "radius", "propertyType", "bedrooms",
                   "bathrooms", "squareFootage", "price", "daysOld", "status")
# Contact details of agents and offices are personal data Roomly does not need; they are not stored.
_RENTCAST_DROPPED = ("listingAgent", "listingOffice", "builder")

Opener = Callable[[urllib.request.Request, float], Any]


def _urlopen(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)


class RentCastAdapter:
    """GET /v1/listings/rental/long-term, page by page.

    ``config`` keys: any of RentCast's search parameters (``city``, ``state``, ``zipCode``,
    ``latitude``/``longitude``/``radius``, ``bedrooms``, ``price``, ``daysOld``, ``status`` …),
    ``limit`` (1-500 per page) and ``max_pages`` (each page is one billed request). A fetch that
    stops at ``max_pages`` on a full page is not complete: there may be more.

    The long-term endpoint lists leases of at least a month, so a RentCast listing is given the
    R-2.1 minimum of 30 days; RentCast does not report the lease term itself. RentCast does not
    give a link to the listing, the move-in date, the broker fee or amenities: those stay Unknown.
    """

    def __init__(self, api_key: str | None, opener: Opener = _urlopen, timeout: float = 20.0) -> None:
        self.api_key = api_key
        self.opener = opener
        self.timeout = timeout

    def fetch(self, source: ListingSource) -> Fetch:
        if not self.api_key:
            raise FetchError("RentCast needs an API key: set ROOMLY_RENTCAST_API_KEY")
        config = {**RENTCAST_DEFAULTS, **source.config}
        limit = max(1, min(int(config.get("limit") or RENTCAST_MAX_LIMIT), RENTCAST_MAX_LIMIT))
        pages = max(1, min(int(config.get("max_pages") or 1), RENTCAST_MAX_PAGES))
        query = {k: config[k] for k in _RENTCAST_QUERY if config.get(k) not in (None, "")}
        records: dict[str, FetchedRecord] = {}
        complete = False
        for page in range(pages):
            items = self._page({**query, "limit": limit, "offset": page * limit})
            for item in items:
                record = self._record(item)
                if record is not None:
                    records.setdefault(record.external_id, record)
            if len(items) < limit:
                complete = True
                break
        return Fetch(list(records.values()), complete)

    def _page(self, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        url = f"{RENTCAST_URL}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(url, headers={"X-Api-Key": self.api_key or "", "Accept": "application/json"})
        try:
            with self.opener(request, self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:      # RentCast answers 404 when nothing matches the search
                return []
            raise FetchError(f"RentCast answered {exc.code}: {_reason(exc)}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FetchError(f"RentCast could not be reached: {exc}") from exc
        except ValueError as exc:
            raise FetchError("RentCast sent a response that is not JSON") from exc
        if not isinstance(body, list):
            raise FetchError("RentCast sent an unexpected response (expected a list of listings)")
        return [item for item in body if isinstance(item, dict)]

    @staticmethod
    def _record(item: dict[str, Any]) -> FetchedRecord | None:
        external_id, address = item.get("id"), item.get("addressLine1")
        if not isinstance(external_id, str) or not external_id or len(external_id) > 200:
            return None
        if not isinstance(address, str) or not address.strip():
            return None
        lat, lon = coordinates(item.get("latitude"), item.get("longitude"))
        active = item.get("status") != "Inactive"
        values = {
            "address_line": normalize_address(address)[:200],
            "unit": unit_of(item.get("addressLine2")),
            "borough": borough_of(item.get("county"), item.get("city"), item.get("state")),
            "postal_code": postal_code(item.get("zipCode")),
            "latitude": lat, "longitude": lon,
            "advertised_rent_cents": cents(item.get("price")),
            "bedrooms": whole(item.get("bedrooms"), 0, 20),
            "bathrooms": bathrooms(item.get("bathrooms")),
            "area_sqft": whole(item.get("squareFootage"), 1, 100_000),
            "min_lease_days": MIN_LEASE_DAYS,
            "availability": "available" if active else "unavailable",
            "is_synthetic": False,
        }
        raw = {k: v for k, v in item.items() if k not in _RENTCAST_DROPPED}
        return FetchedRecord(external_id=external_id, original_url=None, raw_values=raw, values=values, active=active,
                             assumed=frozenset({"min_lease_days"}))


def _reason(exc: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(exc.read().decode("utf-8"))
        return str(body.get("message") or body.get("error") or exc.reason)[:300]
    except (ValueError, AttributeError, OSError):
        return str(exc.reason)


# --- choosing an adapter ----------------------------------------------------------------------------

ADAPTERS = ("samplefeed", "rentcast")
# How often the collector runs a source whose config gives no "interval_minutes". RentCast's free
# plan allows 50 requests a month and each run costs one per page, so RentCast runs weekly.
DEFAULT_INTERVAL_MINUTES = 60
INTERVAL_MINUTES = {"rentcast": 7 * 24 * 60}


def adapter_name(source: ListingSource) -> str | None:
    name = source.config.get("adapter")
    if name is None and source.name == "SampleFeed":
        return "samplefeed"     # the seeded source predates the "adapter" key
    return name if name in ADAPTERS else None


class AdapterRegistry:
    def __init__(self, rentcast_api_key: str | None = None, opener: Opener = _urlopen,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)) -> None:
        self.adapters: dict[str, SourceAdapter] = {
            "samplefeed": SampleFeedAdapter(clock),
            "rentcast": RentCastAdapter(rentcast_api_key, opener),
        }

    def for_source(self, source: ListingSource) -> SourceAdapter:
        name = adapter_name(source)
        if name is None:
            raise FetchError(f'Unknown adapter: set config "adapter" to one of {", ".join(ADAPTERS)}')
        return self.adapters[name]
