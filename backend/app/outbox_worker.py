
"""Background worker that delivers Telegram notifications from PostgreSQL."""
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, insert, select, update

from app.config import get_settings
from app.database import get_session_factory
from app.models import (
    bookings,
    notification_attempts,
    notification_outbox,
    notification_outbox_cycles,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("outbox_worker")

POLL_INTERVAL = 3
LEASE_SECONDS = 90
HTTP_TIMEOUT = 15
LOCAL_TZ = ZoneInfo("Asia/Dushanbe")

STATUS_RU = {
    "pending": "Ожидает подтверждения",
    "confirmed": "Подтверждена",
    "rejected": "Отклонена",
    "cancelled": "Отменена",
    "completed": "Завершена",
    "no_show": "Клиент не пришёл",
}


class DeliveryError(Exception):
    def __init__(self, message: str, category: str, code: str):
        super().__init__(message)
        self.category = category
        self.code = code


def send_telegram(token: str, chat_id: int, message: str) -> str:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({
        "chat_id": chat_id,
        "text": message,
    }).encode("utf-8")

    request = Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=HTTP_TIMEOUT) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            result = json.loads(exc.read().decode("utf-8"))
            code = str(result.get("error_code", exc.code))
        except Exception:
            code = str(exc.code)
        raise DeliveryError("Telegram HTTP error", "http", code) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise DeliveryError(
            "Telegram connection error",
            "network",
            type(exc).__name__,
        ) from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise DeliveryError(
            "Invalid Telegram response",
            "response",
            "INVALID_RESPONSE",
        ) from exc

    if not result.get("ok"):
        code = str(result.get("error_code", "UNKNOWN"))
        raise DeliveryError(
            "Telegram rejected the message",
            "telegram",
            code,
        )

    message_id = result.get("result", {}).get("message_id")
    if message_id is None:
        raise DeliveryError(
            "Telegram response has no message ID",
            "response",
            "NO_MESSAGE_ID",
        )

    return str(message_id)


