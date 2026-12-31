
import logging
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy import select
from app.models import services
from datetime import date
from uuid import UUID
import hashlib
import hmac
import json

from datetime import datetime, timezone
from sqlalchemy import insert, select, update

from app.database import get_session_factory
from app.models import bookings, clients, services, telegram_identities

from app.services.bookings import (
    BookingConflict,
    BookingError,
    ExistingRequest,
    Fingerprint,
    NewBooking,
    create_booking,
)
from app.services.lifecycle import Actor

from app.services.availability import (
    CalendarError,
    available_slots,
)

from app.config import get_settings
from app.database import check_database, get_db
from app.logging_setup import configure_logging
from app.services.csrf import (
    CsrfError,
    issue_csrf_token,
    validate_csrf_token,
)
from app.services.sessions import (
    SessionError,
    revoke_session,
    validate_session,
)
from app.services.telegram_login import (
    TelegramLoginError,
    authenticate_telegram_user,
)


configure_logging()
logger = logging.getLogger("beauty_booking")

app = FastAPI(title="Beauty Booking")

SESSION_COOKIE = "__Host-bb_session"
SESSION_MAX_AGE = 12 * 60 * 60


class TelegramLoginRequest(BaseModel):
    init_data: str = Field(min_length=1, max_length=16384)

class ProfileCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=5, max_length=32)


class BookingCreateRequest(BaseModel):
    service_id: UUID
    starts_at: datetime
    request_key: UUID
    comment: str | None = Field(default=None, max_length=1000)

def require_allowed_origin(request: Request) -> None:
    settings = get_settings()
    expected = settings.app_origin

    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Application origin is not configured",
        )

    parsed = urlsplit(expected)

    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(
            status_code=503,
            detail="Invalid application origin configuration",
        )

    if request.headers.get("origin") != expected:
        raise HTTPException(
            status_code=403,
            detail="Origin is not allowed",
        )


def get_current_session(
    request: Request,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(SESSION_COOKIE)

    if not token:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    try:
        return validate_session(db, token)
    except SessionError:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired session",
        )


def require_csrf(
    request: Request,
    session=Depends(get_current_session),
    db: Session = Depends(get_db),
    csrf_header: str | None = Header(
        default=None,
        alias="X-CSRF-Token",
    ),
):
    require_allowed_origin(request)

    if not csrf_header:
        raise HTTPException(
            status_code=403,
            detail="CSRF token is required",
        )

    try:
        valid = validate_csrf_token(
            db,
            session.session_id,
            csrf_header,
        )
    except CsrfError:
        valid = False

    if not valid:
        raise HTTPException(
            status_code=403,
            detail="Invalid CSRF token",
        )

    return session


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request, exc):
    logger.error("Database operation failed")
    return JSONResponse(
        status_code=503,
        content={
            "code": "database_unavailable",
            "message": "Database unavailable",
        },
    )


@app.get("/api/health")
def health():
    try:
        check_database()
    except SQLAlchemyError:
        logger.warning("Database health check failed")
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable"},
        )

    return {"status": "ok", "database": "ok"}

@app.get("/api/services")
def list_services(
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(
            services.c.public_id,
            services.c.name,
            services.c.description,
            services.c.image_url,
            services.c.price,
            services.c.currency,
            services.c.duration_minutes,
        )
        .where(
            services.c.active.is_(True),
            services.c.archived_at.is_(None),
        )
        .order_by(services.c.name)
    ).mappings().all()

    return [
        {
            "id": str(row["public_id"]),
            "name": row["name"],
            "description": row["description"],
            "image_url": row["image_url"],
            "price": format(row["price"], "f"),
            "currency": row["currency"],
            "duration_minutes": row["duration_minutes"],
        }
        for row in rows
    ]
