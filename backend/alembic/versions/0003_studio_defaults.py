"""Initialize studio settings and weekly schedule."""
from alembic import op

revision = "0003_studio_defaults"
down_revision = "0002_business"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        INSERT INTO studio_settings
          (id, name, description, city, country, timezone, language, currency,
           slot_minutes, buffer_minutes, cancellation_cutoff_minutes, contacts, notification_settings)
        VALUES (1, 'Marhabo Makeup', '', 'Душанбе', 'Таджикистан', 'Asia/Dushanbe',
                'ru', 'TJS', 30, 0, 1440, '{}'::jsonb, '{"max_attempts": 5}'::jsonb)
    """)
    op.execute("INSERT INTO schedule_revision (id, revision) VALUES (1, 0)")
    op.execute("""
        INSERT INTO weekly_schedule (weekday, is_open, start_time, end_time)
        SELECT d, d <= 6, CASE WHEN d <= 6 THEN time '09:00' END,
               CASE WHEN d <= 6 THEN time '18:00' END
        FROM generate_series(1, 7) AS d
    """)


def downgrade():
    raise RuntimeError("Studio settings may have been edited; automatic downgrade is disabled.")
