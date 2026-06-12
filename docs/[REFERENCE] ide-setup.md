# IDE Database Configuration

Most SQL-related lint warnings (ColumnElement[bool] vs bool, etc.) are false positives caused by the IDE not knowing the actual database schema. Configuring a live database connection fixes this.

## PyCharm Professional (Recommended)

1. View → Tool Windows → Database
2. `+` → Data Source → PostgreSQL
3. Credentials:
   - Host: `localhost`
   - Port: `5432`
   - User: `lifespan`
   - Password: `lifespan`
   - Database: `lifespan`
4. Test Connection → OK
5. Right-click the schema → "Assign to project"

Now `model.user_id == user_id` resolves to `ColumnElement[bool]` — SQL type warnings disappear.

## VS Code / Pyright

Pyright doesn't support DB introspection. Options:
- Switch to PyCharm Professional
- Use mypy with SQLAlchemy plugin
- Suppress: set `reportArgumentType = false` in `pyrightconfig.json`

## PyCharm Community

No Database tool window. Upgrade to Professional or accept false positives (harmless at runtime).
