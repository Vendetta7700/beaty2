
@pytest.fixture
def replay_engine():
    url = os.getenv("TEST_DATABASE_URL")

    if not url:
        pytest.skip("PostgreSQL test database is not configured")

    engine = create_engine(url)

    with engine.begin() as connection:
        telegram_initdata_replays.create(
            connection,
            checkfirst=True,
        )
        connection.execute(telegram_initdata_replays.delete())

    yield engine

    with engine.begin() as connection:
        connection.execute(telegram_initdata_replays.delete())

    engine.dispose()
