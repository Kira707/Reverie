"""SQLAlchemy 2.0 async engine and session factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from sqlalchemy import Connection, event, inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared declarative base for Reverie ORM tables."""


def lock_schema(connection: Connection) -> None:
    """Serialize schema setup within the caller's transaction."""
    if connection.dialect.name == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(725417891)"))
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")


@dataclass(slots=True)
class DatabaseManager:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]

    @classmethod
    def from_url(cls, database_url: str, *, echo: bool = False) -> DatabaseManager:
        kwargs: dict[str, object] = {"echo": echo, "pool_pre_ping": True}
        if database_url.startswith("sqlite+aiosqlite"):
            # SQLite uses NullPool / StaticPool without PG pool_size arguments.
            kwargs.pop("pool_pre_ping", None)
        else:
            kwargs["pool_size"] = 10
            kwargs["max_overflow"] = 10

        engine = create_async_engine(database_url, **kwargs)

        if database_url.startswith("sqlite+aiosqlite"):
            # Enforce FK cascades in SQLite test runs so behavior matches PostgreSQL.
            @event.listens_for(engine.sync_engine, "connect")
            def _enable_sqlite_fk(dbapi_conn, _conn_record) -> None:
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        factory = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        return cls(engine=engine, session_factory=factory)

    async def session_scope(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as session:
            yield session

    async def init_schema(self) -> None:
        """Create missing tables for local/test startup. Use Alembic for upgrades."""
        from backend.models import Base as model_base

        def create_tables(connection: Connection) -> None:
            lock_schema(connection)
            if connection.dialect.name == "postgresql":
                connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            model_base.metadata.create_all(connection)

        async with self.engine.begin() as connection:
            await connection.run_sync(create_tables)

    async def schema_is_ready(self) -> bool:
        from backend.models import Base as model_base

        def schema_matches(connection: Connection) -> bool:
            connection.execute(text("SELECT 1"))
            tables = model_base.metadata.tables
            columns = inspect(connection).get_multi_columns(filter_names=list(tables))
            return all(
                set(table.columns.keys()) <= {
                    column["name"] for column in columns.get((None, name), ())
                }
                for name, table in tables.items()
            )

        async with self.engine.connect() as connection:
            return await connection.run_sync(schema_matches)

    async def dispose(self) -> None:
        await self.engine.dispose()
