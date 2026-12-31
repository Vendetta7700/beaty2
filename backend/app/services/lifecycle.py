"""Booking state rules and transactional business-event persistence.

Callers own the transaction and must supply the actual actor and enforce access
before invoking a mutation. No HTTP endpoints are registered by this module.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models import booking_events, domain_events, notification_outbox, notification_outbox_cycles


class TransitionError(ValueError):
    pass


TRANSITIONS = {
    "pending": frozenset({"confirmed", "rejected", "cancelled"}),
    "confirmed": frozenset({"cancelled", "completed", "no_show"}),
}


@dataclass(frozen=True)
class Actor:
    kind: str
    client_id: int | None
    telegram_identity_id: int | None


def validate_transition(
    previous: str, target: str, *, ends_at: datetime, starts_at: datetime,
    now: datetime, cancellation_cutoff_minutes: int, client_cancellation: bool,
) -> None:
    if target not in TRANSITIONS.get(previous, ()):
        raise TransitionError("Invalid status transition")
    if target in {"completed", "no_show"} and now < ends_at:
        raise TransitionError("Visit has not ended")
    if previous == "confirmed" and target == "cancelled" and client_cancellation:
        if starts_at - now < timedelta(minutes=cancellation_cutoff_minutes):
            raise TransitionError("Cancellation cutoff has passed")



def record_booking_event(
    session: Session, *, booking_id: int, previous: str | None, target: str,
    actor: Actor, reason: str | None, recipient_telegram_id: int | None,
    max_attempts: int, request_id=None,
    admin_notification_telegram_id: int | None = None,
) -> int:
    """Write history and notification intent in the caller's transaction."""
    event_id = session.execute(insert(domain_events).values(
        operation_id=uuid4(), event_type="booking.status_changed",
        aggregate_type="booking", aggregate_id=booking_id,
        payload={"booking_id": booking_id, "previous_status": previous, "status": target},
        schema_version=1, request_id=request_id,
    ).returning(domain_events.c.id)).scalar_one()

    session.execute(insert(booking_events).values(
        booking_id=booking_id, domain_event_id=event_id, previous_status=previous,
        new_status=target, actor_type=actor.kind, actor_client_id=actor.client_id,
        actor_telegram_identity_id=actor.telegram_identity_id, reason=reason,
    ))

    # Уведомление клиента
    if recipient_telegram_id is not None:
        outbox_id = session.execute(insert(notification_outbox).values(
            event_id=event_id,
            recipient_telegram_id=recipient_telegram_id,
            notification_type="booking.status_changed",
            payload={"booking_id": booking_id, "status": target},
            status="pending",
            attempt_count=0,
            cycle_attempt_count=0,
            cycle_number=1,
            max_attempts=max_attempts,
        ).returning(notification_outbox.c.id)).scalar_one()

        session.execute(insert(notification_outbox_cycles).values(
            outbox_id=outbox_id,
            cycle_number=1,
            max_attempts=max_attempts,
        ))

    # Отдельное уведомление администратору о новой заявке
    if admin_notification_telegram_id is not None and previous is None and target == "pending":
        admin_outbox_id = session.execute(insert(notification_outbox).values(
            event_id=event_id,
            recipient_telegram_id=admin_notification_telegram_id,
            notification_type="admin.booking_created",
            payload={"booking_id": booking_id, "status": target},
            status="pending",
            attempt_count=0,
            cycle_attempt_count=0,
            cycle_number=1,
            max_attempts=max_attempts,
        ).returning(notification_outbox.c.id)).scalar_one()

        session.execute(insert(notification_outbox_cycles).values(
            outbox_id=admin_outbox_id,
            cycle_number=1,
            max_attempts=max_attempts,
        ))

    return event_id
