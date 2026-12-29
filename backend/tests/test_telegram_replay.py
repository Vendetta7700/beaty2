from datetime import datetime, timedelta, timezone
import os

import pytest
from sqlalchemy import create_engine

@pytest.fixture
def replay_engine():
    url = os.getenv("TEST_DATABASE_URL")

    if not url:
        pytest.skip("PostgreSQL test database is not configured")

    engine = create_engine(url)

    # The CI workflow applies Alembic migrations first.
    # This fixture only cleans test data, never drops schema.
    with engine.begin() as connection:
        connection.execute(telegram_initdata_replays.delete())

    yield engine

    engine.dispose()
