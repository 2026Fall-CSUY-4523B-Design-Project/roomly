"""Listing cards, manual Listing Submission and data reports (R-2.1, R-2.2, R-2.3).

Every entry channel stores its records through ``place_new_record``: manual submission here,
feed ingestion in ``ingestion_service``, so a listing is treated the same whatever its channel.
A listing a user submits is held (``under_review``) until an administrator approves it, and is
never merged without one: a possible duplicate is queued for review instead.
"""

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from roomly.db import Database, Tx
from roomly.dto.listing import (
    DerivedValue,
    ListingCardDTO,
    ManualListingRequest,
    PricePointDTO,
    ReportDTO,
    ReportRequest,
    SourceRefDTO,
)
from roomly.entity import Listing, ListingSource, SourceRecord, User
from roomly.mapper.listing_mapper import (
    DuplicateMapper,
    ListingMapper,
    PriceHistoryMapper,
    ReportMapper,
    SourceMapper,
    SourceRecordMapper,
)
from roomly.service.errors import NotFound

MIN_LEASE_DAYS = 30   # R-2.1
MANUAL_SOURCE = "Manual entry"
PRICE_PER_SQFT_FORMULA = "advertised monthly rent ÷ area in sq ft"

# R-2.3: a candidate shares the normalized address and unit, and its postal code and borough do
# not disagree (Unknown on either side is no disagreement). It is a confirmed
# same-unit match only when the unit is named and the facts that describe the apartment agree;
# anything less stays separate for review. Prices are not compared: they change between sources.
CONFIRMED_CONFIDENCE = 0.9
AREA_TOLERANCE = 0.05     # two sources may round the area differently

# Values a merge reconciles: fill what the survivor does not know, record what disagrees.
MERGE_FIELDS = (
    "title", "address_line", "unit", "borough", "postal_code", "latitude", "longitude",
    "advertised_rent_cents", "net_effective_rent_cents", "lease_term_months", "broker_fee_cents",
    "monthly_fees_cents", "bedrooms", "bathrooms", "area_sqft", "move_in_date", "min_lease_days",
    "availability",
)


def normalize_address(address: str) -> str:
    """One spelling for matching: trimmed, single spaces."""
    return " ".join(address.split())


def in_search_scope(listing: Listing) -> bool:
    """R-2.1: a searchable listing is in a borough and leases for at least 30 days."""
    return not scope_problems(listing)


def scope_problems(listing: Listing) -> list[str]:
    """Why a listing cannot be searchable (R-2.1), in words an administrator can act on."""
    problems = []
    if listing.borough is None:
        problems.append("No borough: Roomly lists apartments in the five boroughs only.")
    if listing.min_lease_days is None:
        problems.append("Minimum lease is Unknown: a listing needs one of at least 30 days.")
    elif listing.min_lease_days < MIN_LEASE_DAYS:
        problems.append(f"Minimum lease is {listing.min_lease_days} days: a listing needs one of at least 30 days.")
    return problems


def _same(field: str, mine: Any, theirs: Any) -> bool:
    if field == "area_sqft":
        return abs(mine - theirs) <= AREA_TOLERANCE * max(mine, theirs)
    return Decimal(str(mine)) == Decimal(str(theirs))


def match_confidence(existing: Listing, values: dict[str, Any]) -> float:
    """How sure we are that ``values`` describe the same apartment as ``existing`` (0 to 1).

    Address and unit already match, and the postal codes do not disagree. A named unit adds 0.2;
    a postal code Unknown on either side takes 0.15, so such a match is never confirmed without
    review; each of bedrooms, bathrooms and area that both sides know adds 0.1 when it agrees and
    takes 0.15 when it does not.
    """
    score = 0.5 + (0.2 if existing.unit else 0.0)
    if existing.postal_code is None or values.get("postal_code") is None:
        score -= 0.15
    for field in ("bedrooms", "bathrooms", "area_sqft"):
        mine, theirs = getattr(existing, field), values.get(field)
        if mine is None or theirs is None:
            continue
        score += 0.1 if _same(field, mine, theirs) else -0.15
    return round(min(max(score, 0.0), 1.0), 2)


