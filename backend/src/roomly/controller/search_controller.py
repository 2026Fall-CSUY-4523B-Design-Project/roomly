"""Search and Ranking use case (UC-3): /search, /saved-searches, /me/commute-destinations,
/me/ranking-preferences."""

import datetime as dt
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import Field

from roomly.controller.base import (
    CurrentUser,
    Limit,
    Offset,
    OptionalUser,
    Svc,
    from_query,
)
from roomly.dto.base import DTO
from roomly.dto.search import (
    CommuteDestinationDTO,
    CommuteDestinationRequest,
    RankingPreferencesDTO,
    RankingPreferencesRequest,
    SavedSearchDTO,
    SavedSearchRequest,
    SearchCriteria,
    SearchPageDTO,
    SortOrder,
    Weights,
)

router = APIRouter(tags=["search"])


class WeightsQuery(DTO):
    weights: Weights = Field(default_factory=dict)


# Guests allowed; a bearer token, when sent, ranks by the caller's stated preferences.
@router.get("/search", summary="Search listings by hard constraints and rank them (guests allowed)",
            openapi_extra={"security": [{}, {"bearerAuth": []}]})
def search(
    svc: Svc,
    user: OptionalUser,
    min_rent_cents: int | None = None,
    max_rent_cents: int | None = None,
    borough: Annotated[list[str] | None, Query()] = None,
    min_bedrooms: int | None = None,
    max_bedrooms: int | None = None,
    min_area_sqft: int | None = None,
    move_in_from: dt.date | None = None,
    move_in_to: dt.date | None = None,
    amenity: Annotated[list[str] | None, Query()] = None,
    no_broker_fee: bool = False,
    max_commute_minutes: int | None = None,
    south: float | None = None,
    west: float | None = None,
    north: float | None = None,
    east: float | None = None,
    weight: Annotated[list[str] | None, Query()] = None,
    group_id: UUID | None = None,
    sort: SortOrder = "rank",
    limit: Limit = 20,
    offset: Offset = 0,
) -> SearchPageDTO:
    """Repeat ``borough`` and ``amenity`` for several values. A listing whose value is Unknown
    fails any active constraint on that value; listings without coordinates fail a viewport.

    Commute (R-3.5): signed in, each result carries its commute to your destinations, and
    ``max_commute_minutes`` keeps listings within that many minutes of every destination.

    Ranking (R-3.3): repeat ``weight=attribute:number`` (0–10) to set how much a factor matters;
    unset factors use the signed-in user's stated preferences, then the defaults. Each result
    carries its ``ranking`` breakdown. With ``group_id`` (members only) each result carries
    ``fit``, one ranking per current member by that member's stated preferences."""
    weights = from_query(WeightsQuery, {"weights": _weights(weight or [])}).weights
    criteria = from_query(SearchCriteria, {
        "min_rent_cents": min_rent_cents, "max_rent_cents": max_rent_cents, "boroughs": borough or [],
        "min_bedrooms": min_bedrooms, "max_bedrooms": max_bedrooms, "min_area_sqft": min_area_sqft,
        "move_in_from": move_in_from, "move_in_to": move_in_to, "amenities": amenity or [],
        "no_broker_fee": no_broker_fee, "max_commute_minutes": max_commute_minutes, "south": south, "west": west, "north": north, "east": east,
    })
    return svc.search.search(criteria, sort, limit, offset, user=user, weights=weights, group_id=group_id)


def _weights(pairs: list[str]) -> dict[str, Any]:
    weights: dict[str, Any] = {}
    for pair in pairs:
        name, _, number = pair.partition(":")
        try:
            weights[name.strip()] = float(number)
        except ValueError:
            weights[name.strip()] = number   # left for the DTO to reject as not a number
    return weights


@router.get("/saved-searches", summary="Your saved searches")
def list_saved_searches(user: CurrentUser, svc: Svc) -> list[SavedSearchDTO]:
    return svc.search.list_saved(user)


@router.post("/saved-searches", status_code=201, summary="Save search criteria for re-runs and alerts")
def save_search(req: SavedSearchRequest, user: CurrentUser, svc: Svc) -> SavedSearchDTO:
    return svc.search.save(user, req)


@router.get("/saved-searches/{search_id}/results", summary="Re-run a saved search")
def run_saved_search(search_id: UUID, user: CurrentUser, svc: Svc, sort: SortOrder = "rank", limit: Limit = 20,
                     offset: Offset = 0) -> SearchPageDTO:
    return svc.search.run_saved(user, search_id, sort, limit, offset)


@router.delete("/saved-searches/{search_id}", status_code=204, summary="Delete a saved search")
def delete_saved_search(search_id: UUID, user: CurrentUser, svc: Svc) -> None:
    svc.search.delete_saved(user, search_id)


@router.get("/me/commute-destinations", summary="Your commute destinations (up to 3)")
def list_destinations(user: CurrentUser, svc: Svc) -> list[CommuteDestinationDTO]:
    return svc.search.list_destinations(user)


@router.post("/me/commute-destinations", status_code=201, summary="Add a commute destination")
def add_destination(req: CommuteDestinationRequest, user: CurrentUser, svc: Svc) -> CommuteDestinationDTO:
    return svc.search.add_destination(user, req)


@router.delete("/me/commute-destinations/{destination_id}", status_code=204, summary="Remove a commute destination")
def delete_destination(destination_id: UUID, user: CurrentUser, svc: Svc) -> None:
    svc.search.delete_destination(user, destination_id)


@router.get("/me/ranking-preferences", summary="Your stated ranking preferences (R-3.4)")
def get_ranking_preferences(user: CurrentUser, svc: Svc) -> RankingPreferencesDTO:
    return svc.search.get_preferences(user)


@router.put("/me/ranking-preferences", summary="Set your ranking preferences: a weight or a target per attribute")
def set_ranking_preferences(req: RankingPreferencesRequest, user: CurrentUser, svc: Svc) -> RankingPreferencesDTO:
    return svc.search.set_preferences(user, req)
