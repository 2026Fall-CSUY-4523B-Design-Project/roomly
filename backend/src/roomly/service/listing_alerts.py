"""Listing alerts (R-6.1, R-6.2): new saved-search matches, price changes and removed listings.

The producers record each alert with ``insert_once`` inside the transaction of the event that
causes it (IF-09), so an alert exists only if its event was committed, and a retried event adds
nothing. Listing alerts are stored ``pending``: the DeliveryWorker rechecks each recipient and then
delivers, defers or suppresses the alert (Figure 9-9).

Who is told (R-6.1, "listing changes must relate to saved searches or comparisons"):

- a new match goes to the owner of each saved search with alerts on that the listing meets,
  commute limit included (found by the DeliveryWorker, ``SearchService.new_matches``);
- a price change or a removal goes to everyone who saved a comparison holding the listing, and
  to the owner of each saved search with alerts on that the listing meets. A removal is checked
  against the listing as it was just before it left search. These checks use the hard
  constraints only: a commute estimate needs the routing service, which never runs inside a
  transaction.

A title has two lines: what happened, then why the recipient is told. It never holds more than
the listing's address, rooms and rent, all of which are public.
"""

import datetime as dt
import logging
import uuid
from uuid import UUID

from roomly.db import Tx
from roomly.dto.search import SearchCriteria
from roomly.entity import Listing, SavedSearch
from roomly.mapper.account_mapper import UserMapper
from roomly.mapper.listing_mapper import ListingMapper
from roomly.mapper.notification_mapper import NotificationMapper
from roomly.mapper.search_mapper import SavedSearchMapper
from roomly.service.notification_events import TITLE_LIMIT

logger = logging.getLogger("roomly.alerts")

LISTING_KINDS = frozenset({"new_match", "price_change", "removed"})
# Event ids of events that have no row of their own (a removal) or whose row id is not a UUID (a
# price-history point): the same event always gets the same id, so a retry is recognized.
_EVENTS = uuid.UUID("8d4f0a56-3b7e-4c1a-9f0e-5a2b6c7d8e91")


def price_event(point_id: int) -> UUID:
    return uuid.uuid5(_EVENTS, f"price:{point_id}")


def removal_event(listing_id: UUID, at: dt.datetime) -> UUID:
    return uuid.uuid5(_EVENTS, f"removed:{listing_id}:{at.isoformat()}")


def money(cents: int | None) -> str:
    return "Unknown rent" if cents is None else f"${cents / 100:,.0f}"


def label(listing: Listing) -> str:
    place = listing.address_line or listing.title or "A listing"
    return f"{place} {listing.unit}" if listing.unit else place


def _rooms(listing: Listing) -> str | None:
    if listing.bedrooms is None:
        return None
    return "Studio" if listing.bedrooms == 0 else f"{listing.bedrooms} bd"


def _title(headline: str, detail: str) -> str:
    return f"{headline}\n{detail}"[:TITLE_LIMIT]


def _record(tx: Tx, *, user_id: UUID, kind: str, event_id: UUID, listing_id: UUID, title: str) -> bool:
    """Store one pending alert, unless the recipient is gone or turned this kind off."""
    user = UserMapper(tx).find(user_id)
    if user is None or user.deleted_at is not None or kind not in user.notify_kinds:
        return False
    stored = NotificationMapper(tx).insert_once(
        recipient_id=user.id, kind=kind, event_id=event_id, title=title, status="pending",
        email_status="pending" if user.notify_email else "none", listing_id=listing_id)
    return stored is not None


def _matching_searches(tx: Tx, listing_id: UUID) -> list[SavedSearch]:
    """Saved searches with alerts on whose hard constraints this (searchable) listing meets."""
    # Local import: the search service imports the ranking and routing units this module does not need.
    from roomly.service.search_service import listing_filter

    listings = ListingMapper(tx)
    found = []
    for saved in SavedSearchMapper(tx).list_alerting():
        try:
            criteria = SearchCriteria.model_validate(saved.criteria)
        except ValueError:
            logger.warning("saved search %s has criteria that no longer validate", saved.id)
            continue
        if listings.matches(listing_filter(criteria), listing_id):
            found.append(saved)
    return found


def _reasons(tx: Tx, listing: Listing, *, past: bool) -> dict[UUID, str]:
    """Each related user, with the first reason they are told: a comparison, then a saved search."""
    reasons: dict[UUID, str] = {}
    for watcher in NotificationMapper(tx).comparison_watchers(listing.id):
        reasons.setdefault(watcher.user_id, f"in your comparison “{watcher.title}”" if watcher.title
                           else "in a comparison you saved")
    verb = "matched" if past else "matches"
    for saved in _matching_searches(tx, listing.id):
        reasons.setdefault(saved.user_id, f"{verb} your saved search “{saved.name}”")
    return reasons


def new_match(tx: Tx, saved: SavedSearch, listing: Listing) -> bool:
    """One alert per user and listing, however many of their saved searches it meets."""
    detail = " · ".join(part for part in (label(listing), _rooms(listing),
                                          f"{money(listing.advertised_rent_cents)}/mo") if part)
    return _record(tx, user_id=saved.user_id, kind="new_match", event_id=listing.id, listing_id=listing.id,
                   title=_title(f"New match for “{saved.name}”", detail))


def price_changed(tx: Tx, listing: Listing, old_cents: int, new_cents: int, point_id: int) -> int:
    """Call after the listing holds its new rent, in the transaction that stored the price point."""
    direction = "drop" if new_cents < old_cents else "increase"
    change = f"{money(old_cents)} → {money(new_cents)}/mo"
    stored = 0
    for user_id, reason in _reasons(tx, listing, past=False).items():
        stored += _record(tx, user_id=user_id, kind="price_change", event_id=price_event(point_id),
                          listing_id=listing.id, title=_title(f"Price {direction}: {label(listing)}",
                                                              f"{change} · {reason}"))
    return stored


def removed(tx: Tx, listing: Listing, at: dt.datetime) -> int:
    """Call before the listing is marked removed, while it still meets the searches it met."""
    stored = 0
    for user_id, reason in _reasons(tx, listing, past=True).items():
        stored += _record(tx, user_id=user_id, kind="removed", event_id=removal_event(listing.id, at),
                          listing_id=listing.id,
                          title=_title(f"No longer listed: {label(listing)}", reason[0].upper() + reason[1:]))
    return stored
