
"""Add session-bound CSRF tokens."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0006_csrf_tokens"
down_revision = "0005_user_sessions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "csrf_tokens",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
        ),
        sa.Column(
            "session_id",
            sa.BigInteger(),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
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
        sa.CheckConstraint(
            "octet_length(token_hash) = 32",
            name="csrf_tokens_hash_length",
        ),
        sa.UniqueConstraint(
            "token_hash",
            name="csrf_tokens_token_hash_key",
        ),
    )

    op.create_index(
        "csrf_tokens_session_created_idx",
        "csrf_tokens",
        ["session_id", "created_at"],
    )


def downgrade():
    raise RuntimeError(
        "CSRF security history must not be removed automatically."
    )
