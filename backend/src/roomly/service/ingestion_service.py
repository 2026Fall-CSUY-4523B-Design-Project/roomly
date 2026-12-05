"""Feed ingestion (UC-2, R-2.1 to R-2.4): IngestionService and the collector (SSDS §9.1, §12).

A run fetches one source through its adapter outside any transaction, then stores each record in
its own transaction, so one bad record does not lose the rest:

- an item the source has not sent before goes through ``place_new_record``, the same path as a
  manual entry: a new listing, a merge into a confirmed duplicate, or a hold for review;
- an item seen before adds a new source record to its listing and refreshes the listing's known
  values. A new rent adds a price-history point; values the source no longer gives are kept,
  not erased (absent is Unknown, not a change);
- an item the source reports inactive marks its listing ``removed``, and so does an item a complete
  fetch no longer returns (a fetch cut short by a page cap removes nothing); either way the listing
  returns to search if the source lists it again.

A failed fetch records the error on the source and keeps ``last_run_at`` and every listing as
they were (UC-2 alternative 2). The same fetch stored twice is recognized, never duplicated (R-2.4).

The collector runs a source when its ``interval_minutes`` has passed (weekly for RentCast, hourly
otherwise). After a failed run it backs off: it tries again 5 minutes later, then 10, 20 and so on,
never more often than the source's interval, until a run succeeds.
"""

import datetime as dt
import logging
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from roomly.db import Database, Tx
from roomly.entity import Listing, ListingSource, User
from roomly.mapper.listing_mapper import (
    ListingMapper,
    PriceHistoryMapper,
    SourceMapper,
    SourceRecordMapper,
)
from roomly.service import listing_alerts
from roomly.service.errors import Conflict, Forbidden, NotFound
from roomly.service.listing_service import (
    MERGE_FIELDS,
    in_search_scope,
    place_new_record,
)
from roomly.service.sources import (
    DEFAULT_INTERVAL_MINUTES,
    INTERVAL_MINUTES,
    AdapterRegistry,
    FetchedRecord,
    FetchError,
    adapter_name,
)

logger = logging.getLogger("roomly.ingestion")

RETRY_AFTER_FAILURE = dt.timedelta(minutes=5)   # doubled after each further failure, up to the interval
# Statuses a refresh may move between; under_review and merged belong to the duplicate review.
_REFRESHABLE = frozenset({"searchable", "excluded", "removed"})


@dataclass
class IngestionRun:
    source_id: UUID
    source_name: str
    started_at: dt.datetime
    fetched: int = 0
    complete: bool = True      # False: the fetch stopped at a page cap, so nothing was removed
    counts: Counter[str] = field(default_factory=Counter)
    error: str | None = None


@dataclass(frozen=True)
class _Failures:
    count: int
    last_at: dt.datetime


