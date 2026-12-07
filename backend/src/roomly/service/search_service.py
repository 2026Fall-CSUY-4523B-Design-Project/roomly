"""SearchService (§9.1 control class): hard-constraint search, explained ranking, saved searches,
commute destinations (UC-3).

A search request goes Filtering → Estimating → Ranking → Rendered (Figure 9-6): ListingMapper
applies the hard constraints in one SQL statement, commute estimates are requested, and
RankingService gives every result its factor values, weights, contributions, missing inputs and
total (R-3.3) before the page is cut. Signed-in users are ranked by their stated preferences
(R-3.4); with a group selected each result shows how well it fits each member instead.

Estimating (Figure 9-18): the caller's commute destinations are loaded and RoutingClient is asked
for estimates within 3 seconds (an "approx." estimate after that, UC-3 alt. 1). Every result shows
its commute to each destination with the travel mode and label (R-3.5). A commute limit is a hard
constraint on every destination, and an Unknown commute (no coordinates) fails it. When routing is
down the commute is unavailable, the limit is not applied and the commute factor contributes zero,
so search still returns stored listings (UC-3 alt. 2). The commute ranking factor is a listing's
longest commute; with a group selected, each member's fit uses that member's own destinations.
"""

import datetime as dt
from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import UUID

from roomly.db import Database, Tx
from roomly.dto.search import (
    CommuteDestinationDTO,
    CommuteDestinationRequest,
    CommuteEstimateDTO,
    RankedListingDTO,
    RankingPreferencesDTO,
    RankingPreferencesRequest,
    SavedSearchDTO,
    SavedSearchRequest,
    SearchCriteria,
    SearchPageDTO,
    SearchResultDTO,
    SortOrder,
)
from roomly.entity import CommuteDestination, Listing, SavedSearch, User
from roomly.mapper.account_mapper import UserMapper
from roomly.mapper.group_mapper import MembershipMapper
from roomly.mapper.listing_mapper import ListingFilter, ListingMapper
from roomly.mapper.search_mapper import CommuteMapper, SavedSearchMapper
from roomly.service.access import require_member
from roomly.service.errors import Conflict, NotFound, Unauthorized
from roomly.service.ranking_service import (
    MemberPreferences,
    RankingService,
    effective_weights,
    split_preferences,
)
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


def _longest(results: list[CommuteResult]) -> float | None:
    """The commute ranking factor: the longest trip, Unknown when any destination has no estimate."""
    if not results or any(r.minutes is None for r in results):
        return None
    return float(max(r.minutes for r in results if r.minutes is not None))


def listing_filter(criteria: SearchCriteria) -> ListingFilter:
    """The hard constraints of a search, as the SQL filter (R-3.1)."""
    return ListingFilter(
        min_rent_cents=criteria.min_rent_cents, max_rent_cents=criteria.max_rent_cents,
        boroughs=criteria.boroughs or None, min_bedrooms=criteria.min_bedrooms,
        max_bedrooms=criteria.max_bedrooms, min_area_sqft=criteria.min_area_sqft,
        move_in_from=criteria.move_in_from, move_in_to=criteria.move_in_to,
        amenities=criteria.amenities or None, no_broker_fee=criteria.no_broker_fee,
        south=criteria.south, west=criteria.west, north=criteria.north, east=criteria.east,
    )


