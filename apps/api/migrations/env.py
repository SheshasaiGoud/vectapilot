"""Alembic migration environment.

The database URL is the owner's, from `MigrationSettings` (`VECTAPILOT_MIGRATION_DATABASE_URL`),
never from alembic.ini, so no credentials are ever written to a committed file. It is not the API's
URL: the API logs in as `vectapilot_app`, which owns nothing and cannot change the schema
(ADR 0009).

The database's deployment marker (M10 PR 5, zara's review S5) is checked online before any
step: a database marked for another environment than `VECTAPILOT_ENVIRONMENT` is refused, an
unmarked one is accepted (a first deploy upgrades before provisioning marks it), and a marked
one is never downgraded (`db_provision.migration_guard`). Offline (`--sql`) touches no database.

Outside local, test and ci the owner's URL must say `ssl=verify-full` (M10 PR 6, `db.require_tls`).
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from vectapilot_api.config import MigrationSettings
from vectapilot_api.db import require_tls
from vectapilot_api.db_provision import migration_guard

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# No ORM models yet. From M2, the models' metadata goes here so that
# `alembic revision --autogenerate` can draft migrations from model changes.
target_metadata = None


def database_url() -> str:
    # Passed to SQLAlchemy, never logged.
    return str(MigrationSettings().migration_database_url.get_secret_value())


def environment() -> str:
    return MigrationSettings().environment


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (`alembic upgrade head --sql`), e.g. for review."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    guard = migration_guard(connection, environment())
    context.configure(
        connection=connection, target_metadata=target_metadata, on_version_apply=guard
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    url = database_url()
    # M10 PR 6 (D15 (a'), ananya m6): outside local, test and ci the owner's URL must say
    # ssl=verify-full, checked before any connection (`db.InsecureTransport`, fixed text).
    require_tls(url, environment())
    engine = create_async_engine(url, poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
