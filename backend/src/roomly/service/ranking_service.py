"""RankingService (§9.1 control class): the explained, weighted ranking of UC-3 (R-3.3, R-3.4).

``rank(listings, weights)`` orders listings that already passed the hard constraints. Each
factor gets a value between 0 and 1, and its contribution is value × weight; the total is the
sum of the contributions. A factor whose input is Unknown has no value and contributes zero
but keeps its weight, so ``max_total`` (the sum of every weight) is the same for every listing
and an incomplete listing is never ranked higher for what it does not say (R-3.3).

Factor values compare a listing with the other results of the same search ("cheapest of these
= 1, dearest = 0"), unless the user stated a target for that attribute in ``User.preferences``
(R-3.4): then the value says how well the listing meets the target.

The per-member fit matrix (UC-3 alternative flow 5) applies each member's own stated
preferences to the same listings, one ranking per member, instead of one combined score.

The ranking is computed in Python, not SQL, so every contribution can be reported (C-05).
"""

import datetime as dt
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from roomly.dto.search import ATTRIBUTES, MAX_WEIGHT, parse_target
from roomly.entity import Listing

Weights = dict[str, float]            # SavedSearch.weights: ranking attribute → weight
Targets = dict[str, Any]              # parsed String values of User.preferences

RENT_TOLERANCE = 0.25   # a rent target scores 1 at or under budget, falling to 0 at 25 % over it
MOVE_IN_GRACE_DAYS = 30  # a move-in target scores 1 on or before the date, falling to 0 a month late
DEFAULT_WEIGHTS: Weights = {a.name: a.default_weight for a in ATTRIBUTES.values() if a.default_weight}


def split_preferences(preferences: Mapping[str, Any]) -> tuple[Weights, Targets]:
    """``User.preferences`` holds, per ranking attribute, a Float (a weight) or a String (a target).
    Entries that are not valid (a stale attribute, a bad target) are ignored, never guessed."""
    weights: Weights = {}
    targets: Targets = {}
    for name, value in preferences.items():
        if name not in ATTRIBUTES or isinstance(value, bool):
            continue
        if isinstance(value, int | float) and 0 <= value <= MAX_WEIGHT:
            weights[name] = float(value)
        elif isinstance(value, str):
            try:
                targets[name] = parse_target(name, value)
            except ValueError:
                continue
    return weights, targets


def effective_weights(preferences: Mapping[str, Any], explicit: Mapping[str, float] | None = None) -> Weights:
    """Default weights, overridden by the user's stated weights, overridden by the weights of this
    search (the request or the saved search). An attribute with a stated target but no weight
    gets weight 1, so stating a target always counts."""
    stated, targets = split_preferences(preferences)
    weights = {**DEFAULT_WEIGHTS, **stated, **{k: float(v) for k, v in (explicit or {}).items() if k in ATTRIBUTES}}
    for name in targets:
        if not weights.get(name):
            weights[name] = 1.0
    return {name: weights[name] for name in ATTRIBUTES if weights.get(name)}


@dataclass(frozen=True)
class FactorScore:
    factor: str
    label: str
    value: float | None   # 0–1, or None when the input is Unknown
    weight: float
    contribution: float   # value × weight; 0 when Unknown
    detail: str           # the input and how the value was reached, or why it is missing


@dataclass(frozen=True)
class Ranking:
    total: float
    max_total: float
    factors: tuple[FactorScore, ...]

    @property
    def missing(self) -> list[str]:
        return [f.factor for f in self.factors if f.value is None]

    @property
    def score(self) -> float | None:
        """The total as a share of the most a listing could get (0–1)."""
        return round(self.total / self.max_total, 3) if self.max_total else None


@dataclass(frozen=True)
class MemberPreferences:
    user_id: UUID
    display_name: str | None
    preferences: dict[str, Any]


@dataclass(frozen=True)
class MemberFit:
    user_id: UUID
    display_name: str | None
    stated: bool          # False when the member has stated no preferences (defaults applied)
    ranking: Ranking


def _dollars(cents: int) -> str:
    return f"${cents / 100:,.0f}"


