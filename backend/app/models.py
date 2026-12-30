"""Business persistence model for one studio calendar."""
from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Computed, Date, DateTime,
    ForeignKey, ForeignKeyConstraint, Identity, Index, Integer, MetaData,
    Numeric, SmallInteger, String, Table, Text, Time, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import BYTEA, JSONB, UUID, ExcludeConstraint, TSTZRANGE
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy import func


class Base(DeclarativeBase):
    metadata = MetaData()


def pk():
    return Column("id", BigInteger, Identity(always=True), primary_key=True)


def fk(name, target, nullable=False, ondelete="RESTRICT", unique=False):
    return Column(name, BigInteger, ForeignKey(target, ondelete=ondelete),
                  nullable=nullable, unique=unique)


def moment(name, nullable=False):
    return Column(name, DateTime(timezone=True), nullable=nullable,
                  server_default=None if nullable else text("now()"))


def public_id():
    return Column("public_id", UUID(as_uuid=True), nullable=False,
                  unique=True, server_default=text("gen_random_uuid()"))


def table(name, *items):
    return Table(name, Base.metadata, *items)


studio_settings = table("studio_settings",
    Column("id", Integer, primary_key=True), CheckConstraint("id = 1"),
    Column("name", Text, nullable=False), Column("description", Text, nullable=False),
    Column("city", Text, nullable=False), Column("country", Text, nullable=False),
    Column("timezone", Text, nullable=False), Column("language", Text, nullable=False),
    Column("currency", String(3), nullable=False), CheckConstraint("currency = 'TJS'"),
    Column("slot_minutes", Integer, nullable=False), CheckConstraint("slot_minutes > 0"),
    Column("buffer_minutes", Integer, nullable=False), CheckConstraint("buffer_minutes >= 0"),
    Column("cancellation_cutoff_minutes", Integer, nullable=False),
    CheckConstraint("cancellation_cutoff_minutes >= 0"),
    Column("contacts", JSONB, nullable=False), Column("notification_settings", JSONB, nullable=False),
    moment("updated_at"),
)
schedule_revision = table("schedule_revision",
    Column("id", Integer, primary_key=True), CheckConstraint("id = 1"),
    Column("revision", BigInteger, nullable=False, server_default=text("0")),
)
services = table("services", pk(), public_id(),
    Column("name", Text, nullable=False), Column("description", Text, nullable=False),
    Column("image_url", Text), Column("price", Numeric(12, 2), nullable=False),
    Column("currency", String(3), nullable=False), CheckConstraint("currency = 'TJS'"),
    Column("duration_minutes", Integer, nullable=False),
    Column("active", Boolean, nullable=False), Column("archived_at", DateTime(timezone=True)),
    moment("created_at"), moment("updated_at"),
    CheckConstraint("price >= 0"), CheckConstraint("duration_minutes > 0"),
)
clients = table("clients", pk(), public_id(),
    Column("name", Text, nullable=False), Column("phone", Text, nullable=False),
    fk("merged_into_id", "clients.id", nullable=True),
    CheckConstraint("merged_into_id IS NULL OR merged_into_id <> id"),
    moment("created_at"), moment("updated_at"),
)
telegram_identities = table("telegram_identities", pk(),
    Column("telegram_user_id", BigInteger, nullable=False, unique=True),
    fk("client_id", "clients.id", nullable=True, unique=True),
    moment("created_at"), moment("updated_at"),
)