class IngestionService:
    def __init__(self, db: Database, adapters: AdapterRegistry,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)) -> None:
        self.db = db
        self.adapters = adapters
        self.clock = clock
        self._running: set[UUID] = set()
        # Consecutive failed runs per source, for the collector's backoff. Kept in memory: after a
        # restart a failing source is tried once at once, then backs off again.
        self._failures: dict[UUID, _Failures] = {}
        self._guard = threading.Lock()

    # --- entry points -----------------------------------------------------------------------

    def run(self, admin: User, source_id: UUID | None = None) -> list[IngestionRun]:
        """POST /admin/ingest: one source, or every enabled feed when ``source_id`` is None."""
        if not admin.is_admin:
            raise Forbidden("Administrators only.")
        with self.db.transaction() as tx:
            sources = SourceMapper(tx)
            if source_id is None:
                chosen = sources.list_enabled_feeds()
            else:
                source = sources.find(source_id)
                if source is None:
                    raise NotFound("Listing source not found.")
                if source.kind != "feed":
                    raise Conflict("Only feed sources can be ingested; URL and manual entries arrive one at a time.")
                if not source.enabled:
                    raise Conflict("This source is disabled. Enable it before running it.")
                chosen = [source]
        if source_id is not None:
            return [self.ingest(source) for source in chosen]
        return [self._ingest_or_busy(source) for source in chosen]

    def run_due(self) -> list[IngestionRun]:
        """The collector's tick: every enabled feed whose interval has passed since its last run."""
        now = self.clock()
        with self.db.transaction() as tx:
            due = [s for s in SourceMapper(tx).list_enabled_feeds() if self._is_due(s, now)]
        return [self._ingest_or_busy(source) for source in due]

    def _ingest_or_busy(self, source: ListingSource) -> IngestionRun:
        """In a batch, a source that is already running is reported, not a reason to stop the rest."""
        try:
            return self.ingest(source)
        except Conflict as exc:
            return IngestionRun(source.id, source.name, self.clock(), error=str(exc))

    def ingest(self, source: ListingSource) -> IngestionRun:
        with self._guard:
            if source.id in self._running:
                raise Conflict(f"{source.name} is already running.")
            self._running.add(source.id)
        try:
            return self._ingest(source)
        finally:
            with self._guard:
                self._running.discard(source.id)

    # --- one run ---------------------------------------------------------------------------------

    def _ingest(self, source: ListingSource) -> IngestionRun:
        started = self.clock()
        run = IngestionRun(source.id, source.name, started)
        try:
            fetch = self.adapters.for_source(source).fetch(source)
        except FetchError as exc:
            run.error = str(exc)
            logger.warning("ingestion %s failed: %s", source.name, exc)
            with self._guard:
                previous = self._failures.get(source.id)
                self._failures[source.id] = _Failures((previous.count if previous else 0) + 1, started)
            with self.db.transaction() as tx:
                SourceMapper(tx).record_failure(source.id, run.error)
            return run
        with self._guard:
            self._failures.pop(source.id, None)
        records = fetch.records
        run.fetched, run.complete = len(records), fetch.complete
        for record in records:
            try:
                with self.db.transaction() as tx:
                    run.counts[self._store(tx, source, record, started)] += 1
            except Exception:   # one malformed record must not lose the rest of the run
                logger.exception("ingestion %s: record %s was not stored", source.name, record.external_id)
                run.counts["failed"] += 1
        if fetch.complete:
            self._remove_missing(source, {r.external_id for r in records}, run)
        else:
            logger.info("ingestion %s: fetch stopped at its page cap; listings it did not return are kept",
                        source.name)
        with self.db.transaction() as tx:
            SourceMapper(tx).record_success(source.id, started)
        logger.info("ingestion %s: %d fetched, %s", source.name, run.fetched, dict(run.counts))
        return run

    def _store(self, tx: Tx, source: ListingSource, fetched: FetchedRecord, collected_at: dt.datetime) -> str:
        records = SourceRecordMapper(tx)
        previous = records.latest_for_external(source.id, fetched.external_id)
        if previous is None or previous.listing_id is None:
            if not fetched.active:
                return "skipped"   # never seen and already gone: nothing to show
            placed = place_new_record(
                tx, source=source, values=fetched.values, external_id=fetched.external_id,
                original_url=fetched.original_url, collected_at=collected_at, raw_values=fetched.raw_values,
                submitted_by=None, assumed=fetched.assumed)
            return "unchanged" if placed is None else placed.outcome

        record = records.insert(
            source_id=source.id, listing_id=previous.listing_id, external_id=fetched.external_id,
            original_url=fetched.original_url, collected_at=collected_at, raw_values=fetched.raw_values,
            submitted_by=None)
        if record is None:
            return "unchanged"   # this exact fetch was stored already (a retry)
        listings = ListingMapper(tx)
        own = listings.lock(previous.listing_id)
        assert own is not None, "a source record points at an existing listing"
        listing = _root(listings, own)
        return self._refresh(tx, listing, fetched, record.id, collected_at)

    def _remove_missing(self, source: ListingSource, fetched_ids: set[str], run: IngestionRun) -> None:
        """A complete fetch is everything the source lists now: a listing it no longer returns is
        removed, as if the source had reported it inactive. It returns if the source lists it again."""
        with self.db.transaction() as tx:
            missing = [r for r in SourceRecordMapper(tx).latest_per_external(source.id)
                       if r.external_id not in fetched_ids]
        for record in missing:
            try:
                with self.db.transaction() as tx:
                    listings = ListingMapper(tx)
                    own = listings.lock(record.listing_id)
                    if own is None:
                        continue
                    listing = _root(listings, own)
                    if SourceRecordMapper(tx).in_fetch(source.id, listing.id, run.started_at):
                        continue   # another item of this fetch, merged into the same listing, is still listed
                    if listing.status in _REFRESHABLE and listing.status != "removed":
                        listing_alerts.removed(tx, listing, run.started_at)
                        listings.update(listing.id, {"status": "removed"})
                        run.counts["removed"] += 1
            except Exception:
                logger.exception("ingestion %s: listing of %s was not removed", source.name, record.external_id)
                run.counts["failed"] += 1

    def _is_due(self, source: ListingSource, now: dt.datetime) -> bool:
        interval = dt.timedelta(minutes=_interval_minutes(source))
        with self._guard:
            failures = self._failures.get(source.id)
        if failures is not None:
            retry = min(interval, RETRY_AFTER_FAILURE * 2 ** min(failures.count - 1, 20))
            return now - failures.last_at >= retry
        return source.last_run_at is None or now - source.last_run_at >= interval

    @staticmethod
    def _refresh(tx: Tx, listing: Listing, fetched: FetchedRecord, record_id: UUID, at: dt.datetime) -> str:
        """Bring a known listing up to date with the source's latest values."""
        listings = ListingMapper(tx)
        update: dict[str, Any] = {}
        for name in MERGE_FIELDS:
            value, current = fetched.values.get(name), getattr(listing, name)
            if value is None or value == current:
                continue
            if name in fetched.assumed and current is not None:
                continue   # an adapter's default never replaces a value a source actually gave
            update[name] = value
        amenities = fetched.values.get("amenities")
        if amenities and sorted(amenities) != sorted(listing.amenities):
            update["amenities"] = list(amenities)

        rent = update.get("advertised_rent_cents")
        point_id = PriceHistoryMapper(tx).insert(listing.id, record_id, rent, at) if rent is not None else None

        outcome = "updated" if update else "unchanged"
        if listing.status in _REFRESHABLE:
            if not fetched.active:
                status = "removed"
            else:
                refreshed = replace(listing, **update)
                status = "searchable" if in_search_scope(refreshed) else "excluded"
            if status != listing.status:
                update["status"] = status
                outcome = "removed" if status == "removed" else "restored" if listing.status == "removed" else "updated"
        if update.get("status") == "removed":
            listing_alerts.removed(tx, listing, at)   # before the update: it still meets its searches
        if update:
            refreshed = listings.update(listing.id, update)
            old_rent = listing.advertised_rent_cents
            if point_id is not None and old_rent is not None and refreshed.status != "removed":
                listing_alerts.price_changed(tx, refreshed, old_rent, rent, point_id)
        return outcome


def _root(listings: ListingMapper, listing: Listing) -> Listing:
    """A merged listing's values live on the listing it was merged into."""
    seen: set[UUID] = set()
    while listing.status == "merged" and listing.merged_into_id is not None and listing.id not in seen:
        seen.add(listing.id)
        parent = listings.lock(listing.merged_into_id)
        if parent is None:
            break
        listing = parent
    return listing


def _interval_minutes(source: ListingSource) -> float:
    default = INTERVAL_MINUTES.get(adapter_name(source) or "", DEFAULT_INTERVAL_MINUTES)
    try:
        minutes = float(source.config.get("interval_minutes", default))
    except (TypeError, ValueError):
        minutes = default
    return max(minutes, 1.0)


class Collector:
    """The collector thread (SSDS §12): every ``tick_seconds`` it runs the feeds that are due."""

    def __init__(self, ingestion: IngestionService, tick_seconds: float = 60.0) -> None:
        self.ingestion = ingestion
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="roomly-collector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.ingestion.run_due()
            except Conflict:
                pass   # an administrator started the same source by hand; the next tick catches up
            except Exception:
                logger.exception("collector tick failed")
            self._stop.wait(self.tick_seconds)
