"""Commute estimates: RoutingClient (IF-11, EXT-06) and its Release 1 RoutingSimulator.

``RoutingClient.estimate(listing, destination, mode)`` returns minutes. The ``CommuteEstimator``
below is what the services call: it gives the client 3 seconds and then answers with a rough
estimate marked approximate, and turns an outage into "unavailable" (UC-3 alt. flows 1 and 2), so
a slow or failed routing service never blocks a search. A listing or destination without
coordinates has no estimate: its commute is Unknown.
"""

import math
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Literal, Protocol

from roomly.entity import CommuteDestination, Listing

TravelMode = Literal["transit", "walk", "bike", "drive"]
EstimateStatus = Literal["estimate", "approx", "unavailable", "unknown"]
ROUTING_DEADLINE_SECONDS = 3.0   # IF-11, §2: an estimate that takes longer is replaced by "approx."

# Door-to-door speeds (km/h) and fixed overheads (minutes) for the simulator and the rough estimate.
_SPEED_KMH: dict[str, float] = {"walk": 4.8, "bike": 14.0, "transit": 22.0, "drive": 24.0}
_OVERHEAD_MIN: dict[str, float] = {"walk": 0.0, "bike": 2.0, "transit": 8.0, "drive": 6.0}
_DETOUR = 1.3   # streets and lines are longer than a straight line


class RoutingUnavailable(Exception):
    """The routing service is down (EXT-06 outage)."""


class RoutingClient(Protocol):
    def estimate(self, listing: Listing, destination: CommuteDestination, mode: str) -> int: ...


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _minutes(listing: Listing, destination: CommuteDestination, mode: str, detour: float) -> int:
    assert listing.latitude is not None and listing.longitude is not None
    assert destination.latitude is not None and destination.longitude is not None
    km = _distance_km(listing.latitude, listing.longitude, destination.latitude, destination.longitude) * detour
    return max(1, round(km / _SPEED_KMH[mode] * 60 + _OVERHEAD_MIN[mode]))


def rough_estimate(listing: Listing, destination: CommuteDestination, mode: str) -> int:
    """The "approx." answer: straight-line distance at the mode's speed, with no detour."""
    return _minutes(listing, destination, mode, 1.0)


class RoutingSimulator:
    """Release 1 stand-in for the routing service (§16.1), with normal, slow and outage modes."""

    def __init__(self, mode: str = "normal", slow_seconds: float = ROUTING_DEADLINE_SECONDS + 0.5) -> None:
        if mode not in ("normal", "slow", "outage"):
            raise ValueError(f"ROOMLY_ROUTING must be 'normal', 'slow' or 'outage', got {mode!r}")
        self.mode = mode
        self.slow_seconds = slow_seconds

    def estimate(self, listing: Listing, destination: CommuteDestination, mode: str) -> int:
        if self.mode == "outage":
            raise RoutingUnavailable("routing simulator outage mode")
        if self.mode == "slow":
            time.sleep(self.slow_seconds)
        return _minutes(listing, destination, mode, _DETOUR)


@dataclass(frozen=True)
class CommuteResult:
    destination_id: object
    label: str
    mode: str
    minutes: int | None
    status: EstimateStatus


def _has_point(obj: Listing | CommuteDestination) -> bool:
    return obj.latitude is not None and obj.longitude is not None


class CommuteEstimator:
    """Estimates for many listing × destination pairs within one 3-second budget."""

    def __init__(self, client: RoutingClient, deadline: float = ROUTING_DEADLINE_SECONDS) -> None:
        self.client = client
        self.deadline = deadline
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="routing")

    def estimate_all(self, listings: list[Listing],
                     destinations: list[CommuteDestination]) -> tuple[dict[object, list[CommuteResult]], bool]:
        """Commutes per listing id, in destination order, and whether the routing service was down."""
        results: dict[object, list[CommuteResult]] = {listing.id: [] for listing in listings}
        if not destinations:
            return results, False
        jobs = []
        for listing in listings:
            for destination in destinations:
                if _has_point(listing) and _has_point(destination):
                    future = self._pool.submit(self.client.estimate, listing, destination, destination.mode)
                else:
                    future = None
                jobs.append((listing, destination, future))
        outage = False
        start = time.monotonic()
        for listing, destination, future in jobs:
            if future is None:
                results[listing.id].append(self._result(destination, None, "unknown"))
                continue
            try:
                minutes = future.result(timeout=max(0.0, self.deadline - (time.monotonic() - start)))
                results[listing.id].append(self._result(destination, minutes, "estimate"))
            except FutureTimeout:
                minutes = rough_estimate(listing, destination, destination.mode)
                results[listing.id].append(self._result(destination, minutes, "approx"))
            except RoutingUnavailable:
                outage = True
                results[listing.id].append(self._result(destination, None, "unavailable"))
        return results, outage

    @staticmethod
    def _result(destination: CommuteDestination, minutes: int | None, status: EstimateStatus) -> CommuteResult:
        return CommuteResult(destination_id=destination.id, label=destination.label, mode=destination.mode,
                             minutes=minutes, status=status)
