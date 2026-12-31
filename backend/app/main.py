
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
