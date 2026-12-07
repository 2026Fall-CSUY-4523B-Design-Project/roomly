"""Fill the development database with one coherent demo world.

Run: ``script/seed.sh`` (or ``uv run python -m roomly.seed`` from ``backend/``).
``--reset`` empties every table except ``schema_migration`` first; that is a development
shortcut and is refused in prod.

The demo accounts sign in with a username, ``user1`` to ``user3``, and the password ``user``.
user1 owns the group and user2 is a member; user3 is outside it and has invited user1 to a second
group. The listings cover a full card, a studio with Unknown values, a three-bedroom, and a held
duplicate.

After those fixtures, the seed runs the SampleFeed simulator once, which adds the rest of its
NYC places (``roomly.service.sample_catalog``). The SampleFeed source simulates a live market, so
later runs (the collector, or Run now in the admin page) change rents and take listings off the
market and back, which is what produces price-change and removal alerts without a paid API.
"""

import argparse
import datetime as dt
import os
import sys
from uuid import UUID

from roomly.config import Settings
from roomly.db import Database, Tx
from roomly.dto.notification import NotificationSettingsDTO
from roomly.mapper.account_mapper import UserMapper
from roomly.mapper.comparison_mapper import ComparisonMapper
from roomly.mapper.group_mapper import GroupMapper, InvitationMapper, MembershipMapper
from roomly.mapper.listing_mapper import (
    DuplicateMapper,
    ListingMapper,
    PriceHistoryMapper,
    ReportMapper,
    SourceMapper,
    SourceRecordMapper,
)
from roomly.mapper.notification_mapper import NotificationMapper
from roomly.mapper.room_mapper import MessageMapper, PollMapper, ReactionMapper
from roomly.mapper.search_mapper import CommuteMapper, SavedSearchMapper
from roomly.service.account_service import password_hash
from roomly.service.comparison_service import snapshot
from roomly.service.ingestion_service import IngestionService
from roomly.service.sources import AdapterRegistry

# The demo accounts sign in with a short username instead of an email address. The seed is for
# development only (main() refuses prod), so these weak logins never reach a real deployment.
# Without an email address they cannot reset a password, and a group can't invite them by email.
PASSWORD = "user"
ADMIN_LOGIN = "admin"
ADMIN_PASSWORD = "admin"
NOW = dt.datetime.now(dt.UTC)

# Children first: reset must not fight a foreign key.
_TABLES = [
    "message_reaction", "poll_vote", "poll_option", "poll", "message",
    "comparison_listing", "comparison", "notification",
    "duplicate_candidate", "data_report", "listing_price_history", "source_record", "listing",
    "group_invitation", "group_membership", "user_group",
    "saved_search", "commute_destination", "user_session", "auth_token", "app_user", "listing_source",
]


def _user(tx: Tx, username: str, name: str) -> UUID:
    user = UserMapper(tx).insert(username, password_hash(PASSWORD), name, verified=True)
    return user.id


def _listing(tx: Tx, **values) -> UUID:
    listing = ListingMapper(tx).insert(values)
    return listing.id


def _record(tx: Tx, source_id: UUID, listing_id: UUID, external_id: str, url: str | None,
            collected_at: dt.datetime, values: dict) -> UUID:
    record = SourceRecordMapper(tx).insert(
        source_id=source_id, listing_id=listing_id, external_id=external_id, original_url=url,
        collected_at=collected_at, raw_values=values, submitted_by=None)
    assert record is not None
    return record.id


def _reset(tx: Tx) -> None:
    for table in _TABLES:
        tx.exec(f"DELETE FROM {table}")


