"""SQLAlchemy 2.0 async engine and session factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared declarative base for all 9 Reverie ORM tables."""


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

    async def dispose(self) -> None:
        await self.engine.dispose()
