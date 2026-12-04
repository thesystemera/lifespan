from typing import AsyncGenerator
from sqlalchemy import text, inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base

from core.config import get_settings
from services import logger

settings = get_settings()

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    future=True,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_POOL_OVERFLOW,
    pool_pre_ping=True,
    pool_recycle=3600,
    pool_timeout=30,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)

async_session_maker = AsyncSessionLocal

Base = declarative_base()

def _inspect_schema(sync_conn) -> dict[str, tuple[set[str], set[str]]]:
    inspector = sa_inspect(sync_conn)
    schema = {}
    for table_name in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        indexes = {i["name"] for i in inspector.get_indexes(table_name)}
        indexes.update(u["name"] for u in inspector.get_unique_constraints(table_name) if u.get("name"))
        schema[table_name] = (cols, indexes)
    return schema

async def _run_migration_step(label: str, step) -> None:
    try:
        async with engine.begin() as conn:
            await step(conn)
        logger.info("Auto-migrate: %s", label)
    except SQLAlchemyError as e:
        logger.error("Auto-migrate failed: %s — %s", label, e)

async def auto_migrate() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        schema = await conn.run_sync(_inspect_schema)

    preparer = engine.dialect.identifier_preparer
    for table_name, table in Base.metadata.tables.items():
        if table_name not in schema:
            continue
        existing_cols, existing_indexes = schema[table_name]
        for col in table.columns:
            if col.name in existing_cols:
                continue
            col_type = col.type.compile(engine.dialect)
            nullable = "" if col.nullable else " NOT NULL"
            sql = f"ALTER TABLE {preparer.quote(table_name)} ADD COLUMN {preparer.quote(col.name)} {col_type}{nullable}"
            await _run_migration_step(sql, lambda conn, _sql=sql: conn.execute(text(_sql)))
        for index in table.indexes:
            if not index.name or index.name in existing_indexes:
                continue
            await _run_migration_step(
                f"CREATE INDEX {index.name} ON {table_name}",
                lambda conn, _index=index: conn.run_sync(lambda sync_conn: _index.create(sync_conn, checkfirst=True)),
            )

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()