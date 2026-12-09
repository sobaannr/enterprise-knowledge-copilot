"""Baseline: the schema that create_all produced before migrations were introduced.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def ts(name):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def upgrade():
    op.create_table(
        "documents",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("visibility", sa.String(30), nullable=False),
    )
    op.create_table(
        "embedding_cache",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("dimensions", sa.Integer, nullable=False),
        sa.Column("vector", sa.JSON, nullable=False),
    )
    op.create_table(
        "document_access",
        sa.Column("document_id", sa.String(100), sa.ForeignKey("documents.id"), primary_key=True),
        sa.Column("allowed_roles", sa.JSON, nullable=False),
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("actor", sa.String(100), nullable=False),
        ts("created_at"),
    )
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column(
            "conversation_id", sa.String(100), sa.ForeignKey("conversations.id"), nullable=False, index=True
        ),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("incident_id", sa.String(100)),
        sa.Column("run_id", sa.String(100)),
        ts("created_at"),
    )
    op.create_table(
        "operation_metrics",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("operation", sa.String(80), nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        ts("created_at"),
    )
    op.create_table(
        "customers",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("account_manager", sa.String(200)),
    )
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("customer_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("tier", sa.String(40), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
    )
    op.create_table(
        "orders",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("customer_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("description", sa.String(300), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
    )
    op.create_table(
        "incidents",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("title", sa.String(300), nullable=False),
        ts("started_at"),
        ts("ended_at"),
        sa.Column("report_id", sa.String(100), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("workaround_id", sa.String(100), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("policy_id", sa.String(100), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("workaround_approved", sa.Boolean, nullable=False),
    )
    op.create_table(
        "impacts",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("incident_id", sa.String(100), sa.ForeignKey("incidents.id"), nullable=False),
        sa.Column("customer_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("evidence_id", sa.String(100), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("certainty", sa.String(30), nullable=False),
        sa.Column("failed_logins", sa.Integer, nullable=False),
        sa.UniqueConstraint("incident_id", "customer_id"),
    )
    op.create_table(
        "runs",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("result", sa.JSON, nullable=False),
        ts("created_at"),
    )
    op.create_table(
        "proposals",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("run_id", sa.String(100), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("incident_id", sa.String(100), sa.ForeignKey("incidents.id"), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("evidence_digest", sa.String(64), nullable=False),
        ts("expires_at"),
        sa.Column("approved_by", sa.String(100)),
    )
    op.create_table(
        "tickets",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("incident_id", sa.String(100), sa.ForeignKey("incidents.id"), nullable=False),
        sa.Column("customer_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("proposal_id", sa.String(100), sa.ForeignKey("proposals.id"), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("assigned_to", sa.String(200), nullable=False),
        ts("created_at"),
        sa.UniqueConstraint("tenant", "incident_id", "customer_id", name="uq_followup"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("tenant", sa.String(80), nullable=False, index=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(80), nullable=False),
        sa.Column("target_id", sa.String(100), nullable=False),
        sa.Column("details", sa.JSON, nullable=False),
        ts("created_at"),
    )


def downgrade():
    for table in [
        "audit_events",
        "tickets",
        "proposals",
        "runs",
        "impacts",
        "incidents",
        "orders",
        "subscriptions",
        "customers",
        "operation_metrics",
        "conversation_turns",
        "conversations",
        "document_access",
        "embedding_cache",
        "documents",
    ]:
        op.drop_table(table)
