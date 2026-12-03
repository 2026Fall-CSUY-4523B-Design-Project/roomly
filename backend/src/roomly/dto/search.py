"""DTOs for Search and Ranking (UC-3, R-3.1 to R-3.4) and the user's saved inputs."""

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, get_args
from uuid import UUID

from pydantic import (
    AfterValidator,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
)

from roomly.dto.base import DTO, Distinct
from roomly.dto.common import Page
from roomly.dto.listing import Borough, ListingSummaryDTO
from roomly.entity import CommuteDestination, Listing, SavedSearch

if TYPE_CHECKING:
    from roomly.service.ranking_service import MemberFit, Ranking

BOROUGHS: tuple[str, ...] = get_args(Borough)

# "rank" orders by the explained ranking total (R-3.3); the others are plain sorts that still
# carry each result's ranking breakdown.
SortOrder = Literal["rank", "newest", "rent_asc", "rent_desc"]
TravelMode = Literal["transit", "walk", "bike", "drive"]

# --- ranking attributes: the keys of SavedSearch.weights and User.preferences (R-3.3, R-3.4) ---

MAX_WEIGHT = 10.0


@dataclass(frozen=True)
class Attribute:
    name: str
    label: str
    default_weight: float
    target: str | None   # what a String preference means for this attribute, or None if it takes none


# The ranking attributes, in the order the breakdown shows them.
ATTRIBUTES: dict[str, Attribute] = {a.name: a for a in (
    Attribute("rent", "Rent", 2.0, "monthly budget in dollars, e.g. \"3200\""),
    Attribute("price_per_sqft", "Price per sq ft", 0.0, None),
    Attribute("size", "Size", 1.0, None),
    Attribute("bedrooms", "Bedrooms", 0.0, None),
    Attribute("move_in", "Move-in date", 1.0, "latest move-in date, e.g. \"2027-01-01\""),
    Attribute("no_broker_fee", "No broker fee", 1.0, None),
    Attribute("amenities", "Amenities", 1.0, "wanted amenities, comma-separated"),
    Attribute("borough", "Borough", 0.0, "preferred borough"),
    Attribute("commute", "Commute", 0.0, None),
)}


def parse_target(attribute: str, text: str) -> Any:
    """The typed target behind a String preference; ``ValueError`` when it is not valid."""
    spec = ATTRIBUTES.get(attribute)
    if spec is None or spec.target is None:
        raise ValueError(f"{attribute} takes a weight, not a target")
    text = text.strip()
    if attribute == "rent":
        if not text.isdigit() or not 0 < int(text) <= 100_000:
            raise ValueError("rent target must be a whole number of dollars between 1 and 100000")
        return int(text) * 100
    if attribute == "move_in":
        try:
            return dt.date.fromisoformat(text)
        except ValueError:
            raise ValueError("move_in target must be a date like 2027-01-01") from None
    if attribute == "borough":
        if text not in BOROUGHS:
            raise ValueError(f"borough target must be one of {', '.join(BOROUGHS)}")
        return text
    wanted = [a.strip() for a in text.split(",") if a.strip()]
    if not wanted or len(wanted) > 20 or len(set(wanted)) != len(wanted):
        raise ValueError("amenities target must list 1 to 20 distinct amenities")
    return wanted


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


def _ranking_attributes[T](values: dict[str, T]) -> dict[str, T]:
    unknown = sorted(set(values) - set(ATTRIBUTES))
    if unknown:
        raise ValueError(f"unknown ranking attribute {unknown[0]!r}; use one of {', '.join(ATTRIBUTES)}")
    return values


Weight = Annotated[StrictFloat, Field(ge=0, le=MAX_WEIGHT)]
# SavedSearch.weights: ranking attribute → weight (R-3.3)
Weights = Annotated[dict[str, Weight], AfterValidator(_ranking_attributes)]


