"""Alembic environment. Uses a connection passed in by app.gateway.db.migrate(), or builds
an engine from DATABASE_URL when run as `alembic upgrade head` from the backend folder."""
from alembic import context

from app.gateway.db import make_engine
from app.gateway.config import get_settings

config = context.config


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine(get_settings().database_url)
    with engine.begin() as conn:
        context.configure(connection=conn, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
