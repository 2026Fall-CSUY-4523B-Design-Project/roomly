"""Feed ingestion (UC-2, R-2.1 to R-2.4): the source adapters on their own, then IngestionService
through POST /admin/ingest on Postgres and SQLite. RentCast is never called: its responses are faked.
"""

import datetime as dt
import io
import json
import urllib.error
import urllib.parse

import pytest
from test_services import account, client, listing  # noqa: F401  (client is a fixture)

from roomly.entity import ListingSource
from roomly.mapper.account_mapper import UserMapper
from roomly.mapper.listing_mapper import SourceMapper
from roomly.service.ingestion_service import IngestionService
from roomly.service.sources import (
    SAMPLE_CATALOG,
    AdapterRegistry,
    FetchError,
    RentCastAdapter,
    SampleFeedAdapter,
    borough_of,
    unit_of,
)

T0 = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)


def source(config: dict, name: str = "Feed") -> ListingSource:
    return ListingSource(id=None, name=name, kind="feed", enabled=True, is_synthetic=False, config=config,
                         last_run_at=None, last_error=None, created_at=T0)


def rentcast_item(**overrides) -> dict:
    return {
        "id": "100-Bedford-Ave,-Apt-4B,-Brooklyn,-NY-11211", "formattedAddress": "100 Bedford Ave, Apt 4B, Brooklyn, NY 11211",
        "addressLine1": "100 Bedford Ave", "addressLine2": "Apt 4B", "city": "Brooklyn", "state": "NY",
        "zipCode": "11211", "county": "Kings", "latitude": 40.7195, "longitude": -73.9566,
        "propertyType": "Apartment", "bedrooms": 2, "bathrooms": 1, "squareFootage": 800, "status": "Active",
        "price": 3900, "listingType": "Standard", "listedDate": "2026-11-20T00:00:00.000Z",
        "lastSeenDate": "2026-11-30T00:00:00.000Z", "daysOnMarket": 10,
        "listingAgent": {"name": "A. Agent", "phone": "5550100", "email": "agent@example.com"},
        "listingOffice": {"name": "Some Realty"},
    } | overrides


