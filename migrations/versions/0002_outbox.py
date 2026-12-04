"""Durable invalidation events for the SIS-4 profile."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE outbox_events (
            id uuid PRIMARY KEY, kind text NOT NULL, parent_id uuid NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz
        )
    """)
    op.execute("""
        CREATE INDEX ix_outbox_pending ON outbox_events(created_at, id)
        WHERE published_at IS NULL
    """)


def downgrade():
    op.drop_table("outbox_events")
