"""Run migrations against the explicitly configured PatchPilot database."""

import os

from alembic import context

from patchpilot.intake_schema import metadata
from patchpilot.intake_store import database_engine


def run_migrations() -> None:
    if context.is_offline_mode():
        context.configure(dialect_name="postgresql", target_metadata=metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = database_engine(os.environ["DATABASE_URL"])
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
