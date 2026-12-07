"""Feed ingestion (UC-2, R-2.1 to R-2.4): the SampleFeed simulator on its own, then IngestionService
through POST /admin/ingest on Postgres and SQLite. ``ScriptedFeed`` is a test adapter whose fetch
the test sets, for the paths the simulator does not take on its own: a partial fetch, a source
reporting a listing inactive, a failing source.
"""

import datetime as dt
from collections import Counter

import pytest
from test_services import account, client, listing  # noqa: F401  (client is a fixture)

from roomly.entity import ListingSource
from roomly.mapper.account_mapper import UserMapper
from roomly.mapper.listing_mapper import SourceMapper
from roomly.service.ingestion_service import IngestionService
from roomly.service.sample_catalog import ALWAYS_LISTED
from roomly.service.sources import (
    SAMPLE_CATALOG,
    AdapterRegistry,
    Fetch,
    FetchedRecord,
    FetchError,
    SampleFeedAdapter,
    market_item,
    market_period,
    unit_of,
)

T0 = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)
# Every catalog item but the held Harlem duplicate and the short stay (R-2.1).
SEARCHABLE = len(SAMPLE_CATALOG) - 2


def source(config: dict, name: str = "Feed") -> ListingSource:
    return ListingSource(id=None, name=name, kind="feed", enabled=True, is_synthetic=False, config=config,
                         last_run_at=None, last_error=None, created_at=T0)


def feed_record(external_id: str = "bedford-4b", *, active: bool = True, **values) -> FetchedRecord:
    """One item of a scripted feed, already normalized: 100 Bedford Ave 4B unless ``values`` say otherwise."""
    return FetchedRecord(
        external_id=external_id, original_url=f"https://feed.example/{external_id}", raw_values={"id": external_id},
        values={
            "address_line": "100 Bedford Ave", "unit": "4B", "borough": "brooklyn", "postal_code": "11211",
            "latitude": 40.7195, "longitude": -73.9566, "advertised_rent_cents": 390_000, "bedrooms": 2,
            "bathrooms": 1.0, "area_sqft": 800, "min_lease_days": 365,
            "availability": "available" if active else "unavailable", "is_synthetic": False,
        } | values,
        active=active)


class ScriptedFeed:
    """A test adapter: each fetch returns ``records``, marked ``complete`` or not, or fails with ``error``."""

    def __init__(self, records: list[FetchedRecord] | None = None, complete: bool = True,
                 error: str | None = None) -> None:
        self.records = records or []
        self.complete = complete
        self.error = error

    def fetch(self, source) -> Fetch:
        if self.error is not None:
            raise FetchError(self.error)
        return Fetch(list(self.records), self.complete)


def scripted(client, script: ScriptedFeed) -> ScriptedFeed:  # noqa: F811
    """Register ``script`` as the "scripted" adapter of the app under test."""
    client.app.state.services.ingestion.adapters.adapters["scripted"] = script
    return script


# --- adapters, no database ----------------------------------------------------------------------


@pytest.mark.unit
def test_units_lose_their_prefix_and_an_overlong_unit_is_unknown():
    assert unit_of("Apt 4B") == "4B"
    assert unit_of("Unit #12") == "12"
    assert unit_of("#3") == "3"
    assert unit_of(None) is None and unit_of("  ") is None
    assert unit_of("x" * 21) is None


@pytest.mark.unit
def test_sample_feed_is_synthetic_and_has_an_outage_mode():
    fetch = SampleFeedAdapter().fetch(source({"adapter": "samplefeed"}))
    records = fetch.records
    assert fetch.complete
    assert len(records) == len(SAMPLE_CATALOG)
    first = records[0]
    assert first.external_id == "sf-20418" and first.original_url.endswith("sf-20418")
    assert first.values["advertised_rent_cents"] == 320_000 and first.values["is_synthetic"] is True
    steinway = next(r for r in records if r.external_id == "sf-20419")
    assert steinway.values["area_sqft"] is None and steinway.values["bathrooms"] is None   # Unknown, not 0
    with pytest.raises(FetchError, match="outage"):
        SampleFeedAdapter().fetch(source({"adapter": "samplefeed", "mode": "outage"}))