class FakeRentCast:
    """Stands in for urllib's opener: answers from ``pages`` and records each request."""

    def __init__(self, pages: list | None = None, status: int = 200, body: dict | None = None) -> None:
        self.pages = pages or [[]]
        self.status = status
        self.body = body
        self.requests: list = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if self.status != 200:
            raise urllib.error.HTTPError(request.full_url, self.status, "error", {},
                                         io.BytesIO(json.dumps(self.body or {}).encode()))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        limit, offset = int(query["limit"][0]), int(query["offset"][0])
        page = self.pages[offset // limit] if offset // limit < len(self.pages) else []
        return io.BytesIO(json.dumps(page).encode())


# --- adapters, no database ----------------------------------------------------------------------


@pytest.mark.unit
def test_boroughs_come_from_the_county_then_the_city_and_only_in_new_york():
    assert borough_of("Kings", "Brooklyn", "NY") == "brooklyn"
    assert borough_of("New York County", "New York", "NY") == "manhattan"
    assert borough_of("Queens", "Astoria", "NY") == "queens"
    assert borough_of("Richmond", "Staten Island", "NY") == "staten_island"
    assert borough_of(None, "Bronx", "NY") == "bronx"
    assert borough_of("Hudson", "Jersey City", "NJ") is None
    assert borough_of("Nassau", "Long Beach", "NY") is None


@pytest.mark.unit
def test_units_lose_their_prefix_and_an_overlong_unit_is_unknown():
    assert unit_of("Apt 4B") == "4B"
    assert unit_of("Unit #12") == "12"
    assert unit_of("#3") == "3"
    assert unit_of(None) is None and unit_of("  ") is None
    assert unit_of("x" * 21) is None


@pytest.mark.unit
def test_sample_feed_is_synthetic_and_has_an_outage_mode():
    records = SampleFeedAdapter().fetch(source({"adapter": "samplefeed"}))
    assert len(records) == len(SAMPLE_CATALOG)
    first = records[0]
    assert first.external_id == "sf-20418" and first.original_url.endswith("sf-20418")
    assert first.values["advertised_rent_cents"] == 320_000 and first.values["is_synthetic"] is True
    steinway = next(r for r in records if r.external_id == "sf-20419")
    assert steinway.values["area_sqft"] is None and steinway.values["bathrooms"] is None   # Unknown, not 0
    with pytest.raises(FetchError, match="outage"):
        SampleFeedAdapter().fetch(source({"adapter": "samplefeed", "mode": "outage"}))


@pytest.mark.unit
def test_rentcast_maps_a_listing_and_keeps_no_agent_contact_details():
    fake = FakeRentCast([[rentcast_item()]])
    [record] = RentCastAdapter("key", fake).fetch(source({"adapter": "rentcast"}))
    assert record.values == {
        "address_line": "100 Bedford Ave", "unit": "4B", "borough": "brooklyn", "postal_code": "11211",
        "latitude": 40.7195, "longitude": -73.9566, "advertised_rent_cents": 390_000, "bedrooms": 2,
        "bathrooms": 1.0, "area_sqft": 800, "min_lease_days": 30, "availability": "available", "is_synthetic": False,
    }
    assert record.active and record.original_url is None and record.assumed == {"min_lease_days"}
    assert "listingAgent" not in record.raw_values and "listingOffice" not in record.raw_values
    assert record.raw_values["price"] == 3900

    request = fake.requests[0]
    assert request.get_header("X-api-key") == "key"
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
    assert query["latitude"] == ["40.7128"] and query["radius"] == ["12"] and query["limit"] == ["500"]
    assert query["status"] == ["Active"] and query["offset"] == ["0"]


@pytest.mark.unit
def test_rentcast_unknown_values_stay_unknown_and_bad_items_are_dropped():
    fake = FakeRentCast([[
        rentcast_item(id="a", addressLine2=None, squareFootage=0, price=None, bedrooms=None, latitude=None),
        rentcast_item(id="b", addressLine1=None),            # no address: not a listing Roomly can show
        rentcast_item(id="", addressLine1="1 Main St"),      # no id: cannot be recognized next time
        rentcast_item(id="c", county="Hudson", city="Hoboken", state="NJ", status="Inactive"),
    ]])
    records = {r.external_id: r for r in RentCastAdapter("key", fake).fetch(source({"adapter": "rentcast"}))}
    assert set(records) == {"a", "c"}
    a = records["a"].values
    assert a["unit"] is None and a["area_sqft"] is None and a["advertised_rent_cents"] is None
    assert a["bedrooms"] is None and a["latitude"] is None and a["longitude"] is None
    assert records["c"].values["borough"] is None and not records["c"].active
    assert records["c"].values["availability"] == "unavailable"


@pytest.mark.unit
def test_rentcast_pages_until_a_short_page_within_max_pages():
    items = [rentcast_item(id=f"id-{n}") for n in range(5)]
    fake = FakeRentCast([items[:2], items[2:4], items[4:]])
    records = RentCastAdapter("key", fake).fetch(source({"adapter": "rentcast", "limit": 2, "max_pages": 5}))
    assert [r.external_id for r in records] == [f"id-{n}" for n in range(5)] and len(fake.requests) == 3

    capped = FakeRentCast([items[:2], items[2:4], items[4:]])
    records = RentCastAdapter("key", capped).fetch(source({"adapter": "rentcast", "limit": 2, "max_pages": 2}))
    assert len(records) == 4 and len(capped.requests) == 2      # each page is a billed request


@pytest.mark.unit
def test_rentcast_failures_are_fetch_errors_and_no_match_is_empty():
    with pytest.raises(FetchError, match="ROOMLY_RENTCAST_API_KEY"):
        RentCastAdapter(None, FakeRentCast()).fetch(source({"adapter": "rentcast"}))
    unauthorized = FakeRentCast(status=401, body={"error": "auth/api-key-invalid", "message": "Invalid API key"})
    with pytest.raises(FetchError, match="401: Invalid API key"):
        RentCastAdapter("bad", unauthorized).fetch(source({"adapter": "rentcast"}))
    with pytest.raises(FetchError, match="429"):
        RentCastAdapter("key", FakeRentCast(status=429)).fetch(source({"adapter": "rentcast"}))
    assert RentCastAdapter("key", FakeRentCast(status=404)).fetch(source({"adapter": "rentcast"})) == []


@pytest.mark.unit
def test_a_source_without_a_known_adapter_cannot_be_fetched():
    registry = AdapterRegistry()
    assert isinstance(registry.for_source(source({}, name="SampleFeed")), SampleFeedAdapter)
    with pytest.raises(FetchError, match="Unknown adapter"):
        registry.for_source(source({"adapter": "zillow"}))


# --- through the API ----------------------------------------------------------------------------------


def admin(client, db):  # noqa: F811
    headers, _ = account(client, "admin@example.com")
    with db.transaction() as tx:
        UserMapper(tx).set_role("admin@example.com", "admin")
    return headers


def feed(client, headers, name, config, enabled=True):  # noqa: F811
    response = client.post("/admin/sources", json={"name": name, "kind": "feed", "config": config,
                                                   "enabled": enabled, "is_synthetic": config.get("adapter") != "rentcast"},
                           headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def at(client, when):  # noqa: F811
    client.app.state.services.ingestion.clock = lambda: when


def ingest(client, headers, source_id=None):  # noqa: F811
    params = {} if source_id is None else {"source_id": source_id}
    response = client.post("/admin/ingest", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def search_ids(client):  # noqa: F811
    return {item["id"] for item in client.get("/search", params={"limit": 100}).json()["items"]}


@pytest.mark.integration
def test_sample_feed_run_creates_holds_and_excludes_then_recognizes_every_record(client, db):  # noqa: F811
    headers = admin(client, db)
    sample = feed(client, headers, "SampleFeed", {"adapter": "samplefeed"})
    at(client, T0)

    [run] = ingest(client, headers, sample["id"])
    assert run["error"] is None and run["fetched"] == 9
    assert (run["created"], run["held"], run["excluded"]) == (7, 1, 1)
    assert client.get("/search").json()["total"] == 7
    queued = client.get("/admin/duplicates", headers=headers).json()
    assert queued["total"] == 1 and queued["items"][0]["a"]["original_url"].endswith("sf-20420")
    [source] = [s for s in client.get("/admin/sources", headers=headers).json() if s["id"] == sample["id"]]
    assert dt.datetime.fromisoformat(source["last_run_at"]) == T0 and source["last_error"] is None

    # The same fetch again (same collection time) is a retry: nothing new is stored (R-2.4).
    [retry] = ingest(client, headers, sample["id"])
    assert retry["unchanged"] == 9 and retry["created"] == 0

    # A later run recognizes every item by its id at the source; nothing changed, nothing is added.
    at(client, T0 + dt.timedelta(hours=1))
    [later] = ingest(client, headers)
    assert later["unchanged"] == 9 and client.get("/search").json()["total"] == 7
    assert client.get("/admin/duplicates", headers=headers).json()["total"] == 1

    card = next(i for i in client.get("/search", params={"limit": 100}).json()["items"] if i["address_line"] == "88 Bedford Ave")
    sources = client.get(f"/listings/{card['id']}").json()["sources"]
    assert len(sources) == 2 and {s["source_name"] for s in sources} == {"SampleFeed"}


@pytest.mark.integration
def test_a_feed_record_merges_into_a_confirmed_manual_listing(client, db):  # noqa: F811
    headers = admin(client, db)
    manual = listing(client, headers, address_line="88 Bedford Ave", unit="2R", postal_code="11211",
                     bedrooms=1, bathrooms=1.0, area_sqft=640, advertised_rent_cents=360_000)
    feed(client, headers, "SampleFeed", {"adapter": "samplefeed"})
    at(client, T0)
    [run] = ingest(client, headers)
    assert run["merged"] == 1 and run["created"] == 6
    card = client.get(f"/listings/{manual['id']}").json()
    assert {s["source_name"] for s in card["sources"]} == {"Manual entry", "SampleFeed"}
    assert card["conflicts"]["advertised_rent_cents"]   # 3,600 typed in, 3,650 in the feed
    merged = client.get("/admin/duplicates", params={"status": "merged"}, headers=headers).json()
    assert merged["total"] == 1


@pytest.mark.integration
def test_a_failed_fetch_records_the_error_and_changes_nothing(client, db):  # noqa: F811
    headers = admin(client, db)
    sample = feed(client, headers, "SampleFeed", {"adapter": "samplefeed"})
    at(client, T0)
    ingest(client, headers)
    client.patch(f"/admin/sources/{sample['id']}", json={"config": {"adapter": "samplefeed", "mode": "outage"}},
                 headers=headers)
    at(client, T0 + dt.timedelta(hours=2))
    [run] = ingest(client, headers)
    assert run["error"] == "SampleFeed simulator outage mode" and run["fetched"] == 0
    [source] = client.get("/admin/sources", headers=headers).json()
    assert source["last_error"] == "SampleFeed simulator outage mode"
    assert dt.datetime.fromisoformat(source["last_run_at"]) == T0   # still the last good collection
    assert client.get("/search").json()["total"] == 7


@pytest.mark.integration
def test_ingest_is_for_administrators_and_enabled_feeds_only(client, db):  # noqa: F811
    renter, _ = account(client, "renter@example.com")
    headers = admin(client, db)
    off = feed(client, headers, "Paused feed", {"adapter": "samplefeed"}, enabled=False)
    assert client.post("/admin/ingest", headers=renter).status_code == 403
    assert client.post("/admin/ingest", params={"source_id": off["id"]}, headers=headers).status_code == 409
    listing(client, headers)   # creates the Manual entry source
    manual = next(s for s in client.get("/admin/sources", headers=headers).json() if s["kind"] == "manual")
    assert client.post("/admin/ingest", params={"source_id": manual["id"]}, headers=headers).status_code == 409
    assert client.post("/admin/ingest", params={"source_id": "00000000-0000-0000-0000-000000000000"},
                       headers=headers).status_code == 404
    assert ingest(client, headers) == []   # no enabled feed: nothing runs

    feed(client, headers, "Mystery", {"adapter": "zillow"})
    [run] = ingest(client, headers)
    assert run["error"].startswith("Unknown adapter")


@pytest.mark.integration
def test_rentcast_updates_prices_removes_and_restores_listings(client, db):  # noqa: F811
    headers = admin(client, db)
    rentcast = feed(client, headers, "RentCast", {"adapter": "rentcast", "max_pages": 1})
    fake = FakeRentCast([[rentcast_item(), rentcast_item(id="nj", county="Hudson", city="Hoboken", state="NJ",
                                                         zipCode="07030", addressLine1="1 Hudson St")]])
    client.app.state.services.ingestion.adapters = AdapterRegistry("key", fake)

    at(client, T0)
    [run] = ingest(client, headers, rentcast["id"])
    assert (run["created"], run["excluded"]) == (1, 1)    # Hoboken has no borough: stored, not searchable
    [item] = client.get("/search").json()["items"]
    card = client.get(f"/listings/{item['id']}").json()
    assert card["advertised_rent_cents"] == 390_000 and card["min_lease_days"] == 30
    assert card["sources"][0]["source_name"] == "RentCast" and card["sources"][0]["is_synthetic"] is False
    assert card["move_in_date"] is None and "move_in_date" in card["unknown"]

    # A new rent updates the card and adds a price-history point.
    fake.pages = [[rentcast_item(price=3750)]]
    at(client, T0 + dt.timedelta(days=7))
    [run] = ingest(client, headers)
    assert run["updated"] == 1
    card = client.get(f"/listings/{item['id']}").json()
    assert card["advertised_rent_cents"] == 375_000
    assert [p["rent_cents"] for p in card["price_history"]] == [390_000, 375_000]

    # The source reports it inactive: it leaves search, and comes back when it is listed again.
    fake.pages = [[rentcast_item(price=3750, status="Inactive")]]
    at(client, T0 + dt.timedelta(days=14))
    assert ingest(client, headers)[0]["removed"] == 1
    assert client.get("/search").json()["total"] == 0
    assert client.get(f"/listings/{item['id']}").json()["status"] == "removed"

    fake.pages = [[rentcast_item(price=3750)]]
    at(client, T0 + dt.timedelta(days=21))
    assert ingest(client, headers)[0]["restored"] == 1
    assert search_ids(client) == {item["id"]}


@pytest.mark.integration
def test_rentcast_default_lease_never_replaces_or_contradicts_a_known_one(client, db):  # noqa: F811
    headers = admin(client, db)
    manual = listing(client, headers, address_line="100 Bedford Ave", unit="4B", postal_code="11211",
                     bedrooms=2, bathrooms=1.0, area_sqft=800, advertised_rent_cents=390_000, min_lease_days=365)
    feed(client, headers, "RentCast", {"adapter": "rentcast"})
    client.app.state.services.ingestion.adapters = AdapterRegistry("key", FakeRentCast([[rentcast_item()]]))
    at(client, T0)
    assert ingest(client, headers)[0]["merged"] == 1
    card = client.get(f"/listings/{manual['id']}").json()
    assert card["min_lease_days"] == 365 and "min_lease_days" not in card["conflicts"]

    client.app.state.services.ingestion.adapters = AdapterRegistry(
        "key", FakeRentCast([[rentcast_item(price=3800)]]))
    at(client, T0 + dt.timedelta(days=1))
    assert ingest(client, headers)[0]["updated"] == 1
    card = client.get(f"/listings/{manual['id']}").json()
    assert card["min_lease_days"] == 365 and card["advertised_rent_cents"] == 380_000


@pytest.mark.integration
def test_the_collector_runs_only_sources_whose_interval_has_passed(client, db):  # noqa: F811
    headers = admin(client, db)
    hourly = feed(client, headers, "Hourly", {"adapter": "samplefeed", "interval_minutes": 60})
    ingestion: IngestionService = client.app.state.services.ingestion
    ingestion.clock = lambda: T0
    assert [r.source_name for r in ingestion.run_due()] == ["Hourly"]      # never run: due at once
    ingestion.clock = lambda: T0 + dt.timedelta(minutes=30)
    assert ingestion.run_due() == []
    ingestion.clock = lambda: T0 + dt.timedelta(minutes=61)
    assert [r.source_name for r in ingestion.run_due()] == ["Hourly"]
    with db.transaction() as tx:
        assert SourceMapper(tx).find(hourly["id"]).last_run_at == T0 + dt.timedelta(minutes=61)
