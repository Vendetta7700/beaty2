
"""Add Telegram initData replay protection."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0004_telegram_initdata_replays"
down_revision = "0003_studio_defaults"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "telegram_initdata_replays",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
        ),
        sa.Column("fingerprint", postgresql.BYTEA(), nullable=False),
        sa.Column("key_version", sa.SmallInteger(), nullable=False),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "octet_length(fingerprint) = 32",
            name="telegram_initdata_fingerprint_length",
        ),
        sa.CheckConstraint(
            "key_version > 0",
            name="telegram_initdata_key_version_positive",
        ),
        sa.UniqueConstraint(
            "key_version",
            "fingerprint",
            name="telegram_initdata_replays_unique",
        ),
    )

    op.create_index(
        "telegram_initdata_replays_expiry_idx",
        "telegram_initdata_replays",
        ["expires_at"],
    )


def downgrade():
    raise RuntimeError(
        "Security replay history must not be removed automatically."
    )
