"""Notification creation for the events that happen inside another transaction.

The caller passes its own ``Tx`` so the event and its alerts commit together; the unique
key (recipient, kind, event) makes a retried event a no-op (R-6.2).
"""

import datetime as dt

from roomly.db import Tx
from roomly.entity import Group, Message, User
from roomly.mapper.notification_mapper import NotificationMapper

TITLE_LIMIT = 200   # notification.title


def in_quiet_hours(user: User, now: dt.datetime) -> bool:
    """Quiet hours are stored in UTC (§16.6.3) and may run past midnight, e.g. 22:00 to 07:00."""
    start, end = user.quiet_start, user.quiet_end
    if start is None or end is None or start == end:
        return False
    moment = now.astimezone(dt.UTC).time().replace(tzinfo=None)
    if start < end:
        return start <= moment < end
    return moment >= start or moment < end


def holds_alerts(user: User, now: dt.datetime) -> bool:
    """UC-6 alt. flow 2: with quiet hours or a digest turned on, delivery waits (status deferred)."""
    return user.notify_digest or in_quiet_hours(user, now)


def notify_message(tx: Tx, group: Group, message: Message, author_name: str) -> None:
    """Alert every other current member who accepts message alerts.

    A room message applies the recipient's settings itself (§11.5, alert outbox): the alert is
    delivered at once, or deferred during quiet hours and for a digest.
    """
    if message.author_id is None:
        return
    # The body stays in the room: a title (and the email built from it, IF-12) never carries it.
    title = f"New message from {author_name} in {group.name}"[:TITLE_LIMIT]
    now = dt.datetime.now(dt.UTC)
    for recipient in NotificationMapper(tx).group_recipients(group.id, message.author_id):
        if "message" not in recipient.notify_kinds:
            continue
        NotificationMapper(tx).insert_once(
            recipient_id=recipient.id,
            kind="message",
            event_id=message.id,
            title=title,
            status="deferred" if holds_alerts(recipient, now) else "delivered",
            email_status="pending" if recipient.notify_email else "none",
            group_id=group.id,
        )
