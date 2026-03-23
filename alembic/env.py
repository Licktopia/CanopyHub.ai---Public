"""
Alembic environment configuration.

Reads DATABASE_URL from shared.config.settings so that the same .env file
controls both the application and migrations — no duplication of the DSN.

Migrations run in "online" mode only (offline mode is not used in this project).
"""

import logging
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool, text

logger = logging.getLogger(__name__)

# Alembic Config object, providing access to values in alembic.ini.
config = context.config

# Wire Python logging to the alembic.ini [loggers] configuration.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _get_database_url() -> str:
    """Read DATABASE_URL from the application settings.

    Importing here (not at module level) keeps the alembic CLI working even
    when the full app stack isn't loaded — e.g. during CI without a running DB.
    """
    from shared.config import settings
    return settings.database_url


def run_migrations_online() -> None:
    """Run migrations against a live database connection.

    NullPool is used because Alembic migrations are short-lived — a connection
    pool would persist after the migration completes, leaking connections in
    contexts where the engine is created and discarded immediately (e.g. the
    FastAPI startup lifespan).
    """
    engine = create_engine(_get_database_url(), poolclass=pool.NullPool)

    with engine.connect() as connection:
        # DDL statements (ADD COLUMN, etc.) require ACCESS EXCLUSIVE, which is
        # blocked by any open transaction — even idle ones from connection pools
        # in running ECS tasks. Terminate idle-in-transaction connections before
        # migrating so DDL can proceed. Active queries finish naturally, and the
        # services reconnect automatically via their connection pools.
        terminated = connection.execute(text(
            "SELECT pg_terminate_backend(pid) "
            "FROM pg_stat_activity "
            "WHERE state = 'idle in transaction' "
            "AND pid != pg_backend_pid()"
        )).rowcount
        if terminated:
            logger.info("Terminated %d idle-in-transaction connection(s)", terminated)
        connection.commit()

        # Safety net: if an active query is still holding a lock, fail fast
        # instead of hanging indefinitely. 10s is enough for any in-flight
        # query to complete.
        connection.execute(text("SET lock_timeout = '10s'"))
        connection.commit()

        context.configure(
            connection=connection,
            target_metadata=None,  # Not using SQLAlchemy ORM models
        )
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
