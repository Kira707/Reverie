"""Run migrations with Reverie's configured async database driver."""

import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from backend.core.config import get_settings
from backend.core.database import DatabaseManager, lock_schema
from backend.models import Base

database_url = context.config.attributes.get("database_url") or get_settings().database_url


def run_migrations(connection: Connection) -> None:
    lock_schema(connection)
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    db = DatabaseManager.from_url(database_url)
    try:
        async with db.engine.begin() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await db.dispose()


if context.is_offline_mode():
    context.configure(url=database_url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