@app.get("/api/availability")
def get_availability(
    service_id: UUID,
    day: date,
    db: Session = Depends(get_db),
):
    service = db.execute(
        select(services.c.id).where(
            services.c.public_id == service_id,
            services.c.active.is_(True),
            services.c.archived_at.is_(None),
        )
    ).scalar_one_or_none()

    if service is None:
        raise HTTPException(
            status_code=404,
            detail="Service not found",
        )

    try:
        slots = available_slots(
            db,
            service,
            day,
        )
    except CalendarError:
        raise HTTPException(
            status_code=400,
            detail="Unable to calculate availability",
        )

    return {
        "date": day.isoformat(),
        "slots": [
            {
                "starts_at": slot.starts_at.isoformat(),
                "ends_at": slot.ends_at.isoformat(),
            }
            for slot in slots
        ],
    }

@app.post("/api/auth/telegram")
def telegram_login(
    payload: TelegramLoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    require_allowed_origin(request)

    settings = get_settings()

    if settings.bot_token is None:
        raise HTTPException(
            status_code=503,
            detail="Telegram authentication is not configured",
        )

    try:
        keys = settings.get_initdata_fingerprint_keys()

        result = authenticate_telegram_user(
            db,
            payload.init_data,
            settings.bot_token.get_secret_value(),
            keys,
        )
    except TelegramLoginError:
        raise HTTPException(
            status_code=401,
            detail="Telegram authentication failed",
        )
    except ValueError:
        raise HTTPException(
            status_code=503,
            detail="Authentication configuration is invalid",
        )

    response.set_cookie(
        key=SESSION_COOKIE,
        value=result.session.token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )

    return {
        "authenticated": True,
    }

@app.post("/api/auth/csrf")
def get_csrf_token(
    request: Request,
    response: Response,
    session=Depends(get_current_session),
    db: Session = Depends(get_db),
):
    require_allowed_origin(request)

    try:
        token = issue_csrf_token(
            db,
            session.session_id,
        )
    except CsrfError:
        raise HTTPException(
            status_code=401,
            detail="Session is no longer valid",
        )

    response.headers["Cache-Control"] = "no-store"

    return {
        "csrf_token": token,
    }


@app.get("/api/auth/me")
def current_user(
    session=Depends(get_current_session),
):
    return {
        "authenticated": True,
        "telegram_identity_id": session.telegram_identity_id,
    }

@app.post("/api/auth/logout")
def logout(
    response: Response,
    session=Depends(require_csrf),
    db: Session = Depends(get_db),
):
    revoke_session(
        db,
        session.session_id,
        session.telegram_identity_id,
    )

    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )

    return {
        "authenticated": False,
    }

@app.get("/api/profile")
def get_profile(
    session=Depends(get_current_session),
):
    with get_session_factory()() as db:
        profile = db.execute(
            select(
                clients.c.public_id,
                clients.c.name,
                clients.c.phone,
            )
            .select_from(
                clients.join(
                    telegram_identities,
                    clients.c.id == telegram_identities.c.client_id,
                )
            )
            .where(
                telegram_identities.c.id == session.telegram_identity_id,
                clients.c.merged_into_id.is_(None),
            )
        ).mappings().one_or_none()

    if profile is None:
        return {"profile": None}

    return {
        "profile": {
            "id": str(profile["public_id"]),
            "name": profile["name"],
            "phone": profile["phone"],
        }
    }


@app.post("/api/profile", status_code=201)
def create_profile(
    payload: ProfileCreateRequest,
    session=Depends(require_csrf),
):
    name = payload.name.strip()
    phone = payload.phone.strip()

    if not name or not phone:
        raise HTTPException(
            status_code=422,
            detail="Name and phone are required",
        )

    with get_session_factory().begin() as db:
        identity = db.execute(
            select(telegram_identities)
            .where(
                telegram_identities.c.id == session.telegram_identity_id
            )
            .with_for_update()
        ).mappings().one_or_none()

        if identity is None:
            raise HTTPException(status_code=401, detail="Identity not found")

        if identity["client_id"] is not None:
            raise HTTPException(status_code=409, detail="Profile already exists")

        profile = db.execute(
            insert(clients)
            .values(name=name, phone=phone)
            .returning(
                clients.c.public_id,
                clients.c.id,
                clients.c.name,
                clients.c.phone,
            )
        ).mappings().one()

        db.execute(
            update(telegram_identities)
            .where(telegram_identities.c.id == session.telegram_identity_id)
            .values(client_id=profile["id"])
        )

    return {
        "id": str(profile["public_id"]),
        "name": profile["name"],
        "phone": profile["phone"],
    }

