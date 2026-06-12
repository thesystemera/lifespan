from typing import AsyncGenerator
from sqlalchemy import text, inspect as sa_inspect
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

async def auto_migrate() -> None:

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

            def _inspect(sync_conn):
                inspector = sa_inspect(sync_conn)
                existing = {}
                for table_name in inspector.get_table_names():
                    cols = {c["name"] for c in inspector.get_columns(table_name)}
                    existing[table_name] = cols
                return existing

            existing_tables = await conn.run_sync(_inspect)

            for table_name, table in Base.metadata.tables.items():
                existing_cols = existing_tables.get(table_name, set())
                if not existing_cols:
                    continue
                for col in table.columns:
                    if col.name not in existing_cols:
                        col_type = col.type.compile(engine.dialect)
                        nullable = "" if col.nullable else " NOT NULL"
                        sql = f"ALTER TABLE {table_name} ADD COLUMN {col.name} {col_type}{nullable}"
                        logger.info("Auto-migrate: %s", sql)
                        await conn.execute(text(sql))
                        logger.info("Auto-migrate: added %s.%s", table_name, col.name)

    except (OSError, ValueError, RuntimeError) as e:
        logger.warning("Auto-migrate skipped: %s", e)

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()