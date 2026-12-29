import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.database import check_database
from app.logging_setup import configure_logging

configure_logging()
logger = logging.getLogger("beauty_booking")
app = FastAPI(title="Beauty Booking")


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request, exc):
    logger.error("Database operation failed")
    return JSONResponse(status_code=503, content={
        "code": "database_unavailable", "message": "Database unavailable"
    })


@app.get("/api/health")
def health():
    try:
        check_database()
    except SQLAlchemyError:
        logger.warning("Database health check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ok", "database": "ok"}
