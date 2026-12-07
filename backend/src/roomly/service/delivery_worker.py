"""DeliveryWorker (§11, C-08): finds new saved-search matches, delivers alerts and sends their email.

Each tick (``run_once``) does three things, each record in its own short transaction:

1. **Match.** For every saved search with alerts on, the listings that entered search since its
   watermark (``last_matched_at``) that meet it become ``new_match`` alerts, and the watermark
   moves on. The window overlaps the previous one by a few minutes so a listing committed late is
   not missed; the alert's unique key makes the overlap harmless (R-6.2). With the routing service
   down, a search with a commute limit waits for the next tick instead of alerting on a guess.
2. **Deliver.** Every pending or deferred alert is checked again (R-6.4). It is suppressed when
   the recipient deleted the account, turned the kind off, left the group (a message), or no
   longer has a saved search with alerts on or a comparison holding the listing (a listing
   alert). It is deferred during quiet hours, and for a digest until the daily digest hour.
   Otherwise it is delivered (Figure 9-9).
3. **Email.** Delivered alerts whose email is pending go out as one summary per recipient
   (EmailClient.send(summary), IF-12). A failed email stays ``failed`` and is retried on later
   ticks for a day, without a second notification (UC-6 alt. 4).

Mail is sent outside any transaction, like every other send in the API.
"""

import datetime as dt
import logging
import threading
from collections import Counter, defaultdict
from collections.abc import Callable
from uuid import UUID

from roomly.db import Database, Tx
from roomly.entity import Notification, User
from roomly.mapper.account_mapper import UserMapper
from roomly.mapper.notification_mapper import NotificationMapper
from roomly.mapper.search_mapper import SavedSearchMapper
from roomly.service import listing_alerts
from roomly.service.listing_alerts import LISTING_KINDS
from roomly.service.mailer import ALERTS, AlertItem, Mailer, MailError, Message
from roomly.service.notification_events import in_quiet_hours
from roomly.service.search_service import SearchService

logger = logging.getLogger("roomly.delivery")

MATCH_OVERLAP = dt.timedelta(minutes=5)
EMAIL_RETRY_FOR = dt.timedelta(days=1)
DIGEST_HOUR_UTC = 13          # 8 or 9 in the morning in New York
EMAIL_ITEMS = 20              # alerts per summary email; the rest go in the next one


class DeliveryWorker:
    def __init__(self, db: Database, search: SearchService, mailer: Mailer | None,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
                 tick_seconds: float = 60.0) -> None:
        self.db = db
        self.search = search
        self.mailer = mailer
        self.clock = clock
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- one tick -------------------------------------------------------------------------------

    def run_once(self) -> Counter[str]:
        now = self.clock()
        counts: Counter[str] = Counter()
        self.match(now, counts)
        self.deliver(now, counts)
        self.email(now, counts)
        return counts

    def match(self, now: dt.datetime, counts: Counter[str]) -> None:
        with self.db.transaction() as tx:
            searches = SavedSearchMapper(tx).list_alerting()
        for saved in searches:
            # Never before the search was saved: what was listed then is not new to it.
            since = saved.created_at
            if saved.last_matched_at is not None:
                since = max(since, saved.last_matched_at - MATCH_OVERLAP)
            try:
                listings = self.search.new_matches(saved, since)
                if listings is None:
                    counts["match_waiting"] += 1   # routing is down; this search waits for the next tick
                    continue
                with self.db.transaction() as tx:
                    for listing in listings:
                        counts["new_match"] += listing_alerts.new_match(tx, saved, listing)
                    SavedSearchMapper(tx).set_matched(saved.id, now)
            except Exception:
                logger.exception("new-match alerts for saved search %s failed", saved.id)

    def deliver(self, now: dt.datetime, counts: Counter[str]) -> None:
        with self.db.transaction() as tx:
            waiting = NotificationMapper(tx).awaiting_delivery()
        for notification in waiting:
            try:
                with self.db.transaction() as tx:
                    user = UserMapper(tx).find(notification.recipient_id)
                    status = self._decide(tx, user, notification, now)
                    if status != notification.status:
                        NotificationMapper(tx).set_status(notification.id, status)
                counts[status] += 1
            except Exception:
                logger.exception("delivering notification %s failed", notification.id)

    @staticmethod
    def _decide(tx: Tx, user: User | None, n: Notification, now: dt.datetime) -> str:
        if user is None or user.deleted_at is not None or n.kind not in user.notify_kinds:
            return "suppressed"
        notifications = NotificationMapper(tx)
        if n.kind == "message":
            if n.group_id is None or not notifications.is_current_member(n.group_id, user.id):
                return "suppressed"
        elif n.kind in LISTING_KINDS and n.listing_id is not None:
            related = (notifications.watches_listing(user.id, n.listing_id)
                       or bool(SavedSearchMapper(tx).alerting_for_user(user.id)))
            if not related:
                return "suppressed"
        if in_quiet_hours(user, now) or (user.notify_digest and now.hour != DIGEST_HOUR_UTC):
            return "deferred"
        return "delivered"

    def email(self, now: dt.datetime, counts: Counter[str]) -> None:
        if self.mailer is None:
            return
        with self.db.transaction() as tx:
            queue = NotificationMapper(tx).email_queue(now - EMAIL_RETRY_FOR)
        by_recipient: dict[UUID, list[Notification]] = defaultdict(list)
        for notification in queue:
            by_recipient[notification.recipient_id].append(notification)
        for recipient_id, notifications in by_recipient.items():
            batch = notifications[:EMAIL_ITEMS]
            with self.db.transaction() as tx:
                user = UserMapper(tx).find(recipient_id)
                if user is None or user.deleted_at is not None or not user.notify_email or not user.email:
                    for n in batch:
                        NotificationMapper(tx).set_email_status(n.id, "none")
                    continue
            message = Message(ALERTS, user.email, display_name=user.display_name,
                              items=tuple(AlertItem(n.title, _path(n)) for n in batch))
            try:
                self.mailer.send(message)
                result = "sent"
            except MailError as exc:
                logger.warning("alert email to user %s failed: %s", recipient_id, exc)
                result = "failed"
            with self.db.transaction() as tx:
                for n in batch:
                    NotificationMapper(tx).set_email_status(n.id, result)
            counts[f"email_{result}"] += 1

    # --- the timer thread --------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="roomly-delivery", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("delivery tick failed")
            self._stop.wait(self.tick_seconds)


def _path(n: Notification) -> str:
    if n.listing_id is not None and n.kind in LISTING_KINDS:
        return f"/listings/{n.listing_id}"
    if n.group_id is not None:
        return f"/groups/{n.group_id}"
    return "/notifications"

