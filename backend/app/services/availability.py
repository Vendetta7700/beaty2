"""Read-only calculation of a single studio calendar in real elapsed time."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    bookings, schedule_exceptions, services, studio_settings, time_blocks, weekly_schedule,
)

UTC = timezone.utc


class CalendarError(ValueError):
    """Calendar input or stored configuration cannot be used."""


@dataclass(frozen=True)
class Slot:
    starts_at: datetime
    ends_at: datetime
    occupied_until: datetime


def local_instants(day: date, clock: time, zone: ZoneInfo) -> list[datetime]:
    """Return UTC instants for a wall time; skip gaps and retain both folds."""
    wall = datetime.combine(day, clock)
    candidates = set()
    for fold in (0, 1):
        instant = wall.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == wall:
            candidates.add(instant)
    return sorted(candidates)


def overlaps(start: datetime, end: datetime, other_start: datetime, other_end: datetime) -> bool:
    return start < other_end and other_start < end


def available_slots(
    session: Session, service_id: int, day: date, *, now: datetime | None = None,
) -> list[Slot]:
    """Return a preview, which must be rechecked inside any booking transaction."""
    now = now or datetime.now(UTC)
    if now.utcoffset() is None:
        raise CalendarError("Current time must have a timezone")
    settings = session.execute(select(studio_settings).where(studio_settings.c.id == 1)).mappings().one()
    service = session.execute(select(services).where(
        services.c.id == service_id, services.c.active.is_(True), services.c.archived_at.is_(None),
    )).mappings().one_or_none()
    if service is None:
        raise CalendarError("Service not found or inactive")
    zone = ZoneInfo(settings["timezone"])
    exception = session.execute(select(schedule_exceptions).where(
        schedule_exceptions.c.local_date == day,
    )).mappings().one_or_none()
    hours = exception if exception is not None else session.execute(
        select(weekly_schedule).where(weekly_schedule.c.weekday == day.isoweekday())
    ).mappings().one_or_none()
    if hours is None or not hours["is_open"]:
        return []
    opening = datetime.combine(day, hours["start_time"])
    closing = datetime.combine(day, hours["end_time"])
    close_instants = local_instants(day, hours["end_time"], zone)
    if not close_instants:
        raise CalendarError("Nonexistent closing time in studio timezone")
    close = max(close_instants)
    start_instants = local_instants(day, hours["start_time"], zone)
    if not start_instants:
        raise CalendarError("Nonexistent opening time in studio timezone")
    lower = min(start_instants)
    upper = close + timedelta(minutes=settings["buffer_minutes"])
    active = session.execute(select(bookings.c.starts_at, bookings.c.occupied_until).where(
        bookings.c.status.in_(("pending", "confirmed")),
        bookings.c.starts_at < upper, bookings.c.occupied_until > lower,
    )).all()
    blocks = session.execute(select(time_blocks.c.starts_at, time_blocks.c.ends_at).where(
        time_blocks.c.starts_at < close, time_blocks.c.ends_at > lower,
    )).all()
    result = []
    wall = opening
    while wall < closing:
        for start in local_instants(day, wall.time(), zone):
            end = start + timedelta(minutes=service["duration_minutes"])
            reserve = end + timedelta(minutes=settings["buffer_minutes"])
            if start < now or end > close:
                continue
            if any(overlaps(start, reserve, a, b) for a, b in active):
                continue
            if any(overlaps(start, end, a, b) for a, b in blocks):
                continue
            result.append(Slot(start, end, reserve))
        wall += timedelta(minutes=settings["slot_minutes"])
    return sorted(result, key=lambda slot: slot.starts_at)