@pytest.mark.unit
def test_the_catalog_ids_and_places_are_unique_and_every_place_is_in_a_borough():
    ids = [item["id"] for item in SAMPLE_CATALOG]
    assert len(ids) == len(set(ids)) >= 40
    places = [(item["address"], item.get("unit")) for item in SAMPLE_CATALOG if item["id"] != "sf-20421"]
    assert len(places) == len(set(places))   # only the deliberate Harlem pair shares a unit
    assert {item["borough"] for item in SAMPLE_CATALOG} == {"manhattan", "brooklyn", "queens", "bronx", "staten_island"}


@pytest.mark.unit
def test_the_simulated_market_is_stable_within_a_period_and_moves_between_periods():
    market = SampleFeedAdapter(clock=lambda: T0)
    config = {"adapter": "samplefeed", "market": True}
    first = {r.external_id: r.values["advertised_rent_cents"] for r in market.fetch(source(config)).records}
    again = {r.external_id: r.values["advertised_rent_cents"] for r in market.fetch(source(config)).records}
    assert first == again and ALWAYS_LISTED <= first.keys()

    base = {item["id"]: item["rent"] for item in SAMPLE_CATALOG}
    period = market_period(T0)
    seen_off, seen_rents = set(), {i: set() for i in base}
    for p in range(period, period + 60):
        for item in SAMPLE_CATALOG:
            listed = market_item(item, p)
            if listed is None:
                seen_off.add(item["id"])
                continue
            assert listed["rent"] % 25 == 0 and 0.9 * base[item["id"]] <= listed["rent"] <= 1.05 * base[item["id"]]
            seen_rents[item["id"]].add(listed["rent"])
    assert seen_off and not seen_off & ALWAYS_LISTED        # some leave the market; the seed's fixtures never do
    assert sum(len(r) > 1 for r in seen_rents.values()) > len(base) // 2   # most rents change over two months

    # A shorter period moves the market sooner: one hour later is already another period.
    assert market_period(T0 + dt.timedelta(hours=1), 0.5) == market_period(T0, 0.5) + 2
    assert market_period(T0 + dt.timedelta(hours=1)) == market_period(T0)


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
                                                   "enabled": enabled, "is_synthetic": config.get("adapter") == "samplefeed"},
                           headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def at(client, when):  # noqa: F811
    """Set the time of the next run, for the ingestion service and the simulator's market alike."""
    ingestion = client.app.state.services.ingestion
    ingestion.clock = lambda: when
    simulator = ingestion.adapters.adapters.get("samplefeed") if isinstance(ingestion.adapters, AdapterRegistry) else None
    if isinstance(simulator, SampleFeedAdapter):
        simulator.clock = lambda: when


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
    assert run["error"] is None and run["fetched"] == len(SAMPLE_CATALOG)
    assert (run["created"], run["held"], run["excluded"]) == (len(SAMPLE_CATALOG) - 2, 1, 1)
    assert client.get("/search").json()["total"] == SEARCHABLE
    queued = client.get("/admin/duplicates", headers=headers).json()
    assert queued["total"] == 1 and queued["items"][0]["a"]["original_url"].endswith("sf-20420")
    [source] = [s for s in client.get("/admin/sources", headers=headers).json() if s["id"] == sample["id"]]
    assert dt.datetime.fromisoformat(source["last_run_at"]) == T0 and source["last_error"] is None

    # The same fetch again (same collection time) is a retry: nothing new is stored (R-2.4).
    [retry] = ingest(client, headers, sample["id"])
    assert retry["unchanged"] == len(SAMPLE_CATALOG) and retry["created"] == 0

    # A later run recognizes every item by its id at the source; nothing changed, nothing is added.
    at(client, T0 + dt.timedelta(hours=1))
    [later] = ingest(client, headers)
    assert later["unchanged"] == len(SAMPLE_CATALOG) and client.get("/search").json()["total"] == SEARCHABLE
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
    assert run["merged"] == 1 and run["created"] == len(SAMPLE_CATALOG) - 3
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
    assert client.get("/search").json()["total"] == SEARCHABLE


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
def test_a_feed_updates_prices_removes_and_restores_listings(client, db):  # noqa: F811
    headers = admin(client, db)
    source = feed(client, headers, "Scripted", {"adapter": "scripted"})
    script = scripted(client, ScriptedFeed([
        feed_record(), feed_record("hoboken", address_line="1 Hudson St", unit=None, borough=None, postal_code="07030")]))

    at(client, T0)
    [run] = ingest(client, headers, source["id"])
    assert (run["created"], run["excluded"]) == (1, 1)    # no borough: stored, not searchable
    [item] = client.get("/search").json()["items"]
    card = client.get(f"/listings/{item['id']}").json()
    assert card["advertised_rent_cents"] == 390_000 and card["area_sqft"] == 800
    assert card["sources"][0]["source_name"] == "Scripted" and card["sources"][0]["is_synthetic"] is False
    assert card["move_in_date"] is None and "move_in_date" in card["unknown"]

    # A new rent updates the card and adds a price-history point. A value the source no longer
    # gives is kept: absent is Unknown, not a change.
    script.records = [feed_record(advertised_rent_cents=375_000, area_sqft=None)]
    at(client, T0 + dt.timedelta(days=7))
    [run] = ingest(client, headers)
    assert run["updated"] == 1
    card = client.get(f"/listings/{item['id']}").json()
    assert card["advertised_rent_cents"] == 375_000 and card["area_sqft"] == 800
    assert [p["rent_cents"] for p in card["price_history"]] == [390_000, 375_000]

    # The source reports it inactive: it leaves search, and comes back when it is listed again.
    script.records = [feed_record(advertised_rent_cents=375_000, active=False)]
    at(client, T0 + dt.timedelta(days=14))
    assert ingest(client, headers)[0]["removed"] == 1
    assert client.get("/search").json()["total"] == 0
    assert client.get(f"/listings/{item['id']}").json()["status"] == "removed"

    script.records = [feed_record(advertised_rent_cents=375_000)]
    at(client, T0 + dt.timedelta(days=21))
    assert ingest(client, headers)[0]["restored"] == 1
    assert search_ids(client) == {item["id"]}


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