@app.post("/api/bookings", status_code=201)
def create_client_booking(
    payload: BookingCreateRequest,
    session=Depends(require_csrf),
):
    if payload.starts_at.utcoffset() is None:
        raise HTTPException(
            status_code=422,
            detail="Timezone-aware start time is required",
        )

    comment = payload.comment.strip() if payload.comment else None
    comment = comment or None

    settings = get_settings()

    try:
        key = settings.get_booking_fingerprint_key()
    except ValueError:
        raise HTTPException(
            status_code=503,
            detail="Booking fingerprint key is not configured",
        )

    # Получаем внутренние идентификаторы.
    with get_session_factory()() as db:
        identity = db.execute(
            select(
                telegram_identities.c.id,
                telegram_identities.c.client_id,
            ).where(
                telegram_identities.c.id == session.telegram_identity_id
            )
        ).mappings().one_or_none()

        if identity is None:
            raise HTTPException(status_code=401, detail="Identity not found")

        if identity["client_id"] is None:
            raise HTTPException(
                status_code=409,
                detail="Create your profile first",
            )

        service_id = db.execute(
            select(services.c.id).where(
                services.c.public_id == payload.service_id,
                services.c.active.is_(True),
                services.c.archived_at.is_(None),
            )
        ).scalar_one_or_none()

    if service_id is None:
        raise HTTPException(status_code=404, detail="Service not found")

    client_id = identity["client_id"]

    canonical = json.dumps(
        {
            "identity_id": session.telegram_identity_id,
            "client_id": client_id,
            "request_key": str(payload.request_key),
            "service_id": str(payload.service_id),
            "starts_at": payload.starts_at.astimezone(
                timezone.utc
            ).isoformat(),
            "comment": comment,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")

    fingerprint = Fingerprint(
        value=hmac.new(key, canonical, hashlib.sha256).digest(),
        key_version=1,
        format_version=1,
    )

    actor = Actor(
        kind="client",
        client_id=client_id,
        telegram_identity_id=session.telegram_identity_id,
    )

    request = NewBooking(
        client_id=client_id,
        service_id=service_id,
        starts_at=payload.starts_at,
        request_key=payload.request_key,
        comment=comment,
    )

    factory = get_session_factory()

    try:
        # create_booking самостоятельно управляет транзакцией.
        with factory() as db:
            booking_id = create_booking(
                db,
                request,
                actor,
                fingerprint,
            )

            created = db.execute(
                select(
                    bookings.c.public_id,
                    bookings.c.status,
                ).where(bookings.c.id == booking_id)
            ).mappings().one()

            return {
                "id": str(created["public_id"]),
                "status": created["status"],
                "already_created": False,
            }

    except ExistingRequest as exc:
        # Повторный запрос: проверяем, что содержимое действительно совпадает.
        with factory() as db:
            existing = db.execute(
                select(
                    bookings.c.public_id,
                    bookings.c.status,
                    bookings.c.request_fingerprint,
                    bookings.c.fingerprint_key_version,
                    bookings.c.fingerprint_format_version,
                ).where(bookings.c.id == exc.booking_id)
            ).mappings().one_or_none()

        if (
            existing is None
            or existing["request_fingerprint"] is None
            or existing["fingerprint_key_version"] != fingerprint.key_version
            or existing["fingerprint_format_version"] != fingerprint.format_version
            or not hmac.compare_digest(
                bytes(existing["request_fingerprint"]),
                fingerprint.value,
            )
        ):
            raise HTTPException(
                status_code=409,
                detail="Request key has already been used",
            )

        return {
            "id": str(existing["public_id"]),
            "status": existing["status"],
            "already_created": True,
        }

    except BookingConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    except BookingError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