def _json_value(value: Any) -> Any:
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def merge_listings(tx: Tx, survivor: Listing, newcomer: Listing, first_record: UUID, second_record: UUID) -> None:
    """Fill the survivor's Unknown values and record disagreements, then mark the other listing merged.

    Source records never move: the merged listing points at the survivor, whose card shows both.
    """
    update: dict[str, Any] = {}
    conflicts: dict[str, Any] = dict(survivor.conflicts)
    for field in MERGE_FIELDS:
        mine, theirs = getattr(survivor, field), getattr(newcomer, field)
        if mine is None and theirs is not None:
            update[field] = theirs
        elif mine is not None and theirs is not None and mine != theirs:
            rows = conflicts.get(field, [])
            if not any(row.get("value") == _json_value(theirs) for row in rows):
                conflicts[field] = [
                    *rows,
                    {"source_record_id": str(first_record), "value": _json_value(mine)},
                    {"source_record_id": str(second_record), "value": _json_value(theirs)},
                ]
    if conflicts != survivor.conflicts:
        update["conflicts"] = conflicts
    if update:
        ListingMapper(tx).update(survivor.id, update)
    ListingMapper(tx).set_status(newcomer.id, "merged", survivor.id)


def price_per_sqft(listing: Listing) -> DerivedValue:
    rent, area = listing.advertised_rent_cents, listing.area_sqft
    value = None if rent is None or area is None or area <= 0 else round(rent / area)
    return DerivedValue(value=value, formula=PRICE_PER_SQFT_FORMULA)


class ListingService:
    def __init__(self, db: Database) -> None:
        self.db = db

    def card(self, listing_id: UUID) -> ListingCardDTO:
        with self.db.transaction() as tx:
            listing = ListingMapper(tx).find(listing_id)
            if listing is None:
                raise NotFound("Listing not found.")
            return self._card(tx, listing)

    def submit_manual(self, user: User, req: ManualListingRequest) -> ListingCardDTO:
        """UC-2 basic flow for a manual entry: store the record, normalize, check for duplicates, and
        hold the listing for an administrator."""
        values = req.model_dump(exclude={"original_url"}, mode="python")
        values["address_line"] = normalize_address(req.address_line)
        values["is_synthetic"] = False
        with self.db.transaction() as tx:
            placed = place_new_record(
                tx, source=self._manual_source(tx), values=values, external_id=uuid4().hex,
                original_url=req.original_url, collected_at=dt.datetime.now(dt.UTC),
                raw_values=req.model_dump(mode="json"), submitted_by=user.id, hold=True)
            assert placed is not None, "a fresh external_id cannot collide"
            return self._card(tx, placed.listing)

    def report(self, user: User, listing_id: UUID, req: ReportRequest) -> ReportDTO:
        with self.db.transaction() as tx:
            if ListingMapper(tx).find(listing_id) is None:
                raise NotFound("Listing not found.")
            report = ReportMapper(tx).insert(listing_id, user.id, req.reason, req.details)
            return ReportDTO.from_entity(report)

    @staticmethod
    def _manual_source(tx: Tx) -> ListingSource:
        sources = SourceMapper(tx)
        source = sources.find_by_name(MANUAL_SOURCE)
        if source is None:
            source = sources.insert(MANUAL_SOURCE, "manual", enabled=True, is_synthetic=False, config={})
        return source

    @classmethod
    def card_in(cls, tx: Tx, listing: Listing) -> ListingCardDTO:
        """The card of a listing already read in ``tx``."""
        return cls._card(tx, listing)

    @staticmethod
    def _card(tx: Tx, listing: Listing) -> ListingCardDTO:
        sources = [SourceRefDTO(source_name=v.source_name, source_kind=v.source_kind,
                                is_synthetic=v.is_synthetic, external_id=v.external_id,
                                original_url=v.original_url, collected_at=v.collected_at)
                   for v in SourceRecordMapper(tx).views_for_card(listing.id)]
        history = [PricePointDTO(rent_cents=p.rent_cents, observed_at=p.observed_at)
                   for p in PriceHistoryMapper(tx).list_for_listing(listing.id)]
        return ListingCardDTO.build(listing, price_per_sqft(listing), sources, history)