class ListedFeed:
    """A SampleFeed that lists only some of its catalog."""

    def __init__(self, ids: set[str]) -> None:
        self.ids = ids

    def fetch(self, source):
        return Fetch([SampleFeedAdapter._record(item) for item in SAMPLE_CATALOG if item["id"] in self.ids])


@pytest.mark.integration
def test_a_complete_fetch_removes_what_the_source_no_longer_lists_and_a_partial_one_does_not(client, db):  # noqa: F811
    headers = admin(client, db)
    feed(client, headers, "Scripted", {"adapter": "scripted"})
    a, b = feed_record(), feed_record("b", address_line="200 Bedford Ave", unit=None)
    script = scripted(client, ScriptedFeed([a, b]))
    at(client, T0)
    [run] = ingest(client, headers)
    assert run["created"] == 2 and run["complete"] is True
    both = search_ids(client)

    # b is gone from the source, which never said it went inactive: the complete fetch removes it.
    script.records = [a]
    at(client, T0 + dt.timedelta(days=1))
    [run] = ingest(client, headers)
    assert run["removed"] == 1 and run["unchanged"] == 1
    [kept] = search_ids(client)
    [gone] = both - {kept}
    assert client.get(f"/listings/{gone}").json()["status"] == "removed"

    # Listed again: it comes back.
    script.records = [a, b]
    at(client, T0 + dt.timedelta(days=2))
    assert ingest(client, headers)[0]["restored"] == 1 and search_ids(client) == both

    # A fetch the adapter cut short may have missed b: nothing is removed.
    script.records, script.complete = [a], False
    at(client, T0 + dt.timedelta(days=3))
    [run] = ingest(client, headers)
    assert run["complete"] is False and run["removed"] == 0 and search_ids(client) == both