class CommuteEstimateDTO(DTO):
    """R-3.5: an estimate always names its destination and travel mode.

    ``status`` is ``estimate`` (from the routing service), ``approx`` (a rough estimate after the
    3-second limit), ``unavailable`` (routing service down) or ``unknown`` (no coordinates)."""

    destination_id: UUID
    label: str
    mode: str
    minutes: int | None
    status: Literal["estimate", "approx", "unavailable", "unknown"]


class SavedSearchRequest(DTO):
    name: str = Field(min_length=1, max_length=80)
    criteria: SearchCriteria = Field(default_factory=SearchCriteria)
    weights: Weights = Field(default_factory=dict)
    alerts_enabled: StrictBool = True


class RankingPreferencesRequest(DTO):
    """User.preferences (R-3.4): per ranking attribute, a weight (number) or a target (string)."""

    preferences: Annotated[dict[str, Weight | StrictStr], AfterValidator(_ranking_attributes)] = Field(
        default_factory=dict)

    def check(self) -> list[tuple[str, str]]:
        problems = []
        for name, value in self.preferences.items():
            if isinstance(value, str):
                try:
                    parse_target(name, value)
                except ValueError as exc:
                    problems.append(("preferences", f"{name}: {exc}"))
        return problems


class RankingAttributeDTO(DTO):
    name: str
    label: str
    default_weight: float
    target: str | None


class RankingPreferencesDTO(DTO):
    preferences: dict[str, float | str]
    attributes: list[RankingAttributeDTO]

    @classmethod
    def from_preferences(cls, preferences: dict[str, Any]) -> RankingPreferencesDTO:
        return cls(preferences=preferences, attributes=[
            RankingAttributeDTO(name=a.name, label=a.label, default_weight=a.default_weight, target=a.target)
            for a in ATTRIBUTES.values()])


class FactorContributionDTO(DTO):
    """One row of a ranking breakdown. ``value`` is None when the input is Unknown; the factor then
    contributes 0 and keeps its weight."""

    factor: str
    label: str
    value: float | None
    weight: float
    contribution: float
    detail: str


class RankingDTO(DTO):
    """How a result's rank was built (R-3.3): factor values, weights, contributions, missing inputs, total."""

    total: float
    max_total: float
    score: float | None
    factors: list[FactorContributionDTO]
    missing: list[str]

    @classmethod
    def from_ranking(cls, r: Ranking) -> RankingDTO:
        return cls(total=r.total, max_total=r.max_total, score=r.score, missing=r.missing, factors=[
            FactorContributionDTO(factor=f.factor, label=f.label, value=f.value, weight=f.weight,
                                  contribution=f.contribution, detail=f.detail) for f in r.factors])


class MemberFitDTO(DTO):
    """One cell of the per-member fit matrix (UC-3 alternative flow 5)."""

    user_id: UUID
    display_name: str | None
    stated: bool
    ranking: RankingDTO

    @classmethod
    def from_fit(cls, fit: MemberFit) -> MemberFitDTO:
        return cls(user_id=fit.user_id, display_name=fit.display_name, stated=fit.stated,
                   ranking=RankingDTO.from_ranking(fit.ranking))


class RankedListingDTO(ListingSummaryDTO):
    """A search result with its ranking breakdown, or, when a group is selected, one fit per member
    instead of one combined score."""

    ranking: RankingDTO | None = None
    fit: list[MemberFitDTO] | None = None

    @classmethod
    def ranked(cls, listing: Listing, ranking: Ranking | None = None,
               fit: list[MemberFit] | None = None) -> RankedListingDTO:
        summary = ListingSummaryDTO.from_entity(listing)
        return cls(**summary.model_dump(), ranking=None if ranking is None else RankingDTO.from_ranking(ranking),
                   fit=None if fit is None else [MemberFitDTO.from_fit(f) for f in fit])


class SearchResultDTO(RankedListingDTO):
    """A ranked search result with its commute to each of the caller's destinations (none for guests, R-3.5)."""

    commutes: list[CommuteEstimateDTO] = Field(default_factory=list)


class SearchPageDTO(Page[SearchResultDTO]):
    """One page of search results, with notes such as an unavailable routing service."""

    notes: list[str] = Field(default_factory=list)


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
