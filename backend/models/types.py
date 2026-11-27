"""Cross-dialect SQLAlchemy column types (PostgreSQL 16 + pgvector native, SQLite test variant)."""

from __future__ import annotations

import uuid
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, BigInteger, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID as PG_UUID
from sqlalchemy.types import CHAR, TypeDecorator


class GUID(TypeDecorator[uuid.UUID]):
    """Native PostgreSQL UUID; CHAR(36) under SQLite for offline tests."""

    impl = CHAR(36)
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PG_UUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return value if dialect.name == "postgresql" else str(value)
        parsed = uuid.UUID(str(value))
        return parsed if dialect.name == "postgresql" else str(parsed)

    def process_result_value(self, value: Any, dialect: Any) -> uuid.UUID | None:
        if value is None or isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


# Native PG JSONB / SQLite JSON
JSONBType = JSON().with_variant(JSONB(), "postgresql")

# Native PG BIGSERIAL / SQLite INTEGER PRIMARY KEY AUTOINCREMENT
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")

# Native PG pgvector(1536) / SQLite JSON fallback for offline unit tests
Vector1536Type = JSON().with_variant(Vector(1536), "postgresql")

# Native PG tsvector / SQLite Text fallback
TSVectorType = Text().with_variant(TSVECTOR(), "postgresql")
