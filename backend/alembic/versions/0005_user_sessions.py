
"""Add secure Telegram-linked user sessions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0005_user_sessions"
down_revision = "0004_telegram_initdata_replays"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sessions",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
        ),
        sa.Column(
            "telegram_identity_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "telegram_identities.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "token_hash",
            postgresql.BYTEA(),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "idle_expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "absolute_expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32",
            name="sessions_token_hash_length",
        ),
        sa.CheckConstraint(
            "idle_expires_at > created_at",
            name="sessions_idle_expiry_after_creation",
        ),
        sa.CheckConstraint(
            "absolute_expires_at > created_at",
            name="sessions_absolute_expiry_after_creation",
        ),
        sa.CheckConstraint(
            "idle_expires_at <= absolute_expires_at",
            name="sessions_idle_before_absolute_expiry",
        ),
        sa.UniqueConstraint(
            "token_hash",
            name="sessions_token_hash_key",
        ),
    )

    op.create_index(
        "sessions_identity_active_idx",
        "sessions",
        ["telegram_identity_id", "revoked_at"],
    )

    op.create_index(
        "sessions_expiry_idx",
        "sessions",
        ["idle_expires_at", "absolute_expires_at"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade():
    raise RuntimeError(
        "Session security history must not be removed automatically."
    )