def _scope_values(values: dict[str, object]) -> bool:
    borough, min_lease_days = values.get("borough"), values.get("min_lease_days")
    return borough is not None and isinstance(min_lease_days, int) and min_lease_days >= MIN_LEASE_DAYS


@dataclass(frozen=True)
class Placement:
    """Where a new record ended up. ``listing`` is the card to show: the survivor after a merge."""

    listing: Listing
    record: SourceRecord
    outcome: Literal["created", "excluded", "held", "pending", "merged"]


def place_new_record(
    tx: Tx, *, source: ListingSource, values: dict[str, Any], external_id: str, original_url: str | None,
    collected_at: dt.datetime, raw_values: dict[str, Any], submitted_by: UUID | None, hold: bool = False,
) -> Placement | None:
    """The shared path of every entry channel (UC-2 steps 2 to 5): store the source record, create
    the listing, and run the duplicate check. ``values`` are normalized listing columns.

    A confirmed same-unit match merges at once; an uncertain one holds the newcomer for review;
    otherwise the listing is searchable when it is in scope (R-2.1, R-2.3). With ``hold`` (a user's
    submission) the listing waits for an administrator ("pending"), and every same-unit match,
    confirmed or not, is queued for review rather than merged. Returns None when the same fetch
    (source, external id, collection time) was already stored: a retry (R-2.4).
    """
    listings = ListingMapper(tx)
    scored = sorted(((match_confidence(c, values), c) for c in
                     listings.find_same_unit(values.get("postal_code"), values.get("borough"),
                                             values["address_line"], values.get("unit"))),
                    key=lambda pair: pair[0], reverse=True)
    confirmed = scored[0][1] if scored and scored[0][0] >= CONFIRMED_CONFIDENCE and not hold else None
    in_scope = _scope_values(values)
    values = {**values, "status": "under_review" if hold or (scored and confirmed is None) else (
        "searchable" if in_scope else "excluded")}

    records = SourceRecordMapper(tx)
    record = records.insert(
        source_id=source.id, listing_id=None, external_id=external_id, original_url=original_url,
        collected_at=collected_at, raw_values=raw_values, submitted_by=submitted_by)
    if record is None:
        return None
    listing = listings.insert(values)
    record = records.attach(record.id, listing.id)
    if values.get("advertised_rent_cents") is not None:
        PriceHistoryMapper(tx).insert(listing.id, record.id, values["advertised_rent_cents"], collected_at)

    duplicates = DuplicateMapper(tx)
    if confirmed is not None:
        # R-2.3: a confirmed same-unit record merges at once. The pair is kept as an
        # already-merged candidate, so an administrator can still split it.
        confidence, survivor = scored[0]
        previous = records.latest_for_listing(survivor.id)
        merge_listings(tx, survivor, listing, previous.id if previous else record.id, record.id)
        if previous is not None and not duplicates.exists_pair(previous.id, record.id):
            duplicates.insert(previous.id, record.id, confidence, status="merged")
        current = listings.find(survivor.id)
        assert current is not None
        return Placement(current, record, "merged")
    for confidence, candidate in scored:
        previous = records.latest_for_listing(candidate.id)
        if previous is not None and not duplicates.exists_pair(previous.id, record.id):
            duplicates.insert(previous.id, record.id, confidence)
    outcome = "held" if scored else "pending" if hold else "created" if in_scope else "excluded"
    return Placement(listing, record, outcome)