def _relative(xs: Iterable[float | None], higher_is_better: bool) -> Callable[[float], float]:
    """Min–max scale over the known values of this result set: best = 1, worst = 0."""
    known = [x for x in xs if x is not None]
    lo, hi = (min(known), max(known)) if known else (0.0, 0.0)

    def scale(x: float) -> float:
        if hi == lo:
            return 1.0
        return (x - lo) / (hi - lo) if higher_is_better else (hi - x) / (hi - lo)
    return scale


def _price_per_sqft(listing: Listing) -> float | None:
    if listing.advertised_rent_cents is None or not listing.area_sqft:
        return None
    return listing.advertised_rent_cents / listing.area_sqft


class RankingService:
    def rank(
        self,
        listings: Sequence[Listing],
        weights: Mapping[str, float],
        targets: Targets | None = None,
        commute_minutes: Mapping[UUID, float | None] | None = None,
    ) -> list[tuple[Listing, Ranking]]:
        """The listings in ranked order (highest total first; ties keep the given order), each with
        its explanation."""
        explained = self.explain(listings, weights, targets, commute_minutes)
        order = sorted(range(len(listings)), key=lambda i: -explained[listings[i].id].total)
        return [(listings[i], explained[listings[i].id]) for i in order]

    def explain(
        self,
        listings: Sequence[Listing],
        weights: Mapping[str, float],
        targets: Targets | None = None,
        commute_minutes: Mapping[UUID, float | None] | None = None,
    ) -> dict[UUID, Ranking]:
        """Each listing's ranking, keyed by listing id. ``commute_minutes`` is left to the routing
        client; without it the commute factor is Unknown for every listing."""
        targets = targets or {}
        commute = commute_minutes or {}
        active = [(ATTRIBUTES[name], float(w)) for name, w in weights.items() if name in ATTRIBUTES and w > 0]
        active.sort(key=lambda aw: list(ATTRIBUTES).index(aw[0].name))
        scorers = {a.name: self._scorer(a.name, listings, targets.get(a.name), commute) for a, _ in active}
        result: dict[UUID, Ranking] = {}
        for listing in listings:
            factors = []
            for attribute, weight in active:
                value, detail = scorers[attribute.name](listing)
                if value is not None:
                    value = round(min(1.0, max(0.0, value)), 3)
                contribution = round(value * weight, 3) if value is not None else 0.0
                factors.append(FactorScore(attribute.name, attribute.label, value, weight, contribution, detail))
            result[listing.id] = Ranking(
                total=round(sum(f.contribution for f in factors), 3),
                max_total=round(sum(w for _, w in active), 3),
                factors=tuple(factors),
            )
        return result

    def fit_matrix(
        self, listings: Sequence[Listing], members: Sequence[MemberPreferences],
        commute_minutes: Mapping[UUID, float | None] | None = None,
        member_commutes: Mapping[UUID, Mapping[UUID, float | None]] | None = None,
    ) -> dict[UUID, list[MemberFit]]:
        """How well each listing fits each member's stated preferences: listing id → one fit per member.
        ``member_commutes`` gives each member's own commute minutes (member id → listing id → minutes)."""
        matrix: dict[UUID, list[MemberFit]] = {listing.id: [] for listing in listings}
        for member in members:
            _, targets = split_preferences(member.preferences)
            commute = (member_commutes or {}).get(member.user_id, commute_minutes)
            explained = self.explain(listings, effective_weights(member.preferences), targets, commute)
            stated = bool(split_preferences(member.preferences)[0] or targets)
            for listing in listings:
                matrix[listing.id].append(MemberFit(member.user_id, member.display_name, stated, explained[listing.id]))
        return matrix

    # --- factor scorers: listing → (value or None, detail) ------------------------------

    def _scorer(
        self, name: str, listings: Sequence[Listing], target: Any, commute: Mapping[UUID, float | None],
    ) -> Callable[[Listing], tuple[float | None, str]]:
        if name == "rent":
            if target is not None:
                return lambda x: self._rent_target(x, target)
            scale = _relative((x.advertised_rent_cents for x in listings), higher_is_better=False)
            return lambda x: (None, "Rent Unknown") if x.advertised_rent_cents is None else (
                scale(x.advertised_rent_cents), f"{_dollars(x.advertised_rent_cents)}/mo; cheaper ranks higher")
        if name == "price_per_sqft":
            scale = _relative((_price_per_sqft(x) for x in listings), higher_is_better=False)

            def per_sqft(x: Listing) -> tuple[float | None, str]:
                value = _price_per_sqft(x)
                if value is None:
                    return None, "Rent or area Unknown"
                return scale(value), f"{_dollars(round(value))}/sq ft; cheaper ranks higher"
            return per_sqft
        if name == "size":
            scale = _relative((x.area_sqft for x in listings), higher_is_better=True)
            return lambda x: (None, "Area Unknown") if x.area_sqft is None else (
                scale(x.area_sqft), f"{x.area_sqft:,} sq ft; larger ranks higher")
        if name == "bedrooms":
            scale = _relative((x.bedrooms for x in listings), higher_is_better=True)
            return lambda x: (None, "Bedrooms Unknown") if x.bedrooms is None else (
                scale(x.bedrooms), f"{x.bedrooms} bedroom{'s' if x.bedrooms != 1 else ''}; more ranks higher")
        if name == "move_in":
            if target is not None:
                return lambda x: self._move_in_target(x, target)
            scale = _relative((x.move_in_date.toordinal() if x.move_in_date else None for x in listings),
                              higher_is_better=False)
            return lambda x: (None, "Move-in date Unknown") if x.move_in_date is None else (
                scale(x.move_in_date.toordinal()), f"{x.move_in_date.isoformat()}; earlier ranks higher")
        if name == "no_broker_fee":
            return lambda x: (None, "Broker fee Unknown") if x.broker_fee_cents is None else (
                (1.0, "No broker fee") if x.broker_fee_cents == 0 else (0.0, f"Broker fee {_dollars(x.broker_fee_cents)}"))
        if name == "amenities":
            if target is not None:
                return lambda x: self._amenities_target(x, target)
            scale = _relative((len(x.amenities) for x in listings), higher_is_better=True)
            return lambda x: (scale(len(x.amenities)), f"{len(x.amenities)} listed; more ranks higher")
        if name == "borough":
            if target is None:
                return lambda x: (None, "No preferred borough stated")
            return lambda x: (None, "Borough Unknown") if x.borough is None else (
                (1.0, f"In {target}") if x.borough == target else (0.0, f"In {x.borough}, not {target}"))
        # commute: minutes from the routing client; Unknown when it gave none
        scale = _relative((commute.get(x.id) for x in listings), higher_is_better=False)

        def commute_factor(x: Listing) -> tuple[float | None, str]:
            minutes = commute.get(x.id)
            if minutes is None:
                return None, "Commute estimate unavailable"
            return scale(minutes), f"{minutes:.0f} min; shorter ranks higher"
        return commute_factor

    @staticmethod
    def _rent_target(x: Listing, budget_cents: int) -> tuple[float | None, str]:
        if x.advertised_rent_cents is None:
            return None, "Rent Unknown"
        rent = x.advertised_rent_cents
        if rent <= budget_cents:
            return 1.0, f"{_dollars(rent)}/mo, within the {_dollars(budget_cents)} budget"
        over = (rent - budget_cents) / budget_cents
        return 1.0 - over / RENT_TOLERANCE, f"{_dollars(rent)}/mo, {over:.0%} over the {_dollars(budget_cents)} budget"

    @staticmethod
    def _move_in_target(x: Listing, latest: dt.date) -> tuple[float | None, str]:
        if x.move_in_date is None:
            return None, "Move-in date Unknown"
        late = (x.move_in_date - latest).days
        if late <= 0:
            return 1.0, f"{x.move_in_date.isoformat()}, by {latest.isoformat()}"
        return 1.0 - late / MOVE_IN_GRACE_DAYS, f"{x.move_in_date.isoformat()}, {late} days after {latest.isoformat()}"

    @staticmethod
    def _amenities_target(x: Listing, wanted: list[str]) -> tuple[float | None, str]:
        have = [a for a in wanted if a in x.amenities]
        return len(have) / len(wanted), f"{len(have)} of {len(wanted)} wanted amenities listed"