@pytest.mark.integration
def test_the_simulated_market_changes_rents_and_takes_listings_off_and_back(client, db):  # noqa: F811
    headers = admin(client, db)
    feed(client, headers, "SampleFeed", {"adapter": "samplefeed", "market": True})
    at(client, T0)
    ingest(client, headers)
    totals = Counter()
    for day in range(1, 31):
        at(client, T0 + dt.timedelta(days=day))
        [run] = ingest(client, headers)
        assert run["error"] is None and run["failed"] == 0
        totals.update({k: run[k] for k in ("updated", "removed", "restored", "created")})
    assert totals["updated"] > 0 and totals["removed"] > 0 and totals["restored"] > 0


@pytest.mark.integration
def test_a_merged_listing_stays_while_another_of_its_items_is_listed(client, db):  # noqa: F811
    headers = admin(client, db)
    feed(client, headers, "SampleFeed", {"adapter": "samplefeed"})
    at(client, T0)
    ingest(client, headers)
    [candidate] = client.get("/admin/duplicates", headers=headers).json()["items"]   # sf-20420 and sf-20421
    assert client.post(f"/admin/duplicates/{candidate['id']}/merge", headers=headers).status_code == 200
    before = search_ids(client)

    every = {item["id"] for item in SAMPLE_CATALOG}
    client.app.state.services.ingestion.adapters.adapters["samplefeed"] = ListedFeed(every - {"sf-20420", "sf-20425"})
    at(client, T0 + dt.timedelta(hours=1))
    [run] = ingest(client, headers)
    assert run["removed"] == 1                 # St. George; the Harlem listing still has sf-20421
    assert len(before - search_ids(client)) == 1


@pytest.mark.integration
def test_the_collector_backs_off_after_failures_and_runs_hourly_by_default(client, db):  # noqa: F811
    headers = admin(client, db)
    feed(client, headers, "Flaky", {"adapter": "scripted", "interval_minutes": 60})
    script = scripted(client, ScriptedFeed(error="the source is down"))
    ingestion: IngestionService = client.app.state.services.ingestion

    def due(minutes):
        ingestion.clock = lambda: T0 + dt.timedelta(minutes=minutes)
        return [r.error is None for r in ingestion.run_due()]

    assert due(0) == [False]                     # fails: retry in 5 minutes, then 10, 20, 40 ...
    assert due(4) == [] and due(5) == [False]
    assert due(14) == [] and due(15) == [False]
    assert due(34) == [] and due(35) == [False]
    assert due(74) == [] and due(75) == [False]
    assert due(134) == [] and due(135) == [False]  # ... but never less often than the interval (60)
    script.error, script.records = None, [feed_record()]
    assert due(194) == [] and due(195) == [True]   # recovered: back on its interval
    assert due(254) == [] and due(255) == [True]

    # A source without an interval runs hourly.
    feed(client, headers, "Default", {"adapter": "scripted"})
    ingestion.clock = lambda: T0 + dt.timedelta(days=1)
    assert [r.source_name for r in ingestion.run_due()] == ["Default", "Flaky"]
    ingestion.clock = lambda: T0 + dt.timedelta(days=1, minutes=59)
    assert ingestion.run_due() == []
    ingestion.clock = lambda: T0 + dt.timedelta(days=1, minutes=60)
    assert [r.source_name for r in ingestion.run_due()] == ["Default", "Flaky"]
