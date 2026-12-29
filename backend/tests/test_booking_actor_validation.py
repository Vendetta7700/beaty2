
"""Unit tests for booking actor validation."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.services.bookings import (
    BookingError,
    Fingerprint,
    NewBooking,
    _validate_actor_identity,
    create_booking,
)
from app.services.lifecycle import Actor


class FakeResult:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def one_or_none(self):
        return self.row


class FakeSession:
    def __init__(self, row):
        self.row = row
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return FakeResult(self.row)


def test_client_with_matching_identity_is_accepted():
    session = FakeSession({"id": 11, "client_id": 7})
    actor = Actor(
        kind="client",
        client_id=7,
        telegram_identity_id=11,
    )

    _validate_actor_identity(
        session, actor, target_client_id=7
    )

    assert len(session.statements) == 1


def test_client_cannot_use_another_clients_identity():
    session = FakeSession({"id": 11, "client_id": 8})
    actor = Actor(
        kind="client",
        client_id=7,
        telegram_identity_id=11,
    )

    with pytest.raises(
        BookingError, match="Client identity mismatch"
    ):
        _validate_actor_identity(session, actor)


def test_client_cannot_act_on_another_clients_booking():
    session = FakeSession({"id": 11, "client_id": 7})
    actor = Actor(
        kind="client",
        client_id=7,
        telegram_identity_id=11,
    )

    with pytest.raises(BookingError, match="own booking"):
        _validate_actor_identity(
            session, actor, target_client_id=8
        )


def test_missing_telegram_identity_is_rejected():
    session = FakeSession(None)
    actor = Actor(
        kind="client",
        client_id=7,
        telegram_identity_id=11,
    )

    with pytest.raises(
        BookingError, match="Telegram identity not found"
    ):
        _validate_actor_identity(session, actor)


def test_admin_cannot_have_client_id():
    session = FakeSession({"id": 11, "client_id": None})
    actor = Actor(
        kind="admin",
        client_id=7,
        telegram_identity_id=11,
    )

    with pytest.raises(
        BookingError, match="Admin actor cannot carry"
    ):
        _validate_actor_identity(session, actor)


@pytest.mark.parametrize(
    "fingerprint",
    [
        Fingerprint(b"x" * 31, 1, 1),
        Fingerprint(b"x" * 33, 1, 1),
        Fingerprint("x" * 32, 1, 1),
        Fingerprint(b"x" * 32, 0, 1),
        Fingerprint(b"x" * 32, 1, 0),
    ],
)
def test_invalid_fingerprint_is_rejected_before_db_access(
    fingerprint, 
):
    request = NewBooking(
        client_id=7,
        service_id=3,
        starts_at=datetime(
            2099, 1, 1, 9, tzinfo=timezone.utc
        ),
        request_key=uuid4(),
    )

    actor = Actor(
        kind="client",
        client_id=7,
        telegram_identity_id=11,
    )

    with pytest.raises(
        BookingError, match="32-byte HMAC-SHA256"
    ):
        create_booking(None, request, actor, fingerprint)