class SearchService:
    def __init__(self, db: Database, commutes: CommuteEstimator) -> None:
        self.db = db
        self.ranking = RankingService()
        self.commutes = commutes

    def search(
        self, criteria: SearchCriteria, sort: SortOrder, limit: int, offset: int, *,
        user: User | None = None, weights: Mapping[str, float] | None = None, group_id: UUID | None = None,
    ) -> SearchPageDTO:
        """``weights`` are this search's weights (the request or a saved search); they override the
        signed-in user's stated preferences, which override the defaults. ``group_id`` (members
        only) returns the per-member fit matrix instead of one ranking."""
        filters = listing_filter(criteria)
        notes: list[str] = []
        limit_commute = criteria.max_commute_minutes
        with self.db.transaction() as tx:
            members = None
            member_destinations: dict[UUID, list[CommuteDestination]] = {}
            if group_id is not None:
                if user is None:
                    raise Unauthorized("Sign in to see how listings fit your group.")
                require_member(tx, group_id, user)
                members = self._member_preferences(tx, group_id)
                member_destinations = {m.user_id: CommuteMapper(tx).list_for_user(m.user_id) for m in members}
            destinations = CommuteMapper(tx).list_for_user(user.id) if user else []
            # Filtering: SQL order is the plain sort, and the tie-break of the ranking.
            listings = ListingMapper(tx).search(filters, "newest" if sort == "rank" else sort)
        if limit_commute is not None and not destinations:
            notes.append(NEEDS_DESTINATION if user else SIGN_IN_FOR_COMMUTE)
            limit_commute = None
        # Estimating
        estimates, outage = self.commutes.estimate_all(listings, destinations)
        if outage:
            notes.append(ROUTING_DOWN)
        if limit_commute is not None and not outage:
            unplaced = [d.label for d in destinations if d.latitude is None or d.longitude is None]
            if unplaced:
                notes.append(f"{', '.join(unplaced)} {'has' if len(unplaced) == 1 else 'have'} no location, so no "
                             "listing can be shown within the commute limit. Add coordinates or remove it.")
            listings = [x for x in listings if _within(estimates[x.id], limit_commute)]
        # Ranking
        preferences = user.preferences if user is not None else {}
        if members is not None:
            member_minutes = {}
            for member in members:
                own, _ = self.commutes.estimate_all(listings, member_destinations.get(member.user_id, []))
                member_minutes[member.user_id] = {x.id: _longest(own[x.id]) for x in listings}
            ranked = self._fit_page(listings, members, sort, limit, offset, member_minutes)
        else:
            minutes = {x.id: _longest(estimates[x.id]) for x in listings}
            ranked = self._ranked_page(listings, preferences, weights, sort, limit, offset, minutes)
        items = [SearchResultDTO(**item.model_dump(), commutes=commute_dtos(estimates[item.id])) for item in ranked]
        return SearchPageDTO(items=items, total=len(listings), limit=limit, offset=offset, notes=notes)

    def _ranked_page(
        self, listings: list[Listing], preferences: Mapping[str, Any], weights: Mapping[str, float] | None,
        sort: SortOrder, limit: int, offset: int, commute_minutes: dict[UUID, float | None],
    ) -> list[RankedListingDTO]:
        _, targets = split_preferences(preferences)
        effective = effective_weights(preferences, weights)
        if sort == "rank":
            ranked = self.ranking.rank(listings, effective, targets, commute_minutes)
        else:   # keep the SQL order; every result still carries its breakdown
            explained = self.ranking.explain(listings, effective, targets, commute_minutes)
            ranked = [(listing, explained[listing.id]) for listing in listings]
        return [RankedListingDTO.ranked(listing, ranking=r) for listing, r in ranked[offset:offset + limit]]

    def _fit_page(
        self, listings: list[Listing], members: list[MemberPreferences], sort: SortOrder, limit: int, offset: int,
        member_minutes: dict[UUID, dict[UUID, float | None]],
    ) -> list[RankedListingDTO]:
        matrix = self.ranking.fit_matrix(listings, members, member_commutes=member_minutes)
        ordered = listings
        if sort == "rank":
            # No combined score is shown (UC-3 alt. 5); the order puts first the listing whose
            # least-satisfied member is best served, then the best average fit.
            def key(listing: Listing) -> tuple[float, float]:
                scores = [f.ranking.score or 0.0 for f in matrix[listing.id]]
                return (-min(scores, default=0.0), -sum(scores) / max(len(scores), 1))
            ordered = sorted(listings, key=key)
        return [RankedListingDTO.ranked(listing, fit=matrix[listing.id]) for listing in ordered[offset:offset + limit]]

    @staticmethod
    def _member_preferences(tx: Tx, group_id: UUID) -> list[MemberPreferences]:
        users = UserMapper(tx)
        members = []
        for row in MembershipMapper(tx).list_current(group_id):
            account = users.find(row.user_id)
            if account is None or row.deleted:
                continue
            members.append(MemberPreferences(row.user_id, row.display_name, dict(account.preferences)))
        return members

    def get_preferences(self, user: User) -> RankingPreferencesDTO:
        return RankingPreferencesDTO.from_preferences(dict(user.preferences))

    def set_preferences(self, user: User, req: RankingPreferencesRequest) -> RankingPreferencesDTO:
        with self.db.transaction() as tx:
            updated = UserMapper(tx).set_preferences(user.id, dict(req.preferences))
        return RankingPreferencesDTO.from_preferences(dict(updated.preferences))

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
        weights = {k: float(v) for k, v in saved.weights.items() if isinstance(v, int | float) and not isinstance(v, bool)}
        return self.search(criteria, sort, limit, offset, user=user, weights=weights)

    def new_matches(self, saved: SavedSearch, since: dt.datetime) -> list[Listing] | None:
        """Searchable listings that entered search after ``since`` that meet a saved search, commute limit
        included (R-6.1 new-match alerts). None when the routing service is down and the search has
        a commute limit: the caller tries again later rather than alerting on a guess."""
        criteria = SearchCriteria.model_validate(saved.criteria)
        with self.db.transaction() as tx:
            listings = ListingMapper(tx).search(replace(listing_filter(criteria), listed_after=since), "newest")
            destinations = CommuteMapper(tx).list_for_user(saved.user_id)
        limit = criteria.max_commute_minutes
        if limit is None or not listings or not destinations:
            return listings
        estimates, outage = self.commutes.estimate_all(listings, destinations)
        if outage:
            return None
        return [x for x in listings if _within(estimates[x.id], limit)]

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
