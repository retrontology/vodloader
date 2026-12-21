"""
Database schema migrations.

Each model's CREATE TABLE statement describes the schema a new database
starts with. A change to a table that already exists somewhere (a new column,
an index, a data fix) goes here as a numbered migration, and the same change
is made to the CREATE TABLE statement so new databases start out current.

Migrations run in version order at startup, after the tables are created.
The ones already applied are recorded in the schema_migrations table and
never run again. If one fails, startup stops: nothing after it runs and it is
retried on the next start.

Writing a migration:
  * Append it to MIGRATIONS with the next version number. Never renumber,
    reorder or edit one that has shipped.
  * Make it safe to run against a database that already has the change.
    A new database gets the change from CREATE TABLE and then runs every
    migration, and MySQL/MariaDB cannot roll back a half-finished schema
    change, so a retried migration may find its work partly done. Helpers
    such as add_column_if_missing take care of this.
  * Add new columns at the end of the table and at the end of the model's
    __init__ arguments: rows are loaded by column position.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, List, Sequence

from vodloader.database import BaseDatabase, get_db

logger = logging.getLogger('vodloader.migrations')

TABLE = 'schema_migrations'


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[BaseDatabase, Any], Awaitable[None]]


async def column_exists(cursor: Any, table: str, column: str) -> bool:
    try:
        await cursor.execute(f'SELECT {column} FROM {table} LIMIT 0;')
        return True
    except Exception:
        return False


async def add_column_if_missing(cursor: Any, table: str, column: str, definition: str) -> None:
    """Add a column at the end of a table unless the table already has it."""
    if not await column_exists(cursor, table, column):
        await cursor.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition};')


async def _add_third_party_emotes(db: BaseDatabase, cursor: Any) -> None:
    await add_column_if_missing(cursor, 'twitch_message', 'third_party_emotes', 'VARCHAR(2048) DEFAULT NULL')


MIGRATIONS: List[Migration] = [
    Migration(1, 'add twitch_message.third_party_emotes', _add_third_party_emotes),
]


async def run_migrations(migrations: Sequence[Migration] = MIGRATIONS) -> List[int]:
    """Apply the migrations not yet recorded, in version order. Returns their versions."""
    ordered = sorted(migrations, key=lambda migration: migration.version)
    for earlier, later in zip(ordered, ordered[1:]):
        if earlier.version == later.version:
            raise ValueError(
                f'Two migrations share version {later.version}: "{earlier.name}" and "{later.name}"')

    db = await get_db()
    connection = await db.connect()
    cursor = await connection.cursor()
    applied: List[int] = []
    try:
        await cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS {TABLE} (
                version INT NOT NULL,
                name VARCHAR(255) NOT NULL,
                applied_at DATETIME NOT NULL,
                PRIMARY KEY (version)
            );
        """)
        await connection.commit()
        await cursor.execute(f'SELECT version FROM {TABLE};')
        done = {row[0] for row in await cursor.fetchall()}

        for migration in ordered:
            if migration.version in done:
                continue
            logger.info(f'Applying migration {migration.version}: {migration.name}')
            try:
                await migration.apply(db, cursor)
                await cursor.execute(
                    f'INSERT INTO {TABLE} (version, name, applied_at) VALUES ({db.char}, {db.char}, {db.char});',
                    (migration.version, migration.name,
                     datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')),
                )
                await connection.commit()
            except Exception:
                await connection.rollback()
                logger.error(f'Migration {migration.version} ({migration.name}) failed; stopping')
                raise
            applied.append(migration.version)
    finally:
        await cursor.close()
        closer = connection.close()
        if closer: await closer
    return applied