def seed(tx: Tx) -> dict[str, int]:
    user1 = _user(tx, "user1", "User 1")
    user2 = _user(tx, "user2", "User 2")
    user3 = _user(tx, "user3", "User 3")
    UserMapper(tx).insert(ADMIN_LOGIN, password_hash(ADMIN_PASSWORD), "Roomly Admin", verified=True)
    UserMapper(tx).set_role(ADMIN_LOGIN, "admin")
    UserMapper(tx).update_notification_settings(
        user1, kinds=list(NotificationSettingsDTO().kinds), email=True, digest=False,
        quiet_start=None, quiet_end=None)

    sources = SourceMapper(tx)
    feed = sources.find_by_name("SampleFeed") or sources.insert(
        "SampleFeed", "feed", enabled=True, is_synthetic=True,
        config={"adapter": "samplefeed", "market": True, "period_hours": 24, "interval_minutes": 60})
    sources.find_by_name("Manual entry") or sources.insert(
        "Manual entry", "manual", enabled=True, is_synthetic=False, config={})

    knickerbocker = _listing(
        tx, status="searchable", title="Sunny 2BR near the Jefferson L",
        address_line="214 Knickerbocker Ave", unit="3F", borough="brooklyn", postal_code="11237",
        latitude=40.7046, longitude=-73.9213, advertised_rent_cents=320_000,
        net_effective_rent_cents=295_000, lease_term_months=13, broker_fee_cents=0,
        bedrooms=2, bathrooms=1.0, area_sqft=850, move_in_date=dt.date(2026, 12, 1),
        min_lease_days=365, amenities=["dishwasher", "laundry_in_building"],
        availability="available", is_synthetic=True)
    steinway = _listing(
        tx, status="searchable", title="Astoria studio",
        address_line="31-12 Steinway St", borough="queens", postal_code="11103",
        latitude=40.7605, longitude=-73.9150, advertised_rent_cents=210_000,
        bedrooms=0, area_sqft=None, move_in_date=None, min_lease_days=180,
        amenities=[], availability="unknown", is_synthetic=True)
    harlem = _listing(
        tx, status="searchable", title=None,
        address_line="560 W 144th St", unit="5B", borough="manhattan", postal_code="10031",
        advertised_rent_cents=415_000, bedrooms=3, bathrooms=1.5, area_sqft=1100,
        move_in_date=dt.date(2027, 1, 15), min_lease_days=365, amenities=["elevator"],
        availability="available", is_synthetic=True)
    harlem_duplicate = _listing(
        tx, status="under_review", title="3BR in Harlem",
        address_line="560 W 144th St", unit="5B", borough="manhattan", postal_code="10031",
        advertised_rent_cents=405_000, bedrooms=3, bathrooms=2.0, area_sqft=1150,
        move_in_date=dt.date(2027, 1, 1), min_lease_days=365, amenities=["elevator"],
        availability="available", is_synthetic=True)

    feed_url = "https://samplefeed.example/listings/"
    knickerbocker_record = _record(
        tx, feed.id, knickerbocker, "sf-20418", feed_url + "sf-20418", NOW - dt.timedelta(hours=2),
        {"rent": 320_000, "bedrooms": 2, "bathrooms": 1.0, "area_sqft": 850})
    _record(tx, feed.id, steinway, "sf-20419", feed_url + "sf-20419", NOW - dt.timedelta(days=1),
            {"rent": 210_000, "bedrooms": 0})
    _record(tx, feed.id, harlem, "sf-20420", feed_url + "sf-20420", NOW - dt.timedelta(days=3),
            {"rent": 415_000, "bedrooms": 3, "bathrooms": 1.5, "area_sqft": 1100})
    harlem_duplicate_record = _record(
        tx, feed.id, harlem_duplicate, "sf-20421", feed_url + "sf-20421", NOW - dt.timedelta(hours=1),
        {"rent": 405_000, "bedrooms": 3, "bathrooms": 2.0, "area_sqft": 1150})

    history = PriceHistoryMapper(tx)
    history.insert(knickerbocker, None, 335_000, NOW - dt.timedelta(days=10))
    history.insert(knickerbocker, knickerbocker_record, 320_000, NOW - dt.timedelta(hours=2))
    history.insert(steinway, None, 210_000, NOW - dt.timedelta(days=1))
    history.insert(harlem, None, 415_000, NOW - dt.timedelta(days=3))
    # The held record belongs to the Harlem pair; give it an earlier record to compare against.
    harlem_base = SourceRecordMapper(tx).latest_for_listing(harlem)
    assert harlem_base is not None
    DuplicateMapper(tx).insert(harlem_base.id, harlem_duplicate_record, 0.82)

    groups = GroupMapper(tx)
    crew = groups.insert("Bushwick crew")
    members = MembershipMapper(tx)
    for user_id, role in ((user1, "owner"), (user2, "member")):
        members.insert(crew.id, user_id, role)

    invitations = InvitationMapper(tx)
    accepted = invitations.insert(crew.id, "user2", user1, NOW + dt.timedelta(days=7))
    invitations.respond(accepted.id, "accepted")
    invitations.insert(crew.id, "jordan@example.com", user1, NOW + dt.timedelta(days=7))

    astoria = groups.insert("Astoria search")
    members.insert(astoria.id, user3, "owner")
    invitations.insert(astoria.id, "user1", user3, NOW + dt.timedelta(days=5))

    comparisons = ComparisonMapper(tx)
    shared = comparisons.insert(user1, crew.id, "Top three")
    for position, listing_id in enumerate((knickerbocker, steinway, harlem), start=1):
        listing = ListingMapper(tx).find(listing_id)
        assert listing is not None
        comparisons.add_listing(shared.id, position, listing_id, snapshot(listing))
    personal = comparisons.insert(user2, None, "Knickerbocker vs Steinway")
    for position, listing_id in enumerate((knickerbocker, steinway), start=1):
        listing = ListingMapper(tx).find(listing_id)
        assert listing is not None
        comparisons.add_listing(personal.id, position, listing_id, snapshot(listing))

    messages = MessageMapper(tx)
    first = messages.insert(crew.id, user2, "Rent dropped to $3,200 on the Knickerbocker one!",
                            knickerbocker, None)
    second = messages.insert(crew.id, user2, "Harlem is big but the broker fee hurts.",
                             None, shared.id)
    third = messages.insert(crew.id, user1, "Saturday 11am works for me.", None, None)
    tx.exec("UPDATE message SET sent_at = %(at)s WHERE id = %(id)s",
            {"id": first.id, "at": NOW - dt.timedelta(days=3)})
    tx.exec("UPDATE message SET sent_at = %(at)s WHERE id = %(id)s",
            {"id": second.id, "at": NOW - dt.timedelta(days=2)})
    tx.exec("UPDATE message SET sent_at = %(at)s WHERE id = %(id)s",
            {"id": third.id, "at": NOW - dt.timedelta(hours=1)})
    reactions = ReactionMapper(tx)
    reactions.upsert(first.id, user1, "🎉")
    reactions.upsert(second.id, user1, "👍")

    polls = PollMapper(tx)
    poll = polls.insert(crew.id, user1, "Which one do we tour first?")
    options = [polls.add_option(poll.id, index, text) for index, text in enumerate(
        ("214 Knickerbocker Ave", "560 W 144th St", "Keep looking"), start=1)]
    polls.upsert_vote(poll.id, user1, options[0].id)
    polls.upsert_vote(poll.id, user2, options[1].id)

    notifications = NotificationMapper(tx)
    for recipient, kind, event, title, group_id, listing_id, read in (
        (user1, "new_match", knickerbocker,
         "New match for “2BR in Brooklyn under $3.5k”\n214 Knickerbocker Ave 3F · 2 bd · $3,350/mo",
         None, knickerbocker, True),
        (user1, "price_change", knickerbocker,
         "Price drop: 214 Knickerbocker Ave 3F\n$3,350 → $3,200/mo · matches your saved search “2BR in Brooklyn under $3.5k”",
         None, knickerbocker, False),
        (user1, "message", first.id, "New message from User 2 in Bushwick crew", crew.id, None, False),
        (user2, "message", third.id, "New message from User 1 in Bushwick crew", crew.id, None, False),
    ):
        row = notifications.insert_once(
            recipient_id=recipient, kind=kind, event_id=event, title=title, status="delivered",
            email_status="none", group_id=group_id, listing_id=listing_id)
        if row is not None and read:
            notifications.mark_read(row.id, recipient)

    ReportMapper(tx).insert(steinway, user2, "wrong_value", "The rent changed at the source.")

    searches = SavedSearchMapper(tx)
    searches.insert(user1, "2BR in Brooklyn under $3.5k",
                    {"boroughs": ["brooklyn"], "max_rent_cents": 350_000, "min_bedrooms": 2}, {}, True)
    searches.insert(user1, "Studios in Queens", {"boroughs": ["queens"], "max_bedrooms": 0}, {}, True)

    commutes = CommuteMapper(tx)
    commutes.insert(user1, "NYU Tandon", "6 MetroTech Center, Brooklyn, NY 11201",
                    40.6943, -73.9865, "transit")
    commutes.insert(user1, "Climbing gym", "575 Degraw St, Brooklyn, NY 11217", None, None, "bike")

    return {
        "users": 4,
        "listings": 4,
        "groups": 2,
        "messages": 3,
        "notifications": 4,
        "duplicate_candidates": 1,
        "saved_searches": 2,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the development database with demo data.")
    parser.add_argument("--reset", action="store_true",
                        help="delete every row except schema_migration before seeding")
    args = parser.parse_args(argv)

    settings = Settings.from_env(os.environ)
    if settings.env == "prod":
        print("refusing to seed a prod database", file=sys.stderr)
        return 2
    database = Database(settings.database_url, fallback=settings.sqlite_fallback)
    database.open()
    try:
        database.migrate(settings.migrations_dir)
        with database.transaction() as tx:
            if args.reset:
                _reset(tx)
            elif any(UserMapper(tx).find_by_email(login) is not None
                     for login in ("user1", "maya@roomly.test")):    # the second: seeds before user1
                print("demo data is already present; run script/seed.sh --reset to replace it")
                return 0
        with database.transaction() as tx:
            counts = seed(tx)
        with database.transaction() as tx:
            feed = SourceMapper(tx).find_by_name("SampleFeed")
        assert feed is not None
        run = IngestionService(database, AdapterRegistry()).ingest(feed)
    finally:
        database.close()

    print("seeded " + ", ".join(f"{count} {name}" for name, count in counts.items()))
    print(f"SampleFeed run: {run.fetched} fetched, " + ", ".join(f"{n} {k}" for k, n in sorted(run.counts.items()))
          + (f"; error: {run.error}" if run.error else ""))
    print()
    print(f"sign in with any of these (password: {PASSWORD}):")
    for username, role in (("user1", "owner of Bushwick crew"), ("user2", "member of Bushwick crew"),
                           ("user3", "owner of Astoria search; not in Bushwick crew")):
        print(f"  {username:<8} {role}")
    print(f"administrator: username {ADMIN_LOGIN}, password {ADMIN_PASSWORD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