telegram_initdata_replays = table(
    "telegram_initdata_replays",
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("fingerprint", BYTEA, nullable=False),
    Column("key_version", SmallInteger, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    moment("created_at"),
    CheckConstraint("octet_length(fingerprint) = 32"),
    CheckConstraint("key_version > 0"),
    UniqueConstraint(
        "key_version",
        "fingerprint",
        name="telegram_initdata_replays_unique",
    ),
)

Index(
    "telegram_initdata_replays_expiry_idx",
    telegram_initdata_replays.c.expires_at,
)

sessions = table(
    "sessions",
    Column(
        "id",
        BigInteger,
        Identity(always=True),
        primary_key=True,
    ),
    Column(
        "telegram_identity_id",
        BigInteger,
        ForeignKey("telegram_identities.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("token_hash", BYTEA, nullable=False, unique=True),
    moment("created_at"),
    Column(
        "last_activity_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    ),
    Column(
        "idle_expires_at",
        DateTime(timezone=True),
        nullable=False,
    ),
    Column(
        "absolute_expires_at",
        DateTime(timezone=True),
        nullable=False,
    ),
    Column("revoked_at", DateTime(timezone=True)),
    CheckConstraint(
        "octet_length(token_hash) = 32",
        name="sessions_token_hash_length",
    ),
    CheckConstraint(
        "idle_expires_at > created_at",
        name="sessions_idle_expiry_after_creation",
    ),
    CheckConstraint(
        "absolute_expires_at > created_at",
        name="sessions_absolute_expiry_after_creation",
    ),
    CheckConstraint(
        "idle_expires_at <= absolute_expires_at",
        name="sessions_idle_before_absolute_expiry",
    ),
)

Index(
    "sessions_identity_active_idx",
    sessions.c.telegram_identity_id,
    sessions.c.revoked_at,
)

Index(
    "sessions_expiry_idx",
    sessions.c.idle_expires_at,
    sessions.c.absolute_expires_at,
    postgresql_where=text("revoked_at IS NULL"),
)

csrf_tokens = table(
    "csrf_tokens",
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column(
        "session_id",
        BigInteger,
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("token_hash", BYTEA, nullable=False, unique=True),
    moment("created_at"),
    CheckConstraint(
        "octet_length(token_hash) = 32",
        name="csrf_tokens_hash_length",
    ),
)

Index(
    "csrf_tokens_session_created_idx",
    csrf_tokens.c.session_id,
    csrf_tokens.c.created_at,
)

def hours_check():
    return CheckConstraint(
        "(is_open AND start_time IS NOT NULL AND end_time IS NOT NULL AND start_time < end_time)"
        " OR (NOT is_open AND start_time IS NULL AND end_time IS NULL)"
    )

weekly_schedule = table("weekly_schedule",
    Column("weekday", Integer, primary_key=True, autoincrement=False),
    CheckConstraint("weekday BETWEEN 1 AND 7"),
    Column("is_open", Boolean, nullable=False), Column("start_time", Time),
    Column("end_time", Time), hours_check(),
)
schedule_exceptions = table("schedule_exceptions", pk(),
    Column("local_date", Date, nullable=False, unique=True),
    Column("is_open", Boolean, nullable=False), Column("start_time", Time),
    Column("end_time", Time), Column("note", Text), hours_check(),
)
time_blocks = table("time_blocks", pk(),
    Column("starts_at", DateTime(timezone=True), nullable=False),
    Column("ends_at", DateTime(timezone=True), nullable=False), Column("reason", Text),
    CheckConstraint("ends_at > starts_at"),
    ExcludeConstraint((func.tstzrange(text("starts_at"), text("ends_at"), "[)"), "&&"),
                      name="time_blocks_no_overlap", using="gist"),
)

domain_events = table("domain_events", pk(),
    Column("operation_id", UUID(as_uuid=True), nullable=False),
    Column("event_type", Text, nullable=False), Column("aggregate_type", Text, nullable=False),
    Column("aggregate_id", BigInteger, nullable=False), moment("occurred_at"),
    Column("payload", JSONB, nullable=False), Column("schema_version", SmallInteger, nullable=False),
    Column("request_id", UUID(as_uuid=True)),
    UniqueConstraint("operation_id", "event_type", "aggregate_type", "aggregate_id",
                     name="domain_events_operation_unique"),
    CheckConstraint("schema_version > 0"),
)
bookings = table("bookings", pk(), public_id(),
    fk("client_id", "clients.id"), fk("service_id", "services.id"),
    Column("created_by_type", Text, nullable=False),
    fk("created_by_telegram_identity_id", "telegram_identities.id"),
    Column("client_name", Text, nullable=False), Column("phone", Text, nullable=False),
    Column("comment", Text), Column("service_name", Text, nullable=False),
    Column("price", Numeric(12, 2), nullable=False), Column("currency", String(3), nullable=False),
    Column("duration_minutes", Integer, nullable=False), Column("buffer_minutes", Integer, nullable=False),
    Column("starts_at", DateTime(timezone=True), nullable=False),
    Column("ends_at", DateTime(timezone=True), nullable=False),
    Column("occupied_until", DateTime(timezone=True), Computed(
        "((ends_at AT TIME ZONE 'UTC') + make_interval(mins => buffer_minutes)) AT TIME ZONE 'UTC'",
        persisted=True)),
    Column("status", Text, nullable=False), Column("request_key", UUID(as_uuid=True), nullable=False),
    Column("request_fingerprint", BYTEA), Column("fingerprint_key_version", SmallInteger),
    Column("fingerprint_format_version", SmallInteger), Column("limit_override_reason", Text),
    moment("created_at"), moment("updated_at"),
    CheckConstraint("created_by_type IN ('client','admin')"),
    CheckConstraint("status IN ('pending','confirmed','rejected','cancelled','completed','no_show')"),
    CheckConstraint("price >= 0 AND currency = 'TJS'"),
    CheckConstraint("duration_minutes > 0 AND buffer_minutes >= 0"),
    CheckConstraint("ends_at > starts_at"),
    UniqueConstraint("created_by_type", "created_by_telegram_identity_id", "request_key",
                     name="bookings_request_unique"),
    ExcludeConstraint((func.tstzrange(text("starts_at"), text("occupied_until"), "[)"), "&&"),
                      where=text("status IN ('pending','confirmed')"),
                      name="bookings_no_overlap", using="gist"),
)
Index("bookings_client_start_idx", bookings.c.client_id, bookings.c.starts_at)
Index("bookings_calendar_idx", bookings.c.starts_at, bookings.c.status)


def actor_columns():
    return [
        Column("actor_type", Text, nullable=False),
        fk("actor_client_id", "clients.id", nullable=True),
        fk("actor_telegram_identity_id", "telegram_identities.id", nullable=True),
        CheckConstraint(
            "(actor_type = 'client' AND actor_client_id IS NOT NULL AND actor_telegram_identity_id IS NOT NULL)"
            " OR (actor_type = 'admin' AND actor_client_id IS NULL AND actor_telegram_identity_id IS NOT NULL)"
            " OR (actor_type = 'system' AND actor_client_id IS NULL AND actor_telegram_identity_id IS NULL)"
        ),
    ]


booking_events = table("booking_events", pk(), fk("booking_id", "bookings.id"),
    fk("domain_event_id", "domain_events.id", unique=True),
    Column("previous_status", Text), Column("new_status", Text, nullable=False),
    *actor_columns(), Column("reason", Text), moment("created_at"),
)
Index("booking_events_history_idx", booking_events.c.booking_id, booking_events.c.created_at)
client_phone_history = table("client_phone_history", pk(), fk("client_id", "clients.id"),
    Column("old_phone", Text), Column("new_phone", Text, nullable=False),
    *actor_columns(), moment("changed_at"), Column("request_id", UUID(as_uuid=True)),
)
client_merge_events = table("client_merge_events", pk(),
    fk("source_client_id", "clients.id", unique=True), fk("target_client_id", "clients.id"),
    *actor_columns(), Column("reason", Text, nullable=False), moment("created_at"),
    CheckConstraint("source_client_id <> target_client_id"),
)
telegram_relink_history = table("telegram_relink_history", pk(),
    fk("identity_id", "telegram_identities.id"), fk("old_client_id", "clients.id", nullable=True),
    fk("new_client_id", "clients.id", nullable=True), *actor_columns(),
    Column("reason", Text), moment("created_at"),
)


def request_fields():
    return [
        fk("client_id", "clients.id"), Column("status", Text, nullable=False),
        moment("created_at"), Column("decided_at", DateTime(timezone=True)),
        fk("decided_by_telegram_identity_id", "telegram_identities.id", nullable=True),
        CheckConstraint("status IN ('pending','approved','rejected','cancelled')"),
    ]


telegram_link_requests = table("telegram_link_requests", pk(), *request_fields(),
    fk("identity_id", "telegram_identities.id"), Column("reason", Text),
)
phone_change_requests = table("phone_change_requests", pk(), *request_fields(),
    Column("proposed_phone", Text, nullable=False),
)
notification_outbox = table("notification_outbox", pk(), fk("event_id", "domain_events.id"),
    Column("recipient_telegram_id", BigInteger, nullable=False),
    Column("notification_type", Text, nullable=False), Column("payload", JSONB, nullable=False),
    Column("status", Text, nullable=False), Column("attempt_count", Integer, nullable=False),
    Column("cycle_attempt_count", Integer, nullable=False), Column("cycle_number", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("next_attempt_at", DateTime(timezone=True)),
    Column("lease_id", UUID(as_uuid=True)), Column("lease_until", DateTime(timezone=True)),
    Column("sent_at", DateTime(timezone=True)), Column("failed_at", DateTime(timezone=True)),
    Column("error_category", Text), Column("last_error_code", Text),
    moment("created_at"), moment("updated_at"),
    UniqueConstraint("event_id", "recipient_telegram_id", "notification_type"),
    CheckConstraint("status IN ('pending','processing','sent','failed')"),
    CheckConstraint("attempt_count >= 0 AND cycle_attempt_count >= 0 AND cycle_number > 0 AND max_attempts > 0"),
)
Index("outbox_ready_idx", notification_outbox.c.status, notification_outbox.c.next_attempt_at)
notification_outbox_cycles = table("notification_outbox_cycles", pk(),
    fk("outbox_id", "notification_outbox.id"), Column("cycle_number", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False), moment("started_at"),
    Column("ended_at", DateTime(timezone=True)),
    UniqueConstraint("outbox_id", "cycle_number"),
    UniqueConstraint("outbox_id", "id"),
    CheckConstraint("cycle_number > 0 AND max_attempts > 0"),
)
notification_attempts = table("notification_attempts", pk(),
    fk("outbox_id", "notification_outbox.id"), Column("cycle_id", BigInteger, nullable=False),
    ForeignKeyConstraint(["outbox_id", "cycle_id"],
                         ["notification_outbox_cycles.outbox_id", "notification_outbox_cycles.id"],
                         ondelete="RESTRICT"),
    moment("attempted_at"), Column("result", Text, nullable=False),
    Column("error_category", Text), Column("provider_message_id", Text),
)


class StudioSettings(Base):
    __table__ = studio_settings


class Service(Base):
    __table__ = services


class Client(Base):
    __table__ = clients


class TelegramIdentity(Base):
    __table__ = telegram_identities


class UserSession(Base):
    __table__ = sessions
    
class CsrfToken(Base):
    __table__ = csrf_tokens    

class Booking(Base):
    __table__ = bookings


class BookingEvent(Base):
    __table__ = booking_events


class DomainEvent(Base):
    __table__ = domain_events


class NotificationOutbox(Base):
    __table__ = notification_outbox


class NotificationOutboxCycle(Base):
    __table__ = notification_outbox_cycles


class NotificationAttempt(Base):
    __table__ = notification_attempts


class ScheduleRevision(Base):
    __table__ = schedule_revision


class TimeBlock(Base):
    __table__ = time_blocks


class WeeklySchedule(Base):
    __table__ = weekly_schedule


class ScheduleException(Base):
    __table__ = schedule_exceptions


class ClientPhoneHistory(Base):
    __table__ = client_phone_history


class ClientMergeEvent(Base):
    __table__ = client_merge_events


class TelegramRelinkHistory(Base):
    __table__ = telegram_relink_history


class TelegramLinkRequest(Base):
    __table__ = telegram_link_requests


class PhoneChangeRequest(Base):
    __table__ = phone_change_requests
