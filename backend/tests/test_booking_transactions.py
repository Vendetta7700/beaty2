
"""Business transaction tests against a disposable PostgreSQL database."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from threading import Barrier
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, delete, insert, select
from sqlalchemy.orm import Session

from app.models import (
    bookings,
    booking_events,
    clients,
    domain_events,
    notification_outbox,
    notification_outbox_cycles,
    services,
    telegram_identities,
)
from app.services.bookings import (
    BookingConflict,
    BookingError,
    ExistingRequest,
    Fingerprint,
    NewBooking,
    change_status,
    create_booking,
)
from app.services.lifecycle import Actor


@pytest.fixture
def studio_data():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable PostgreSQL database")

    engine = create_engine(url)

    with engine.begin() as conn:
        client = conn.execute(
            insert(clients)
            .values(name="Тест", phone="000")
            .returning(clients.c.id)
        ).scalar_one()

        identity = conn.execute(
            insert(telegram_identities)
            .values(
                telegram_user_id=uuid4().int % (2**62),
                client_id=client,
            )
            .returning(telegram_identities.c.id)
        ).scalar_one()

        service = conn.execute(
            insert(services)
            .values(
                name="Тест",
                description="",
                price=Decimal("123.45"),
                currency="TJS",
                duration_minutes=90,
                active=True,
            )
            .returning(services.c.id)
        ).scalar_one()

    try:
        yield engine, client, identity, service
    finally:
        with engine.begin() as conn:
            ids = list(
                conn.execute(
                    select(bookings.c.id).where(
                        bookings.c.service_id == service
                    )
                ).scalars()
            )

            events = list(
                conn.execute(
                    select(domain_events.c.id).where(
                        domain_events.c.aggregate_type == "booking",
                        domain_events.c.aggregate_id.in_(ids),
                    )
                ).scalars()
            )

            jobs = list(
                conn.execute(
                    select(notification_outbox.c.id).where(
                        notification_outbox.c.event_id.in_(events)
                    )
                ).scalars()
            )

            conn.execute(
                delete(notification_outbox_cycles).where(
                    notification_outbox_cycles.c.outbox_id.in_(jobs)
                )
            )
            conn.execute(
                delete(notification_outbox).where(
                    notification_outbox.c.id.in_(jobs)
                )
            )
            conn.execute(
                delete(booking_events).where(
                    booking_events.c.booking_id.in_(ids)
                )
            )
            conn.execute(
                delete(domain_events).where(domain_events.c.id.in_(events))
            )
            conn.execute(
                delete(bookings).where(bookings.c.id.in_(ids))
            )
            conn.execute(
                delete(telegram_identities).where(
                    telegram_identities.c.id == identity
                )
            )
            conn.execute(
                delete(clients).where(clients.c.id == client)
            )
            conn.execute(
                delete(services).where(services.c.id == service)
            )

        engine.dispose()


def inputs(studio_data):
    engine, client, identity, service = studio_data

    day = date(2199, 1, 1)
    day += timedelta(days=(1 - day.isoweekday()) % 7)

    start = datetime.combine(
        day,
        time(9),
        ZoneInfo("Asia/Dushanbe"),
    ).astimezone(timezone.utc)

    actor = Actor("client", client, identity)
    request = NewBooking(client, service, start, uuid4())

    return engine, actor, request


def test_create_and_status_transaction(studio_data):
    engine, actor, request = inputs(studio_data)
    fingerprint = Fingerprint(b"t" * 32, 1, 1)

    with Session(engine) as session:
        booking_id = create_booking(
            session, request, actor, fingerprint
        )

    with Session(engine) as session:
        row = session.execute(
            select(bookings).where(bookings.c.id == booking_id)
        ).mappings().one()

        assert row["status"] == "pending"
        assert row["price"] == Decimal("123.45")
        assert row["ends_at"] == (
            request.starts_at + timedelta(minutes=90)
        )
        assert row["occupied_until"] == (
            row["ends_at"] + timedelta(minutes=row["buffer_minutes"])
        )

        session.rollback()

        with pytest.raises(ExistingRequest) as existing:
            create_booking(session, request, actor, fingerprint)

        assert existing.value.booking_id == booking_id

    admin = Actor("admin", None, actor.telegram_identity_id)

    with Session(engine) as session:
        change_status(session, booking_id, "confirmed", admin)

    with Session(engine) as session:
        with pytest.raises(
            BookingError, match="Visit has not ended"
        ):
            change_status(
                session,
                booking_id,
                "no_show",
                admin,
                now=request.starts_at,
            )


def test_concurrent_same_key(studio_data):
    engine, actor, request = inputs(studio_data)
    barrier = Barrier(2)
    fingerprint = Fingerprint(b"t" * 32, 1, 1)

    def submit():
        with Session(engine) as session:
            barrier.wait(timeout=10)

            try:
                booking_id = create_booking(
                    session, request, actor, fingerprint
                )
                return "created", booking_id
            except ExistingRequest as exc:
                return "existing", exc.booking_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))

    assert {kind for kind, _ in results} == {"created", "existing"}
    assert results[0][1] == results[1][1]


def test_concurrent_same_interval(studio_data):
    engine, actor, request = inputs(studio_data)
    barrier = Barrier(2)
    fingerprint = Fingerprint(b"t" * 32, 1, 1)

    def submit():
        with Session(engine) as session:
            barrier.wait(timeout=10)

            try:
                create_booking(
                    session,
                    NewBooking(
                        request.client_id,
                        request.service_id,
                        request.starts_at,
                        uuid4(),
                    ),
                    actor,
                    fingerprint,
                )
                return "created"
            except BookingConflict:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))

    assert sorted(results) == ["conflict", "created"]


def test_event_failure_rolls_back_everything(studio_data, monkeypatch):
    from app.services import bookings as booking_service

    engine, actor, request = inputs(studio_data)
    fingerprint = Fingerprint(b"t" * 32, 1, 1)

    original = booking_service.record_booking_event

    def fail_after_event(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(
        booking_service,
        "record_booking_event",
        fail_after_event,
    )

    with Session(engine) as session:
        with pytest.raises(RuntimeError, match="simulated failure"):
            create_booking(
                session, request, actor, fingerprint
            )

    with Session(engine) as session:
        assert session.execute(
            select(bookings.c.id).where(
                bookings.c.client_id == request.client_id
            )
        ).all() == []

        assert session.execute(
            select(booking_events.c.id).where(
                booking_events.c.actor_client_id == request.client_id
            )
        ).all() == []


def test_cutoff_and_completed_state(studio_data):
    engine, actor, request = inputs(studio_data)
    admin = Actor("admin", None, actor.telegram_identity_id)
    fingerprint = Fingerprint(b"t" * 32, 1, 1)

    with Session(engine) as session:
        booking_id = create_booking(
            session, request, actor, fingerprint
        )

    with Session(engine) as session:
        change_status(session, booking_id, "confirmed", admin)

    with Session(engine) as session:
        with pytest.raises(
            BookingError,
            match="Cancellation cutoff has passed",
        ):
            change_status(
                session,
                booking_id,
                "cancelled",
                actor,
                now=request.starts_at - timedelta(hours=1),
            )

    with Session(engine) as session:
        change_status(
            session,
            booking_id,
            "completed",
            admin,
            now=request.starts_at + timedelta(minutes=90),
        )

    with Session(engine) as session:
        assert session.execute(
            select(bookings.c.status).where(
                bookings.c.id == booking_id
            )
        ).scalar_one() == "completed"


def test_past_booking_and_active_limit(studio_data):
    engine, actor, request = inputs(studio_data)
    fingerprint = Fingerprint(b"t" * 32, 1, 1)

    with Session(engine) as session:
        with pytest.raises(BookingConflict):
            create_booking(
                session,
                request,
                actor,
                fingerprint,
                now=request.starts_at + timedelta(minutes=1),
            )

    for week in range(3):
        item = NewBooking(
            request.client_id,
            request.service_id,
            request.starts_at + timedelta(weeks=week),
            uuid4(),
        )

        with Session(engine) as session:
            create_booking(session, item, actor, fingerprint)

    with Session(engine) as session:
        with pytest.raises(BookingConflict, match="limit"):
            create_booking(
                session,
                NewBooking(
                    request.client_id,
                    request.service_id,
                    request.starts_at + timedelta(weeks=3),
                    uuid4(),
                ),
                actor,
                fingerprint,
            )
