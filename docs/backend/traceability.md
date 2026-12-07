# Traceability and tests

Every SSDS use case has the same four pieces, one per layer:

| Use case | Controller | Service | Mapper | DTOs |
| --- | --- | --- | --- | --- |
| UC-1 Login | `account_controller` | `AccountService` | `account_mapper` | `dto/account` |
| UC-1 Group Management | `group_controller` | `GroupService` | `group_mapper` | `dto/group` |
| UC-2 Listing Submission | `listing_controller` | `ListingService` | `listing_mapper` | `dto/listing` |
| UC-2 Listing Administration | `admin_controller` | `AdminService`, `IngestionService` | `listing_mapper` | `dto/admin` |
| UC-3 Search and Ranking | `search_controller` | `SearchService`, `RankingService` | `search_mapper`, `listing_mapper` | `dto/search` |
| UC-4 Comparison | `comparison_controller` | `ComparisonService` | `comparison_mapper` | `dto/comparison` |
| UC-5 Group Discussion | `room_controller` | `RoomService` | `room_mapper` | `dto/room` |
| UC-6 Notifications | `notification_controller` | `NotificationService`, `DeliveryWorker` | `notification_mapper` | `dto/notification` |

`service/access.py` holds the current-membership check every group, comparison and room action
re-runs inside its transaction. `service/notification_events.py` creates message alerts in the
posting transaction, so the message and its notifications commit together. `service/routing.py`
holds the RoutingClient, its RoutingSimulator (`ROOMLY_ROUTING`: `normal`, `slow` or `outage`) and
the CommuteEstimator that search, ranking and comparison use for commute times (R-3.5).

Listing alerts (UC-6, R-6.1 to R-6.4): `service/listing_alerts.py` records `price_change` and
`removed` alerts inside the ingestion transaction that changes the listing, for everyone who saved
a comparison holding it and every saved search with alerts on that it meets (hard constraints
only). `service/delivery_worker.py` holds the DeliveryWorker (`ROOMLY_DELIVERY`, on by default in
prod), which every minute turns listings that entered search (`listed_at`) since a saved search's `last_matched_at`
into `new_match` alerts (commute limit included), rechecks every pending or deferred alert and
delivers, defers (quiet hours; a digest until 13:00 UTC) or suppresses it, and emails one summary
per recipient through the mail Worker's `alerts` template, retrying a failed email for a day.

Listing approval (UC-2): a listing a user submits waits (`under_review`) until an administrator
approves it on the admin page's Listings tab (`AdminService.approve_listing`), and a possible
duplicate of it is queued for review rather than merged. The administrator can also correct any
listing's values, remove it and restore it. `listing.listed_at`, set by trigger the first time a
listing becomes searchable, is what new-match alerts look at, so an approved listing alerts like
a new one.

Feed ingestion (UC-2, R-2.1 to R-2.4): `service/sources.py` holds the SourceAdapter interface and
its one adapter, `SampleFeedAdapter` (the free, offline simulator over the NYC places in
`service/sample_catalog.py`, with a `market` mode in which rents change and listings leave and
return over time, and an `outage` mode). Roomly reads no live listings API.
`service/ingestion_service.py` holds IngestionService, which stores each fetched record through
`place_new_record` (the same path as a manual entry) or refreshes the listing it already belongs
to, marks removed what a complete fetch no longer returns, and the Collector thread
(`ROOMLY_COLLECTOR`, on by default in prod) that runs each enabled feed when its `interval_minutes`
has passed (default hourly). After a failed run the collector retries in 5,
10, 20… minutes, never more often than the interval, until a run succeeds.

## Tests

`script/backend.sh test` runs all of `backend/tests/`. Database tests are parametrized over both
engines and need a reachable Postgres (see the repo README); they skip locally without one and fail
in CI.

| File | Covers |
| --- | --- |
| `test_services` | every use case through HTTP: groups, listings, admin review, search, comparison, rooms, notifications, account deletion |
| `test_ranking` | explained ranking (R-3.3), stated preferences (R-3.4), commute in the ranking, the per-member fit matrix |
| `test_alerts` | new-match, price-change and removal alerts and who receives them, the DeliveryWorker's recheck, quiet hours, digest, and email retry |
| `test_ingestion` | the SampleFeed simulator and its market, runs (with a scripted test feed for partial fetches, inactive listings and failures) through `POST /admin/ingest`: new, held, merged, updated, removed and restored listings, removal of what a complete fetch no longer lists, retries, a failed fetch, the collector's interval and backoff |
| `test_auth` | the account lifecycle and sessions, on both engines |
| `test_auth_email` | email confirmation, password reset, send throttling, mail failures, the mail client's signature, the 0002 backfill |
| `test_dto` | validation rules, 422 locations, the OpenAPI document |
| `test_schema` | DDL invariants, on both engines |
| `test_database` | primary/fallback selection |
| `test_config`, `test_health` | settings and the health payload |

HTTP-level tests use FastAPI's `TestClient`.

## Remaining work

SSDS v3.1 §15 lists these as not built yet, together with feed ingestion, which is now built
(above); the SSDS still needs that update.

- Importing a listing from a URL (UrlAdapter, R-2.1).
- Address lookup: GeocodingClient and its simulator. Commute destinations take coordinates
  until it exists.
- The map view (R-3.2).
- Live room push over WebSocket (R-5, IF-02), through the PushGateway.
- Personal data export.
- A way to grant the administrator role. The seed creates the administrator `admin` (password `admin`);
  any other account needs `UPDATE app_user SET role = 'admin'`.