def claim_one(session_factory):
    """Claim one message and commit its lease before network I/O."""
    now = datetime.now(timezone.utc)
    lease_id = uuid4()

    with session_factory() as session:
        with session.begin():
            item = session.execute(
                select(notification_outbox)
                .where(
                    or_(
                        and_(
                            notification_outbox.c.status == "pending",
                            or_(
                                notification_outbox.c.next_attempt_at.is_(None),
                                notification_outbox.c.next_attempt_at <= now,
                            ),
                        ),
                        and_(
                            notification_outbox.c.status == "processing",
                            notification_outbox.c.lease_until <= now,
                        ),
                    )
                )
                .order_by(notification_outbox.c.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            ).mappings().one_or_none()

            if item is None:
                return None

            session.execute(
                update(notification_outbox)
                .where(notification_outbox.c.id == item["id"])
                .values(
                    status="processing",
                    lease_id=lease_id,
                    lease_until=now + timedelta(seconds=LEASE_SECONDS),
                    updated_at=now,
                )
            )

            return {
                "id": item["id"],
                "event_id": item["event_id"],
                "recipient_telegram_id": item["recipient_telegram_id"],
                "notification_type": item["notification_type"],
                "payload": item["payload"],
                "cycle_number": item["cycle_number"],
                "cycle_attempt_count": item["cycle_attempt_count"],
                "attempt_count": item["attempt_count"],
                "max_attempts": item["max_attempts"],
                "lease_id": lease_id,
            }


def build_message(session_factory, item) -> str:
    booking_id = item["payload"]["booking_id"]

    with session_factory() as session:
        booking = session.execute(
            select(bookings).where(bookings.c.id == booking_id)
        ).mappings().one_or_none()

    if booking is None:
        raise DeliveryError(
            "Booking not found",
            "data",
            "BOOKING_NOT_FOUND",
        )

    local_start = booking["starts_at"].astimezone(LOCAL_TZ)
    local_end = booking["ends_at"].astimezone(LOCAL_TZ)

    date_text = local_start.strftime("%d.%m.%Y")
    time_text = (
        f"{local_start.strftime('%H:%M')}–"
        f"{local_end.strftime('%H:%M')}"
    )

    if item["notification_type"] == "admin.booking_created":
        lines = [
            "✨ Новая заявка на запись!",
            "",
            f"Клиент: {booking['client_name']}",
            f"Телефон: {booking['phone']}",
            f"Услуга: {booking['service_name']}",
            f"Стоимость: {booking['price']} {booking['currency']}",
            f"Дата: {date_text}",
            f"Время: {time_text}",
            "Статус: Ожидает подтверждения",
        ]
        if booking["comment"]:
            lines.extend(["", f"Комментарий: {booking['comment']}"])
        return "\n".join(lines)

    if item["notification_type"] == "booking.status_changed":
        status = item["payload"].get("status", "")
        status_text = STATUS_RU.get(status, status)

        return (
            f"Обновление вашей записи\n\n"
            f"Услуга: {booking['service_name']}\n"
            f"Дата: {date_text}\n"
            f"Время: {time_text}\n"
            f"Статус: {status_text}"
        )

    raise DeliveryError(
        "Unknown notification type",
        "data",
        "UNKNOWN_NOTIFICATION_TYPE",
    )


def settle_success(session_factory, item, message_id: str) -> None:
    now = datetime.now(timezone.utc)

    with session_factory() as session:
        with session.begin():
            result = session.execute(
                update(notification_outbox)
                .where(
                    notification_outbox.c.id == item["id"],
                    notification_outbox.c.status == "processing",
                    notification_outbox.c.lease_id == item["lease_id"],
                )
                .values(
                    status="sent",
                    attempt_count=notification_outbox.c.attempt_count + 1,
                    cycle_attempt_count=(
                        notification_outbox.c.cycle_attempt_count + 1
                    ),
                    sent_at=now,
                    lease_id=None,
                    lease_until=None,
                    next_attempt_at=None,
                    updated_at=now,
                )
                .returning(notification_outbox.c.id)
            ).scalar_one_or_none()

            if result is None:
                logger.warning("Lease lost for notification %s", item["id"])
                return

            cycle_id = session.execute(
                select(notification_outbox_cycles.c.id).where(
                    notification_outbox_cycles.c.outbox_id == item["id"],
                    notification_outbox_cycles.c.cycle_number
                    == item["cycle_number"],
                )
            ).scalar_one()

            session.execute(insert(notification_attempts).values(
                outbox_id=item["id"],
                cycle_id=cycle_id,
                result="success",
                provider_message_id=message_id,
            ))


def settle_failure(session_factory, item, error: DeliveryError) -> None:
    now = datetime.now(timezone.utc)
    next_cycle_attempt = item["cycle_attempt_count"] + 1
    next_total_attempt = item["attempt_count"] + 1
    exhausted = next_cycle_attempt >= item["max_attempts"]

    # Exponential retry delay: 10, 20, 40, 80... up to 1 hour.
    delay_seconds = min(10 * (2 ** (next_cycle_attempt - 1)), 3600)

    with session_factory() as session:
        with session.begin():
            result = session.execute(
                update(notification_outbox)
                .where(
                    notification_outbox.c.id == item["id"],
                    notification_outbox.c.status == "processing",
                    notification_outbox.c.lease_id == item["lease_id"],
                )
                .values(
                    status="failed" if exhausted else "pending",
                    attempt_count=next_total_attempt,
                    cycle_attempt_count=next_cycle_attempt,
                    next_attempt_at=(
                        None if exhausted
                        else now + timedelta(seconds=delay_seconds)
                    ),
                    failed_at=now if exhausted else None,
                    error_category=error.category,
                    last_error_code=error.code[:200],
                    lease_id=None,
                    lease_until=None,
                    updated_at=now,
                )
                .returning(notification_outbox.c.id)
            ).scalar_one_or_none()

            if result is None:
                logger.warning("Lease lost for notification %s", item["id"])
                return

            cycle_id = session.execute(
                select(notification_outbox_cycles.c.id).where(
                    notification_outbox_cycles.c.outbox_id == item["id"],
                    notification_outbox_cycles.c.cycle_number
                    == item["cycle_number"],
                )
            ).scalar_one()

            session.execute(insert(notification_attempts).values(
                outbox_id=item["id"],
                cycle_id=cycle_id,
                result="failure",
                error_category=error.category,
            ))

            if exhausted:
                session.execute(
                    update(notification_outbox_cycles)
                    .where(notification_outbox_cycles.c.id == cycle_id)
                    .values(ended_at=now)
                )


def process_one(session_factory, token: str) -> bool:
    item = claim_one(session_factory)
    if item is None:
        return False

    try:
        message = build_message(session_factory, item)
        message_id = send_telegram(
            token,
            item["recipient_telegram_id"],
            message,
        )
        settle_success(session_factory, item, message_id)
        logger.info("Notification %s sent", item["id"])
    except DeliveryError as exc:
        settle_failure(session_factory, item, exc)
        logger.warning(
            "Notification %s failed: %s",
            item["id"],
            exc.code,
        )
    except Exception:
        logger.exception("Unexpected notification error: %s", item["id"])
        settle_failure(
            session_factory,
            item,
            DeliveryError("Unexpected worker error", "internal", "INTERNAL"),
        )

    return True



def main():
    settings = get_settings()

    token = (
        settings.bot_token.get_secret_value()
        if settings.bot_token is not None
        else ""
    )

    if not token.strip():
        raise RuntimeError(
            "BOT_TOKEN is missing or empty. "
            "Configure it in the environment before starting the worker."
        )

    session_factory = get_session_factory()

    logger.info("Telegram notification worker started")

    while True:
        try:
            processed = process_one(session_factory, token)
            if not processed:
                time.sleep(POLL_INTERVAL)
        except Exception:
            logger.exception("Worker iteration failed")
            time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()

