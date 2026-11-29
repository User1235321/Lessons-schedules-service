import sqlalchemy as sa
from alembic import op

revision = "c6fd791ab2c8"
down_revision = "493d28e671cf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "object_deletion_queue",
        sa.Column("object_key", sa.Text(), primary_key=True),
        sa.Column(
            "ready_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_object_deletion_ready", "object_deletion_queue", ["ready_at", "object_key"])


def downgrade() -> None:
    op.drop_table("object_deletion_queue")
