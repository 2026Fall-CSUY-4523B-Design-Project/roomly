# Changelog

All notable changes to this project are documented here, following [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

## [2.3.0] - 2026-12-07

### Added
- Listing detail pages and data reports, guest comparisons, and saved comparisons with group fit and
  change tracking.
- Group management and discussion rooms with messages, reactions, and polls. A notification inbox
  and preferences let users manage alerts, quiet hours, and digest delivery.
- Search filters, pagination, saved searches, ranking preferences, and commute destinations.
- Listing feed collection and an administrator workspace for sources, duplicate candidates, and
  data reports.
- Saved-search alerts for new matches, price changes, and removed listings. The delivery worker
  checks eligibility, quiet hours, and digest settings before delivering inbox and email alerts.
- Administrator approval of user listings: a listing a user adds waits until an administrator
  approves it, and only then appears in search and new-match alerts. The administrator page has a
  **Listings** tab (the default) to review submissions, see why one cannot be approved yet, edit
  any listing's values, reject, remove and restore; **Correct listing** on a data report opens
  that listing's editor. A user's possible duplicate is queued for review, never merged at once.
  New-match alerts now count from when a listing entered search (`listing.listed_at`, migration
  0004), so an approved listing alerts like a new one.
- The duplicate check no longer misses a listing whose ZIP code or borough is left blank: an
  Unknown value on either side is no disagreement, though such a match is always left for review.
- `/listings/new` and an **Add listing** button in the header for signed-in users: manual entry of a
  listing found elsewhere (`POST /listings`), with an optional link kept as its source. After saving,
  the page says the listing waits for an administrator before it appears in search.

### Changed
- SampleFeed simulates a listings API instead of RentCast for development and demos: its catalog
  (`backend/src/roomly/service/sample_catalog.py`) grows from 9 to 45 synthetic listings across
  all five boroughs, and with `config.market` on, rents change and listings leave and return over
  time (one market period a day, `period_hours` to change it), so runs produce price-change and
  removal alerts. The seed turns the market on and runs SampleFeed once, so a fresh database
  starts with every listing. New SampleFeed sources from the admin page use the market too.
- The demo accounts are now `user1`, `user2` and `user3`, all with password `user` (user1 owns
  "Bushwick crew", user2 is a member, user3 is outside it and owns "Astoria search"). user1 starts
  without quiet hours, so alerts arrive as soon as they are made.

### Removed
- The RentCast adapter, its `ROOMLY_RENTCAST_API_KEY` setting and its option on the admin page.
  Roomly reads no live listings API: feed listings come from the SampleFeed simulator, and others
  are entered by hand.

## [2.2.1] - 2026-11-21

### Fixed
- The API's mail client sends its own `User-Agent`; Cloudflare rejected the default Python agent with
  error 1010, so no verification or reset email was ever sent in production.
- `deploy/deploy.sh` and `deploy/deploy-to-host.sh` are executable in git, and `test-deploy.sh` checks it.

## [2.2.0] - 2026-11-20

First production release: accounts confirm their email, the stack deploys itself from a tag, and
the backend implements every SSDS use case. `POST /auth/sign-up` no longer returns a session, so
clients must sign in after confirming the address.

### Added
- Continuous deployment off a `v*` tag: the tests run, both images are pushed to ghcr.io, the mail
  Worker is deployed, and the host is asked to `deploy <tag>` over an ssh key that can run nothing
  else. There is no approval step; the tag is the deploy. `ci.yml` also builds both images and starts
  the production compose stack on every pull request, so a broken Dockerfile or compose file fails
  before the tag does.
- `backend/Dockerfile`, `frontend/Dockerfile`, `deploy/docker-compose.yml`: the API and the frontend
  as unprivileged, read-only containers beside PostgreSQL, with migrations baked into the API image.
- `deploy/test-deploy.sh` runs `deploy.sh` against fake docker/curl: argument refusal, success, failed
  pull, each health check failing, and rollback.
- `deploy/deploy.sh`: the host half of a deploy — argument check, `compose pull`, `up -d`, health
  checks through both the API and the frontend, and an automatic rollback to the previous tag.
- `mail/`: the Cloudflare Worker behind `mail.roomly.bid`. `POST /v1/send` renders verification and
  password-reset mail and requires an HMAC over the timestamp and body; Email Routing inbound mail
  is forwarded to the support inbox and bounces are dropped. Vitest covers signing, templates and
  routing without a Cloudflare account.
- `docs/deploy.md` covering the host, Cloudflare DNS and mail setup, the deploy key, rollback, and
  what a compromised container can and cannot reach.
- `docs/frontend/` covering routing, API access, authentication and UI conventions.
- `docs/backend/` split into layers, database, endpoints and traceability; `docs/backend.md` is gone
  and the README is trimmed to the shared setup and links to both doc sets.
- The remaining service methods, completing all eight SSDS use cases: group creation, invitations,
  acceptance, ownership transfer, removal and dissolution; manual listing submission with address
  normalization and duplicate candidates; listing cards with source provenance, conflicts, price
  history and price per sq ft; administrator source management, duplicate merge/keep-separate/split
  and data-report resolution; hard-constraint search, saved searches and up to three commute
  destinations; comparison preview, save, share and change tracking; room messages, reactions and
  polls; notifications with per-kind settings; and account deletion that scrubs personal data.
- `service/access.py` re-checks current group membership inside each action's transaction, and
  `service/notification_events.py` creates message alerts in the posting transaction.
- `tests/test_services.py` exercises every use case through HTTP on PostgreSQL and SQLite.
- `script/seed.sh` fills a development database with a coherent demo world (five accounts, two
  groups, four listings, a held duplicate, messages, a poll, notifications, comparisons and saved
  searches); `--reset` empties the tables first.
- `docs/testing/uat.md`: the user acceptance test plan for major releases, covering every
  user-facing journey, the seeded accounts, severity levels, traceability and sign-off.
- Real sign-up, sign-in, current-account lookup, and sign-out with salted scrypt passwords,
  seven-day bearer sessions, hashed tokens, and immediate session revocation.
- Browser sign-up/sign-in forms, per-tab session restoration, expiry handling, and account navigation.
- HTTP authentication tests on PostgreSQL and SQLite, including concurrent duplicate sign-ups.

- Email confirmation and password reset: sign-up emails a 24-hour single-use link and creates no
  session, sign-in is refused (`403`, `email_not_verified`) until it is opened, and
  `/forgot-password` sends a 30-minute reset link that signs the account out everywhere. Links are
  stored as SHA-256 hashes and limited to one a minute and three an hour per account. Migration
  `0002_auth_email` (both engines) adds `email_verified_at`, marks existing accounts verified, and
  creates `auth_token`.
- `ROOMLY_MAIL`, `ROOMLY_MAIL_URL`, `ROOMLY_MAIL_SECRET`, `ROOMLY_APP_URL`: production sends through
  a signed HTTP call to the mail Worker; development logs the links.

- Support inbox at `https://mail.roomly.bid/`: every message sent to any `@roomly.bid` address is
  parsed and stored in D1 and shown in a password-protected web inbox (list, search, per-recipient
  filter, read, delete). Plain text only, a strict CSP, a signed session cookie, a login throttle and a
  daily purge of mail older than 90 days. Forwarding to a private mailbox (`SUPPORT_INBOX`) is now optional.
- `INBOX_AUTH=off` opens the inbox to anyone, read-only, for demos; it is set for production in
  `mail/wrangler.jsonc`.
- The mail deploy action applies D1 migrations before each deploy.

### Fixed
- Mail Worker: Reply-To is the public `SUPPORT_ADDRESS`; inbound mail is forwarded to a private
  `SUPPORT_INBOX` Worker secret (it used to forward `support@roomly.bid` to itself).

### Changed
- `POST /auth/sign-up` answers `201 {email, verification_sent}` instead of a session.

### Removed
- Fixture mode (`ROOMLY_FIXTURES`, `roomly/fixtures.py` and the 501 responses): every endpoint now
  returns real data, so the development-only sample responses are gone.

## [2.1.0] - 2026-10-29

First release, matching SSDS-001 v2.1.

### Added
- Database schema, 21 tables, in two dialects: `db/migrations/postgres/0001_init.sql` and `db/migrations/sqlite/0001_init.sql`. Unknown values are NULL and money is integer cents. The database itself enforces the SSDS invariants: at most six members per group, administrators never members, one owner, at most three commute destinations, searchable listings in scope (R-2.1), closed polls reject votes, one reaction and one vote per member, one notification per event, and retried fetches not stored twice.
- PostgreSQL as the primary database with a SQLite fallback. When `DATABASE_URL` is unreachable at startup, the backend logs a warning and runs on `ROOMLY_SQLITE_FALLBACK` (`db/roomly.sqlite3` in dev, off in prod). `DATABASE_URL=sqlite:///...` runs on SQLite only, and `/health` reports the engine in use.
- Migration runner: applies each file once and records it in `schema_migration`, under an advisory lock on Postgres or `BEGIN IMMEDIATE` on SQLite. It runs on server start and from `script/backend.sh migrate`.
- Backend skeleton for the eight SSDS use cases (§8.1.2.1–8):
  - DTOs with declarative validation and FastAPI-style 422 errors;
  - controllers declaring all 56 endpoints, with OpenAPI request/response schemas;
  - hand-written SQL mappers and one entity per table;
  - service classes as stubs: every method raises `NotImplementedError`, answered with HTTP 501.
  See `docs/backend.md` for the endpoint map, traceability and the to-do list.
- Fixture mode (`ROOMLY_FIXTURES`, on in dev): stub endpoints answer with consistent sample responses from `roomly/fixtures.py` (real status codes, `X-Roomly-Fixture: 1`, validation and the bearer check still applied) so the frontend can be built before the logic exists.
- Frontend directory skeleton: `components/`, `lib/`, `styles/`, `public/` next to `pages/`.
- Backend tests for DTO validation, DDL invariants (on both Postgres and SQLite), fallback selection and fixture coverage.
- `docs/backend.md`.
- Monorepo skeleton: `backend/` (fastapi-reborn app with `/health`, pytest), `frontend/` (Next.js 12 + React 17, `/api/*` rewritten to the backend), `db/` (migrations), `docs/`.
- `packages/fastapi-reborn` as a git submodule pinned to v0.1.0; backend consumes it as an editable path dependency.
- `script/backend.sh`, `script/frontend.sh`, `script/database.sh` (foreground local Postgres in `db/data`, port 5433).
- Frontend build config: `next.config.js`, `jsconfig.json`, `.npmrc`, `.nvmrc`, `.env.example`; `dev`/`build` set `--openssl-legacy-provider` because Next 12.0.0's webpack 5 uses MD4 hashing, unsupported on Node 17+.
- Root `.gitignore`.
- dev/prod configuration: `roomly.config.Settings` driven by `ROOMLY_ENV` (prod binds 0.0.0.0, INFO logs, requires `DATABASE_URL`); `script/backend.sh prod`; `.env.example`.
- `script/run.sh [--dev|--prod]`: runs the whole stack with per-service log prefixes. `--dev` (default): local Postgres + backend + frontend dev, waits for Postgres before starting the backend; `--prod`: backend prod + frontend build/start against an external DB (`DATABASE_URL` required). Ctrl-C stops all (bash 3.2 compatible).
- `script/release.sh`: builds backend + fastapi-reborn wheels and a frontend tarball into `dist/`.
- GitHub Actions: `ci.yml` (backend lint+test, frontend build) and `release.yml` (tag `v*` -> tests, release.sh, GitHub Release with artifacts). Private submodule is cloned over SSH with a read-only deploy key (`SUBMODULE_SSH_KEY` secret).

### Changed
- The backend runs on FastAPI (0.162) and pydantic 2, served by uvicorn, instead of fastapi-reborn:
  - DTOs are frozen pydantic models (`dto.base.DTO`). Strings are stripped except `Secret` passwords, request numbers and booleans are strict (`true` is not 1, `"3"` is not 3), `Distinct` rejects repeated list items, and patterns match the whole value. `check()` still reports each cross-field problem at its field.
  - Endpoints declare typed path and query parameters and request DTOs, so FastAPI validates them and documents them in OpenAPI. `Depends` resolves the services and the bearer user. Blocking endpoints are plain `def` and run in FastAPI's thread pool.
  - 422 bodies keep the shape `{"detail": [{"type", "loc", "msg", "input"}]}` and now use pydantic's error types: a non-object body is `model_type`, and a blank poll option or amenity is a `string_too_short` at that item.
  - `/docs` serves Swagger UI and `/redoc` serves ReDoc; `/openapi.json` is unchanged.
  - Tests use FastAPI's `TestClient` (dev dependency `httpx2`).
- CI and release start a `postgres:18` service for the backend tests; the release also ships `roomly-db-<v>.tar.gz` (the migrations).
- Backend depends on `psycopg[binary]` and `psycopg-pool`.
- Node 20 -> 24 (`frontend/.nvmrc`, `engines.node >=24`); CI actions bumped to their Node 24 majors (checkout v7, setup-node v7, pnpm/action-setup v6, setup-uv v10, ssh-agent v0.10).

### Removed
- The `packages/fastapi-reborn` submodule, the `SUBMODULE_SSH_KEY` deploy-key steps in CI and release, and the fastapi-reborn wheel from releases.
- The hand-written validator and JSON Schema generator in `dto/base.py` (`rule`, `parse`, `schema_of`, `body`, `returns`) and the controller helpers that wrapped them (`read`, `run`, `path_uuid`, `query_uuid`, `paging`, `choice`), as well as the `MessageCursor` DTO.
