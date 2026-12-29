"""PostgreSQL integration tests. All fixture data is rolled back."""
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.exc import IntegrityError

from app.models import (
    bookings, clients, domain_events, notification_attempts, notification_outbox,
    notification_outbox_cycles, services, telegram_identities, time_blocks,
)


@pytest.fixture
def db():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL 16 test database")
    engine = create_engine(url)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()
    engine.dispose()


@pytest.fixture
def booking_data(db):
    client_id = db.execute(insert(clients).values(name="Тест", phone="+992000000000")
                           .returning(clients.c.id)).scalar_one()
    identity_id = db.execute(insert(telegram_identities).values(
        telegram_user_id=uuid4().int % (2**62), client_id=client_id
    ).returning(telegram_identities.c.id)).scalar_one()
    service_id = db.execute(insert(services).values(
        name="Тестовая услуга", description="", price=Decimal("125.50"),
        currency="TJS", duration_minutes=90, active=True
    ).returning(services.c.id)).scalar_one()
    start = datetime(2099, 4, 6, 8, tzinfo=timezone.utc)
    return dict(client_id=client_id, service_id=service_id, created_by_type="client",
                created_by_telegram_identity_id=identity_id, client_name="Тест",
                phone="+992000000000", service_name="Тестовая услуга",
                price=Decimal("125.50"), currency="TJS", duration_minutes=90,
                buffer_minutes=15, starts_at=start, ends_at=start + timedelta(minutes=90),
                status="pending", request_key=uuid4())


def test_snapshot_and_generated_buffer(db, booking_data):
    row = db.execute(insert(bookings).values(**booking_data)
                     .returning(bookings.c.id, bookings.c.occupied_until)).one()
    assert row.occupied_until == booking_data["ends_at"] + timedelta(minutes=15)
    db.execute(update(services).where(services.c.id == booking_data["service_id"])
               .values(price=Decimal("200.00"), duration_minutes=60))
    saved = db.execute(select(bookings.c.price, bookings.c.duration_minutes)
                       .where(bookings.c.id == row.id)).one()
    assert saved == (Decimal("125.50"), 90)


def test_booking_overlap_and_adjacent(db, booking_data):
    db.execute(insert(bookings).values(**booking_data))
    overlapping = dict(booking_data, request_key=uuid4())
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(bookings).values(**overlapping))
    start = booking_data["ends_at"] + timedelta(minutes=15)
    adjacent = dict(booking_data, request_key=uuid4(), starts_at=start,
                    ends_at=start + timedelta(minutes=90))
    db.execute(insert(bookings).values(**adjacent))


def test_request_key_unique(db, booking_data):
    db.execute(insert(bookings).values(**booking_data))
    later = dict(booking_data, starts_at=booking_data["starts_at"] + timedelta(days=1),
                 ends_at=booking_data["ends_at"] + timedelta(days=1))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(bookings).values(**later))


def test_time_blocks_do_not_overlap(db):
    start = datetime(2099, 5, 1, 8, tzinfo=timezone.utc)
    db.execute(insert(time_blocks).values(starts_at=start, ends_at=start + timedelta(hours=1)))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(time_blocks).values(starts_at=start + timedelta(minutes=30),
                                                  ends_at=start + timedelta(hours=2)))
    db.execute(insert(time_blocks).values(starts_at=start + timedelta(hours=1),
                                          ends_at=start + timedelta(hours=2)))


def test_fk_and_price_checks(db, booking_data):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(bookings).values(**dict(booking_data, service_id=-1)))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(bookings).values(**dict(booking_data, price=Decimal("-1"))))


def test_public_uuid_unique(db):
    public_id = uuid4()
    db.execute(insert(clients).values(public_id=public_id, name="Тест", phone="0"))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(clients).values(public_id=public_id, name="Тест", phone="0"))


def test_outbox_cycle_relationship(db):
    event = db.execute(insert(domain_events).values(
        operation_id=uuid4(), event_type="test", aggregate_type="test", aggregate_id=1,
        payload={}, schema_version=1
    ).returning(domain_events.c.id)).scalar_one()
    job = db.execute(insert(notification_outbox).values(
        event_id=event, recipient_telegram_id=1, notification_type="test", payload={},
        status="pending", attempt_count=0, cycle_attempt_count=0, cycle_number=1, max_attempts=5
    ).returning(notification_outbox.c.id)).scalar_one()
    cycle = db.execute(insert(notification_outbox_cycles).values(
        outbox_id=job, cycle_number=1, max_attempts=5
    ).returning(notification_outbox_cycles.c.id)).scalar_one()
    db.execute(insert(notification_attempts).values(outbox_id=job, cycle_id=cycle, result="sent"))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(notification_outbox).values(
                event_id=event, recipient_telegram_id=1, notification_type="test", payload={},
                status="pending", attempt_count=0, cycle_attempt_count=0, cycle_number=1,
                max_attempts=5))
