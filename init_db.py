import asyncio
import os

import asyncpg

async def main():
    try:
        password = os.environ.get("POSTGRES_PASSWORD")
        if not password:
            print("Set POSTGRES_PASSWORD (the local database password) first")
            return
        conn = await asyncpg.connect(user="lifespan", password=password, host="localhost", port=5432, database="postgres")
    except (OSError, asyncpg.PostgresError) as e:
        print(f"DB init error: {e}")
        print("Make sure PostgreSQL is running on localhost:5432 with user 'lifespan' and POSTGRES_PASSWORD")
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
