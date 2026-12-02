"""DTOs for Search and Ranking (UC-3, R-3.1, R-3.2) and the user's saved inputs."""

import datetime as dt
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, StrictBool, StrictFloat, StrictInt

from roomly.dto.base import DTO, Distinct
from roomly.dto.common import Page
from roomly.dto.listing import Borough, ListingSummaryDTO
from roomly.entity import CommuteDestination, SavedSearch

SortOrder = Literal["newest", "rent_asc", "rent_desc"]
TravelMode = Literal["transit", "walk", "bike", "drive"]


class SearchCriteria(DTO):
    """Hard constraints. A listing whose value is Unknown fails any active constraint on it."""

    min_rent_cents: StrictInt | None = Field(default=None, ge=0)
    max_rent_cents: StrictInt | None = Field(default=None, ge=0)
    boroughs: Annotated[list[Borough], Distinct] = Field(default_factory=list)
    min_bedrooms: StrictInt | None = Field(default=None, ge=0, le=20)
    max_bedrooms: StrictInt | None = Field(default=None, ge=0, le=20)
    min_area_sqft: StrictInt | None = Field(default=None, ge=1)
    move_in_from: dt.date | None = None
    move_in_to: dt.date | None = None
    amenities: Annotated[list[str], Distinct] = Field(default_factory=list, max_length=20)
    no_broker_fee: StrictBool = False
    # UC-3 basic 1: commute limit in minutes, to every one of the caller's commute destinations
    max_commute_minutes: StrictInt | None = Field(default=None, ge=1, le=240)
    # map viewport: give all four or none
    south: StrictFloat | None = Field(default=None, ge=-90, le=90)
    west: StrictFloat | None = Field(default=None, ge=-180, le=180)
    north: StrictFloat | None = Field(default=None, ge=-90, le=90)
    east: StrictFloat | None = Field(default=None, ge=-180, le=180)

    def check(self) -> list[tuple[str, str]]:
        problems = []
        for low, high in (("min_rent_cents", "max_rent_cents"), ("min_bedrooms", "max_bedrooms"),
                          ("move_in_from", "move_in_to"), ("south", "north"), ("west", "east")):
            a, b = getattr(self, low), getattr(self, high)
            if a is not None and b is not None and a > b:
                problems.append((high, f"{high} must not be less than {low}"))
        box = (self.south, self.west, self.north, self.east)
        if any(v is not None for v in box) and any(v is None for v in box):
            problems.append(("south", "a map viewport needs south, west, north and east"))
        return problems


class CommuteEstimateDTO(DTO):
    """R-3.5: an estimate always names its destination and travel mode.

    ``status`` is ``estimate`` (from the routing service), ``approx`` (a rough estimate after the
    3-second limit), ``unavailable`` (routing service down) or ``unknown`` (no coordinates)."""

    destination_id: UUID
    label: str
    mode: str
    minutes: int | None
    status: Literal["estimate", "approx", "unavailable", "unknown"]


class SearchResultDTO(ListingSummaryDTO):
    """A search result with its commute to each of the caller's destinations (none for guests)."""

    commutes: list[CommuteEstimateDTO] = Field(default_factory=list)


class SearchPageDTO(Page[SearchResultDTO]):
    """One page of search results, with notes such as an unavailable routing service."""

    notes: list[str] = Field(default_factory=list)


class SavedSearchRequest(DTO):
    name: str = Field(min_length=1, max_length=80)
    criteria: SearchCriteria = Field(default_factory=SearchCriteria)
    weights: dict[str, StrictFloat] = Field(default_factory=dict)   # used by ranking (Sprint 4)
    alerts_enabled: StrictBool = True


class SavedSearchDTO(DTO):
    id: UUID
    name: str
    criteria: dict[str, Any]
    weights: dict[str, Any]
    alerts_enabled: bool
    created_at: dt.datetime
    updated_at: dt.datetime

    @classmethod
    def from_entity(cls, s: SavedSearch) -> SavedSearchDTO:
        return cls(id=s.id, name=s.name, criteria=s.criteria, weights=s.weights, alerts_enabled=s.alerts_enabled,
                   created_at=s.created_at, updated_at=s.updated_at)


class CommuteDestinationRequest(DTO):
    label: str = Field(min_length=1, max_length=60)
    address: str | None = Field(default=None, min_length=1, max_length=200)
    latitude: StrictFloat | None = Field(default=None, ge=-90, le=90)
    longitude: StrictFloat | None = Field(default=None, ge=-180, le=180)
    mode: TravelMode = "transit"

    def check(self) -> list[tuple[str, str]]:
        if (self.latitude is None) != (self.longitude is None):
            return [("longitude", "latitude and longitude must be given together")]
        if self.latitude is None and self.address is None:
            return [("address", "give an address or coordinates")]
        return []


class CommuteDestinationDTO(DTO):
    id: UUID
    label: str
    address: str | None
    latitude: float | None
    longitude: float | None
    mode: str
    created_at: dt.datetime

    @classmethod
    def from_entity(cls, d: CommuteDestination) -> CommuteDestinationDTO:
        return cls(id=d.id, label=d.label, address=d.address, latitude=d.latitude, longitude=d.longitude,
                   mode=d.mode, created_at=d.created_at)
