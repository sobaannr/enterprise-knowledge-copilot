"""Generalised incidents, supersession metadata, individual users and a binary embedding cache.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("superseded_by", sa.String(100)))
    with op.batch_alter_table("incidents") as batch:
        batch.add_column(sa.Column("category", sa.String(40), nullable=False, server_default="general"))
    with op.batch_alter_table("impacts") as batch:
        batch.add_column(sa.Column("impact_summary", sa.String(300)))
        batch.create_index("ix_impacts_incident_id", ["incident_id"])
    op.execute(
        "UPDATE impacts SET impact_summary = CAST(failed_logins AS VARCHAR(20)) || ' failed logins' "
        "WHERE impact_summary IS NULL"
    )
    with op.batch_alter_table("proposals") as batch:
        batch.create_index("ix_proposals_run_id", ["run_id"])
    with op.batch_alter_table("operation_metrics") as batch:
        batch.create_index("ix_operation_metrics_created_at", ["created_at"])
    # The embedding cache is derived data: recreate it with compact float32 vectors and a task column.
    op.drop_table("embedding_cache")
    op.create_table(
        "embedding_cache",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("dimensions", sa.Integer, nullable=False),
        sa.Column("task", sa.String(40), nullable=False),
        sa.Column("vector", sa.LargeBinary, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("role", sa.String(30), nullable=False),
        sa.Column("token_sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("disabled", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant", "name", name="uq_user_name"),
    )


def downgrade():
    op.drop_table("users")
    op.drop_table("embedding_cache")
    op.create_table(
        "embedding_cache",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("dimensions", sa.Integer, nullable=False),
        sa.Column("vector", sa.JSON, nullable=False),
    )
    with op.batch_alter_table("operation_metrics") as batch:
        batch.drop_index("ix_operation_metrics_created_at")
    with op.batch_alter_table("proposals") as batch:
        batch.drop_index("ix_proposals_run_id")
    with op.batch_alter_table("impacts") as batch:
        batch.drop_index("ix_impacts_incident_id")
        batch.drop_column("impact_summary")
    with op.batch_alter_table("incidents") as batch:
        batch.drop_column("category")
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("superseded_by")
