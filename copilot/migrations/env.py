"""Alembic environment. The application passes an open connection; no alembic.ini is needed."""

from alembic import context

from copilot import models  # noqa: F401 -- register tables on Base.metadata
from copilot.db import Base

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
