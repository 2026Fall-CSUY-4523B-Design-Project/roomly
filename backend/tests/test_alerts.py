"""Listing alerts and the DeliveryWorker (UC-6, R-6.1 to R-6.4) on Postgres and SQLite.

New saved-search matches, price changes and removals become pending alerts; one worker tick
rechecks, delivers or holds them and emails one summary per recipient. Feed changes come from a scripted test feed.
"""

import datetime as dt
from collections import Counter

import pytest
from fastapi.testclient import TestClient
from test_ingestion import ScriptedFeed, admin, feed, feed_record, scripted
from test_services import account, approver, listing

from roomly.config import Settings
from roomly.main import create_app
from roomly.service.delivery_worker import DIGEST_HOUR_UTC, DeliveryWorker
from roomly.service.mailer import ALERTS

from conftest import MemoryMailer

pytestmark = pytest.mark.integration

T0 = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)


@pytest.fixture
def mail() -> MemoryMailer:
    return MemoryMailer()


@pytest.fixture
def client(db, mail):
    return TestClient(create_app(Settings.from_env({}), database=db, mailer=mail))


def worker(client, when=None) -> DeliveryWorker:
    delivery: DeliveryWorker = client.app.state.services.delivery
    moment = when or dt.datetime.now(dt.UTC)
    delivery.clock = lambda: moment
    return delivery


def inbox(client, headers):
    return client.get("/notifications", params={"limit": 50}, headers=headers).json()["items"]


def statuses(db):
    with db.transaction() as tx:
        return sorted(f"{kind}:{status}" for kind, status in tx.rows("SELECT kind, status FROM notification"))


