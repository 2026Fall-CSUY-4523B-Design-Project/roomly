"""SearchService (§9.1 control class): hard-constraint search, saved searches, commute destinations.

Following the UC-3 sequence (Figure 9-18) and state diagram (Figure 9-6): the hard constraints run
in SQL (Filtering), then the caller's commute destinations are loaded and RoutingClient is asked for
estimates within 3 seconds (Estimating). A commute limit is a hard constraint on every destination:
an Unknown commute (no coordinates) fails it. When the routing service is down the commute is
shown as unavailable and the limit is not applied, so search still returns stored listings
(UC-3 alt. flow 2). Explained ranking (RankingService, R-3.3) is built separately.
"""

from uuid import UUID

from roomly.db import Database
from roomly.dto.listing import ListingSummaryDTO
from roomly.dto.search import (
    CommuteDestinationDTO,
    CommuteDestinationRequest,
    CommuteEstimateDTO,
    SavedSearchDTO,
    SavedSearchRequest,
    SearchCriteria,
    SearchPageDTO,
    SearchResultDTO,
    SortOrder,
)
from roomly.entity import CommuteDestination, Listing, User
from roomly.mapper.listing_mapper import ListingFilter, ListingMapper
from roomly.mapper.search_mapper import CommuteMapper, SavedSearchMapper
from roomly.service.errors import Conflict, NotFound
from roomly.service.routing import CommuteEstimator, CommuteResult

MAX_DESTINATIONS = 3   # R-3.5
ROUTING_DOWN = "Commute estimates are unavailable right now; results are not filtered by commute."
NEEDS_DESTINATION = "Add a commute destination to filter by commute."
SIGN_IN_FOR_COMMUTE = "Sign in and add a commute destination to filter by commute."


def commute_dtos(results: list[CommuteResult]) -> list[CommuteEstimateDTO]:
    return [CommuteEstimateDTO(destination_id=r.destination_id, label=r.label, mode=r.mode,  # type: ignore[arg-type]
                               minutes=r.minutes, status=r.status) for r in results]


def _within(results: list[CommuteResult], limit: int) -> bool:
    """Every destination is reachable within the limit; an Unknown commute fails (R-3.1)."""
    return all(r.minutes is not None and r.minutes <= limit for r in results)


class SearchService:
    def __init__(self, db: Database, commutes: CommuteEstimator) -> None:
        self.db = db
        self.commutes = commutes

    def search(self, criteria: SearchCriteria, sort: SortOrder, limit: int, offset: int,
               user: User | None = None) -> SearchPageDTO:
        filters = ListingFilter(
            min_rent_cents=criteria.min_rent_cents, max_rent_cents=criteria.max_rent_cents,
            boroughs=criteria.boroughs or None, min_bedrooms=criteria.min_bedrooms,
            max_bedrooms=criteria.max_bedrooms, min_area_sqft=criteria.min_area_sqft,
            move_in_from=criteria.move_in_from, move_in_to=criteria.move_in_to,
            amenities=criteria.amenities or None, no_broker_fee=criteria.no_broker_fee,
            south=criteria.south, west=criteria.west, north=criteria.north, east=criteria.east,
        )
        notes: list[str] = []
        limit_commute = criteria.max_commute_minutes
        with self.db.transaction() as tx:
            destinations: list[CommuteDestination] = CommuteMapper(tx).list_for_user(user.id) if user else []
            if limit_commute is not None and not destinations:
                notes.append(NEEDS_DESTINATION if user else SIGN_IN_FOR_COMMUTE)
                limit_commute = None
            if limit_commute is None:
                listings, total = ListingMapper(tx).search(filters, sort, limit, offset)
            else:
                # The commute is known only after routing, so the limit filters the whole result set.
                listings, total = ListingMapper(tx).search(filters, sort, 10_000, 0)
        estimates, outage = self.commutes.estimate_all(listings, destinations)
        if outage:
            notes.append(ROUTING_DOWN)
        if limit_commute is not None:
            unplaced = [d.label for d in destinations if d.latitude is None or d.longitude is None]
            if unplaced and not outage:
                notes.append(f"{', '.join(unplaced)} {'has' if len(unplaced) == 1 else 'have'} no location, so no "
                             "listing can be shown within the commute limit. Add coordinates or remove it.")
            if not outage:
                listings = [x for x in listings if _within(estimates[x.id], limit_commute)]
            total = len(listings)
            listings = listings[offset:offset + limit]
        return SearchPageDTO(items=[self._result(x, estimates[x.id]) for x in listings],
                             total=total, limit=limit, offset=offset, notes=notes)

    @staticmethod
    def _result(listing: Listing, commutes: list[CommuteResult]) -> SearchResultDTO:
        return SearchResultDTO(**ListingSummaryDTO.from_entity(listing).model_dump(), commutes=commute_dtos(commutes))

    def list_saved(self, user: User) -> list[SavedSearchDTO]:
        with self.db.transaction() as tx:
            return [SavedSearchDTO.from_entity(s) for s in SavedSearchMapper(tx).list_for_user(user.id)]

    def save(self, user: User, req: SavedSearchRequest) -> SavedSearchDTO:
        criteria = req.criteria.model_dump(mode="json", exclude_none=True)
        with self.db.transaction() as tx:
            saved = SavedSearchMapper(tx).insert(user.id, req.name, criteria, req.weights, req.alerts_enabled)
            return SavedSearchDTO.from_entity(saved)

    def run_saved(self, user: User, search_id: UUID, sort: SortOrder, limit: int, offset: int) -> SearchPageDTO:
        with self.db.transaction() as tx:
            saved = SavedSearchMapper(tx).find_for_user(search_id, user.id)
            if saved is None:
                raise NotFound("Saved search not found.")
            criteria = SearchCriteria.model_validate(saved.criteria)
        return self.search(criteria, sort, limit, offset, user)

    def delete_saved(self, user: User, search_id: UUID) -> None:
        with self.db.transaction() as tx:
            if SavedSearchMapper(tx).delete(search_id, user.id) == 0:
                raise NotFound("Saved search not found.")

    def list_destinations(self, user: User) -> list[CommuteDestinationDTO]:
        with self.db.transaction() as tx:
            return [CommuteDestinationDTO.from_entity(d) for d in CommuteMapper(tx).list_for_user(user.id)]

    def add_destination(self, user: User, req: CommuteDestinationRequest) -> CommuteDestinationDTO:
        with self.db.transaction() as tx:
            commutes = CommuteMapper(tx)
            if commutes.count_for_user(user.id) >= MAX_DESTINATIONS:
                raise Conflict(f"You can save at most {MAX_DESTINATIONS} commute destinations.")
            destination = commutes.insert(user.id, req.label, req.address, req.latitude, req.longitude, req.mode)
            return CommuteDestinationDTO.from_entity(destination)

    def delete_destination(self, user: User, destination_id: UUID) -> None:
        with self.db.transaction() as tx:
            if CommuteMapper(tx).delete(destination_id, user.id) == 0:
                raise NotFound("Commute destination not found.")
