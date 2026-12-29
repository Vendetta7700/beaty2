from functools import lru_cache

from sqlalchemy import create_engine

from app.config import get_settings


@lru_cache
def get_engine():
    return create_engine(get_settings().database_url, pool_pre_ping=True)


def check_database() -> None:
    with get_engine().connect() as connection:
        connection.exec_driver_sql("SELECT 1")