def save_search(client, headers, name, criteria, alerts=True):
    response = client.post("/saved-searches", json={"name": name, "criteria": criteria, "alerts_enabled": alerts},
                           headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_a_new_listing_matching_a_saved_search_is_alerted_once_and_emailed(client, db, mail):
    renter, _ = account(client, "renter@example.com")
    lister, _ = account(client, "lister@example.com")
    save_search(client, renter, "Brooklyn", {"boroughs": ["brooklyn"], "max_rent_cents": 400_000})
    save_search(client, renter, "Cheap", {"max_rent_cents": 350_000})       # matches the same listing
    save_search(client, renter, "Muted", {"boroughs": ["queens"]}, alerts=False)
    assert worker(client).run_once()["new_match"] == 0

    home = listing(client, lister, address_line="214 Knickerbocker Ave", unit="3F", advertised_rent_cents=320_000)
    listing(client, lister, address_line="31-12 Steinway St", unit="2", borough="queens", postal_code="11103",
            advertised_rent_cents=500_000)
    counts = worker(client).run_once()
    assert (counts["new_match"], counts["delivered"], counts["email_sent"]) == (1, 1, 1)

    [alert] = inbox(client, renter)
    assert alert["kind"] == "new_match" and alert["listing_id"] == home["id"]
    assert alert["title"] in (
        "New match for “Brooklyn”\n214 Knickerbocker Ave 3F · 2 bd · $3,200/mo",
        "New match for “Cheap”\n214 Knickerbocker Ave 3F · 2 bd · $3,200/mo")
    email = mail.last(ALERTS, "renter@example.com")
    assert [(i.title, i.path) for i in email.items] == [(alert["title"], f"/listings/{home['id']}")]
    assert inbox(client, lister) == []

    # The next tick finds nothing new, and does not email again.
    again = worker(client).run_once()
    assert again["new_match"] == 0 and again["email_sent"] == 0 and len(inbox(client, renter)) == 1


def ingest(client, headers, when):
    client.app.state.services.ingestion.clock = lambda: when
    response = client.post("/admin/ingest", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()[0]


def test_price_changes_and_removals_reach_comparison_savers_and_matching_searches(client, db, mail):
    headers = admin(client, db)
    watcher, _ = account(client, "watcher@example.com")
    searcher, _ = account(client, "searcher@example.com")
    feed(client, headers, "Scripted", {"adapter": "scripted"})
    a, b = feed_record(), feed_record("b", address_line="200 Bedford Ave", unit=None)
    script = scripted(client, ScriptedFeed([a, b]))
    assert ingest(client, headers, T0)["created"] == 2
    ids = {item["address_line"]: item["id"] for item in client.get("/search").json()["items"]}
    saved = client.post("/comparisons", json={"listing_ids": [ids["100 Bedford Ave"], ids["200 Bedford Ave"]],
                                              "title": "Bedford"}, headers=watcher)
    assert saved.status_code == 201, saved.text
    save_search(client, searcher, "Brooklyn", {"boroughs": ["brooklyn"], "max_rent_cents": 395_000})

    # A drops in price: both hear of it, each with their own reason. Alerts wait for the worker.
    a = feed_record(advertised_rent_cents=375_000)
    script.records = [a, b]
    assert ingest(client, headers, T0 + dt.timedelta(days=1))["updated"] == 1
    assert statuses(db) == ["price_change:pending", "price_change:pending"]
    worker(client).run_once()
    [w] = inbox(client, watcher)
    [s] = inbox(client, searcher)
    assert w["title"] == "Price drop: 100 Bedford Ave 4B\n$3,900 → $3,750/mo · in your comparison “Bedford”"
    assert s["title"] == "Price drop: 100 Bedford Ave 4B\n$3,900 → $3,750/mo · matches your saved search “Brooklyn”"

    # B leaves the source. A retry of the same fetch alerts nobody twice (R-6.2).
    script.records = [a]
    for _ in range(2):
        ingest(client, headers, T0 + dt.timedelta(days=2))
    worker(client).run_once()
    assert inbox(client, watcher)[0]["title"] == "No longer listed: 200 Bedford Ave\nIn your comparison “Bedford”"
    assert inbox(client, searcher)[0]["title"] == "No longer listed: 200 Bedford Ave\nMatched your saved search “Brooklyn”"
    assert statuses(db).count("removed:delivered") == 2

    # A rises past the search's limit: it no longer relates to the search, only to the comparison.
    script.records = [feed_record(advertised_rent_cents=410_000)]
    ingest(client, headers, T0 + dt.timedelta(days=3))
    worker(client).run_once()
    assert inbox(client, watcher)[0]["title"].startswith("Price increase: 100 Bedford Ave 4B\n$3,750 → $4,100/mo")
    assert len(inbox(client, searcher)) == 2


def test_delivery_rechecks_each_recipient_and_holds_for_quiet_hours_and_digest(client, db, mail):
    """R-6.4 and UC-6 alt. 2 and 3."""
    lister, _ = account(client, "lister@example.com")
    gone, _ = account(client, "gone@example.com")
    muted, _ = account(client, "muted@example.com")
    quiet, _ = account(client, "quiet@example.com")
    digest, _ = account(client, "digest@example.com")
    searches = {who: save_search(client, h, "Any", {"boroughs": ["brooklyn"]})
                for who, h in (("gone", gone), ("muted", muted), ("quiet", quiet), ("digest", digest))}
    noon = dt.datetime.now(dt.UTC).replace(hour=12, minute=0)
    assert client.put("/me/notification-settings", json={"quiet_start": "11:00", "quiet_end": "13:00"},
                      headers=quiet).status_code == 200
    assert client.put("/me/notification-settings", json={"digest": True}, headers=digest).status_code == 200
    listing(client, lister)

    delivery = worker(client, noon)
    counter: Counter[str] = Counter()
    delivery.match(noon, counter)
    assert counter["new_match"] == 4
    # Before delivery: one deletes the saved search (no longer related), one turns new matches off.
    assert client.delete(f"/saved-searches/{searches['gone']['id']}", headers=gone).status_code == 204
    assert client.put("/me/notification-settings", json={"kinds": ["message"]}, headers=muted).status_code == 200

    counts = worker(client, noon).run_once()
    assert (counts["suppressed"], counts["deferred"]) == (2, 2)
    assert inbox(client, gone) == [] and inbox(client, muted) == [] and inbox(client, quiet) == []

    after_quiet = noon.replace(hour=14)
    worker(client, after_quiet).run_once()
    assert len(inbox(client, quiet)) == 1
    with db.transaction() as tx:
        held = tx.rows("SELECT count(*) FROM notification WHERE status = 'deferred'")[0][0]
    assert held == 1                                   # the digest waits for its hour
    worker(client, noon.replace(hour=DIGEST_HOUR_UTC) + dt.timedelta(days=1)).run_once()
    assert len(inbox(client, digest)) == 1
    assert {m.to for m in mail.sent if m.template == ALERTS} == {"quiet@example.com", "digest@example.com"}


def test_a_failed_email_is_retried_without_a_second_alert(client, db, mail):
    renter, _ = account(client, "renter@example.com")
    lister, _ = account(client, "lister@example.com")
    save_search(client, renter, "Any", {"boroughs": ["brooklyn"]})
    listing(client, lister)
    mail.fail = True
    counts = worker(client).run_once()
    assert counts["delivered"] == 1 and counts["email_failed"] == 1
    assert len(inbox(client, renter)) == 1               # the in-app alert still went out (UC-6 alt. 4)

    mail.fail = False
    assert worker(client).run_once()["email_sent"] == 1
    assert len(inbox(client, renter)) == 1 and len([m for m in mail.sent if m.template == ALERTS]) == 1

    # Email off: nothing is queued for the next alert.
    assert client.put("/me/notification-settings", json={"email": False}, headers=renter).status_code == 200
    listing(client, lister, address_line="2 Test Street")
    assert worker(client).run_once()["email_sent"] == 0


EDITABLE = ("address_line", "unit", "borough", "postal_code", "title", "advertised_rent_cents", "bedrooms",
            "bathrooms", "area_sqft", "move_in_date", "min_lease_days", "amenities", "availability")


def edit(client, headers, card, **changes):
    body = {name: card[name] for name in EDITABLE if card.get(name) is not None} | changes
    response = client.put(f"/admin/listings/{card['id']}", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_submission_waits_for_approval_and_admin_changes_reach_watchers(client, db, mail):
    renter, _ = account(client, "renter@example.com")
    lister, _ = account(client, "lister@example.com")
    save_search(client, renter, "Brooklyn", {"boroughs": ["brooklyn"]})
    pending = listing(client, lister, approve=False, address_line="5 Wait St", unit="2", min_lease_days=None)
    assert pending["status"] == "under_review"
    assert client.get("/search").json()["total"] == 0
    assert worker(client).run_once()["new_match"] == 0
    assert client.get("/admin/listings", headers=lister).status_code == 403

    admin = approver(client)
    [item] = client.get("/admin/listings", headers=admin).json()["items"]     # "pending" by default
    assert item["listing"]["id"] == pending["id"] and item["submitted_by"] == ["lister"]
    assert item["scope_problems"] == ["Minimum lease is Unknown: a listing needs one of at least 30 days."]
    refused = client.post(f"/admin/listings/{pending['id']}/approve", headers=admin)
    assert refused.status_code == 409 and "Minimum lease is Unknown" in refused.text

    # Fixed and approved, it enters search, and the saved search hears of it on the next tick.
    fixed = edit(client, admin, pending, min_lease_days=365)
    assert (fixed["listing"]["status"], fixed["scope_problems"]) == ("under_review", [])
    approved = client.post(f"/admin/listings/{pending['id']}/approve", headers=admin)
    assert approved.status_code == 200 and approved.json()["listing"]["status"] == "searchable"
    assert client.get("/admin/listings", params={"q": "wait st", "status": "searchable"},
                      headers=admin).json()["total"] == 1
    assert worker(client).run_once()["new_match"] == 1
    assert inbox(client, renter)[0]["title"] == "New match for “Brooklyn”\n5 Wait St 2 · 2 bd · $3,000/mo"

    # A corrected rent is a price change; removal tells watchers; a restored listing is not new again.
    edit(client, admin, approved.json()["listing"], advertised_rent_cents=290_000, min_lease_days=365)
    worker(client).run_once()
    assert inbox(client, renter)[0]["title"].startswith("Price drop: 5 Wait St 2\n$3,000 → $2,900/mo")
    removed = client.post(f"/admin/listings/{pending['id']}/remove", headers=admin)
    assert removed.status_code == 200 and removed.json()["listing"]["status"] == "removed"
    assert client.post(f"/admin/listings/{pending['id']}/remove", headers=admin).status_code == 409
    worker(client).run_once()
    assert inbox(client, renter)[0]["title"] == "No longer listed: 5 Wait St 2\nMatched your saved search “Brooklyn”"
    restored = client.post(f"/admin/listings/{pending['id']}/restore", headers=admin)
    assert restored.status_code == 200 and restored.json()["listing"]["status"] == "searchable"
    assert worker(client).run_once()["new_match"] == 0 and len(inbox(client, renter)) == 3

    # Rejecting a submission is removing it; it never reaches search or alerts.
    other = listing(client, lister, approve=False, address_line="7 Nope Ave", unit="1")
    rejected = client.post(f"/admin/listings/{other['id']}/remove", headers=admin)
    assert rejected.status_code == 200 and rejected.json()["listing"]["status"] == "removed"
    assert worker(client).run_once()["new_match"] == 0
