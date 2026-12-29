from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services.availability import local_instants, overlaps
from app.services.lifecycle import TransitionError, validate_transition

UTC = timezone.utc


def test_half_open_intervals():
    start = datetime(2099, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=1)
    assert not overlaps(start, end, end, end + timedelta(hours=1))
    assert overlaps(start, end, end - timedelta(minutes=1), end + timedelta(hours=1))


def test_local_time_conversion():
    assert local_instants(date(2099, 1, 1), time(9), ZoneInfo("Asia/Dushanbe")) == [
        datetime(2099, 1, 1, 4, tzinfo=UTC)
    ]
    assert local_instants(date(2025, 3, 9), time(2, 30), ZoneInfo("America/New_York")) == []
    assert len(local_instants(date(2025, 11, 2), time(1, 30), ZoneInfo("America/New_York"))) == 2


@pytest.mark.parametrize("previous,target", [
    ("pending", "confirmed"), ("pending", "rejected"), ("pending", "cancelled"),
    ("confirmed", "cancelled"), ("confirmed", "completed"), ("confirmed", "no_show"),
])
def test_allowed_transition(previous, target):
    now = datetime(2099, 1, 2, tzinfo=UTC)
    validate_transition(previous, target, starts_at=now-timedelta(hours=2),
                        ends_at=now-timedelta(hours=1), now=now,
                        cancellation_cutoff_minutes=1440, client_cancellation=False)


def test_temporal_transition_rules():
    now = datetime(2099, 1, 1, tzinfo=UTC)
    args = dict(starts_at=now+timedelta(hours=2), ends_at=now+timedelta(hours=3),
                now=now, cancellation_cutoff_minutes=1440)
    with pytest.raises(TransitionError):
        validate_transition("confirmed", "no_show", **args, client_cancellation=False)
    with pytest.raises(TransitionError):
        validate_transition("confirmed", "cancelled", **args, client_cancellation=True)
    with pytest.raises(TransitionError):
        validate_transition("cancelled", "confirmed", **args, client_cancellation=False)


def test_postgres_calendar_and_event():
    import os
    from decimal import Decimal
    from uuid import uuid4

    from sqlalchemy import create_engine, insert, select, update
    from sqlalchemy.orm import Session
    from app.models import (bookings, booking_events, clients, domain_events, notification_outbox,
                            services, studio_settings, telegram_identities, time_blocks)
    from app.services.availability import available_slots
    from app.services.lifecycle import Actor, record_booking_event

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL 16 test database")
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                with Session(bind=connection, join_transaction_mode="rollback_only") as session:
                    session.execute(update(studio_settings).where(studio_settings.c.id == 1)
                                    .values(buffer_minutes=15))
                    service = session.execute(insert(services).values(
                        name="Тест", description="", price=Decimal("123.45"), currency="TJS",
                        duration_minutes=90, active=True,
                    ).returning(services.c.id)).scalar_one()
                    client = session.execute(insert(clients).values(name="Тест", phone="0")
                                             .returning(clients.c.id)).scalar_one()
                    identity = session.execute(insert(telegram_identities).values(
                        telegram_user_id=uuid4().int % (2**62), client_id=client,
                    ).returning(telegram_identities.c.id)).scalar_one()
                    day = date(2099, 4, 6)
                    now = datetime(2099, 4, 5, tzinfo=UTC)
                    slots = available_slots(session, service, day, now=now)
                    assert slots
                    first = slots[0]
                    assert first.ends_at - first.starts_at == timedelta(minutes=90)
                    assert first.occupied_until - first.ends_at == timedelta(minutes=15)
                    booking = session.execute(insert(bookings).values(
                        client_id=client, service_id=service, created_by_type="client",
                        created_by_telegram_identity_id=identity, client_name="Тест", phone="0",
                        service_name="Тест", price=Decimal("123.45"), currency="TJS",
                        duration_minutes=90, buffer_minutes=15, starts_at=first.starts_at,
                        ends_at=first.ends_at, status="pending", request_key=uuid4(),
                    ).returning(bookings.c.id)).scalar_one()
                    event = record_booking_event(session, booking_id=booking, previous=None,
                        target="pending", actor=Actor("client", client, identity),
                        reason=None, recipient_telegram_id=None, max_attempts=5)
                    assert session.execute(select(booking_events.c.id).where(
                        booking_events.c.domain_event_id == event)).scalar_one()
                    assert session.execute(select(domain_events.c.id).where(
                        domain_events.c.id == event)).scalar_one()
                    remaining = available_slots(session, service, day, now=now)
                    assert all(s.starts_at >= first.occupied_until for s in remaining)
                    session.execute(insert(time_blocks).values(
                        starts_at=first.occupied_until,
                        ends_at=first.occupied_until+timedelta(hours=2),
                    ))
                    assert all(not (s.starts_at < first.occupied_until+timedelta(hours=2)
                                    and first.occupied_until < s.ends_at)
                               for s in available_slots(session, service, day, now=now))
            finally:
                transaction.rollback()
    finally:
        engine.dispose()
