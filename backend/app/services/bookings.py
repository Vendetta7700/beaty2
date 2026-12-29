"""Internal booking transactions. Callers must establish actor authority first.

No HTTP routes are exposed. Request fingerprint creation and replay verification
are deliberately supplied by the caller; this module never substitutes a digest.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    bookings, clients, schedule_revision, services, studio_settings, telegram_identities,
)
from app.services.availability import available_slots
from app.services.lifecycle import Actor, record_booking_event, validate_transition


class BookingError(ValueError):
    pass


class BookingConflict(BookingError):
    pass


class ExistingRequest(BookingConflict):
    """Caller must verify the original request before returning this booking."""
    def __init__(self, booking_id: int):
        self.booking_id = booking_id
        super().__init__("Request key already exists; verification required")


@dataclass(frozen=True)
class Fingerprint:
    value: bytes
    key_version: int
    format_version: int


@dataclass(frozen=True)
class NewBooking:
    client_id: int
    service_id: int
    starts_at: datetime
    request_key: UUID
    comment: str | None = None
    limit_override_reason: str | None = None


def _lock_calendar(session: Session) -> None:
    session.execute(select(schedule_revision.c.id).where(schedule_revision.c.id == 1)
                    .with_for_update(read=True)).scalar_one()


def _existing(session: Session, actor: Actor, key: UUID) -> int | None:
    return session.execute(select(bookings.c.id).where(
        bookings.c.created_by_type == actor.kind,
        bookings.c.created_by_telegram_identity_id == actor.telegram_identity_id,
        bookings.c.request_key == key,
    )).scalar_one_or_none()


def _recipient(session: Session, client_id: int) -> int | None:
    return session.execute(select(telegram_identities.c.telegram_user_id)
                           .where(telegram_identities.c.client_id == client_id)).scalar_one_or_none()


def create_booking(
    session: Session, request: NewBooking, actor: Actor, fingerprint: Fingerprint,
    *, now: datetime | None = None,
) -> int:
    """Own a transaction on a fresh Session; return the new internal booking ID."""
    if actor.kind not in {"client", "admin"} or actor.telegram_identity_id is None:
        raise BookingError("A booking creator is required")
    if request.starts_at.utcoffset() is None:
        raise BookingError("An aware start time is required")
    if not fingerprint.value or fingerprint.key_version < 1 or fingerprint.format_version < 1:
        raise BookingError("A versioned request fingerprint is required")
    now = now or datetime.now(timezone.utc)
    try:
        with session.begin():
            _lock_calendar(session)
            client = session.execute(select(clients).where(clients.c.id == request.client_id)
                                     .with_for_update()).mappings().one_or_none()
            existing = _existing(session, actor, request.request_key)
            if existing is not None:
                raise ExistingRequest(existing)
            if client is None or client["merged_into_id"] is not None:
                raise BookingError("Client is missing or merged")
            count = session.execute(select(func.count()).select_from(bookings).where(
                bookings.c.client_id == request.client_id,
                bookings.c.status.in_(("pending", "confirmed")),
            )).scalar_one()
            if count >= 3 and not (actor.kind == "admin" and
                                   (request.limit_override_reason or "").strip()):
                raise BookingConflict("Active booking limit reached")
            service = session.execute(select(services).where(
                services.c.id == request.service_id, services.c.active.is_(True),
                services.c.archived_at.is_(None),
            )).mappings().one_or_none()
            if service is None:
                raise BookingError("Service not found or inactive")
            settings = session.execute(select(studio_settings).where(studio_settings.c.id == 1)
                                       ).mappings().one()
            from zoneinfo import ZoneInfo
            day = request.starts_at.astimezone(ZoneInfo(settings["timezone"])).date()
            slot = next((s for s in available_slots(session, request.service_id, day, now=now)
                         if s.starts_at == request.starts_at), None)
            if slot is None:
                raise BookingConflict("Interval is unavailable")
            booking_id = session.execute(insert(bookings).values(
                client_id=request.client_id, service_id=request.service_id,
                created_by_type=actor.kind, created_by_telegram_identity_id=actor.telegram_identity_id,
                client_name=client["name"], phone=client["phone"], comment=request.comment,
                service_name=service["name"], price=service["price"], currency=service["currency"],
                duration_minutes=service["duration_minutes"], buffer_minutes=settings["buffer_minutes"],
                starts_at=slot.starts_at, ends_at=slot.ends_at, status="pending",
                request_key=request.request_key, request_fingerprint=fingerprint.value,
                fingerprint_key_version=fingerprint.key_version,
                fingerprint_format_version=fingerprint.format_version,
                limit_override_reason=request.limit_override_reason if count >= 3 else None,
            ).returning(bookings.c.id)).scalar_one()
            record_booking_event(session, booking_id=booking_id, previous=None, target="pending",
                actor=actor, reason=request.limit_override_reason if count >= 3 else None,
                recipient_telegram_id=_recipient(session, request.client_id),
                max_attempts=settings["notification_settings"]["max_attempts"])
            return booking_id
    except IntegrityError as exc:
        code = getattr(exc.orig, "sqlstate", None)
        if code not in {"23505", "23P01"}:
            raise
        # The failed transaction has ended. A concurrent winner is visible in a new one.
        with session.begin():
            existing = _existing(session, actor, request.request_key)
        if existing is not None:
            raise ExistingRequest(existing) from exc
        if code == "23P01":
            raise BookingConflict("Interval is unavailable") from exc
        raise


def change_status(
    session: Session, booking_id: int, target: str, actor: Actor, *,
    reason: str | None = None, now: datetime | None = None,
) -> None:
    """Apply a state change after the caller has authorized the operation."""
    now = now or datetime.now(timezone.utc)
    with session.begin():
        _lock_calendar(session)
        client_id = session.execute(select(bookings.c.client_id).where(bookings.c.id == booking_id)
                                    ).scalar_one_or_none()
        if client_id is None:
            raise BookingError("Booking not found")
        session.execute(select(clients.c.id).where(clients.c.id == client_id)
                        .with_for_update()).scalar_one()
        booking = session.execute(select(bookings).where(bookings.c.id == booking_id)
                                  .with_for_update()).mappings().one()
        if booking["client_id"] != client_id:
            raise BookingConflict("Booking owner changed")
        settings = session.execute(select(studio_settings).where(studio_settings.c.id == 1)
                                   ).mappings().one()
        validate_transition(booking["status"], target, starts_at=booking["starts_at"],
            ends_at=booking["ends_at"], now=now,
            cancellation_cutoff_minutes=settings["cancellation_cutoff_minutes"],
            client_cancellation=actor.kind == "client")
        session.execute(update(bookings).where(bookings.c.id == booking_id)
                        .values(status=target, updated_at=now))
        record_booking_event(session, booking_id=booking_id, previous=booking["status"], target=target,
            actor=actor, reason=reason, recipient_telegram_id=_recipient(session, client_id),
            max_attempts=settings["notification_settings"]["max_attempts"])
