import asyncio
import asyncpg

async def main():
    try:
        conn = await asyncpg.connect("postgresql://lifespan:lifespan_dev@localhost:5432/postgres")
    except (OSError, asyncpg.PostgresError) as e:
        print(f"DB init error: {e}")
        print("Make sure PostgreSQL is running on localhost:5432 with user 'lifespan' / pass 'lifespan_dev'")
        return
    try:
        await conn.execute("CREATE DATABASE lifespan")
        print("Database 'lifespan' created.")
    except asyncpg.DuplicateDatabaseError:
        print("Database 'lifespan' already exists.")
    except asyncpg.PostgresError as e:
        print(f"DB init error: {e}")
    finally:
        await conn.close()

if __name__ == "__main__":
    asyncio.run(main())
