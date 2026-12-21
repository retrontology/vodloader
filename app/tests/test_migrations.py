import asyncio
import sqlite3

import pytest

from vodloader import config
from vodloader.migrations import MIGRATIONS, Migration, add_column_if_missing, run_migrations
from vodloader.models import Message, initialize_models

OLD_MESSAGE_TABLE = """
    CREATE TABLE twitch_message (
        id VARCHAR(36) NOT NULL UNIQUE,
        content VARCHAR(500) DEFAULT NULL,
        channel INT UNSIGNED NOT NULL,
        display_name VARCHAR(25) NOT NULL,
        badge_info VARCHAR(256) DEFAULT NULL,
        badges VARCHAR(256) DEFAULT NULL,
        color VARCHAR(7) DEFAULT NULL,
        emotes VARCHAR(256) DEFAULT NULL,
        first_message BOOL NOT NULL DEFAULT 0,
        flags VARCHAR(256) DEFAULT NULL,
        moderator BOOL NOT NULL DEFAULT 0,
        returning_chatter BOOL NOT NULL DEFAULT 0,
        subscriber BOOL NOT NULL DEFAULT 0,
        timestamp DATETIME NOT NULL,
        turbo BOOL NOT NULL DEFAULT 0,
        user_id INT UNSIGNED NOT NULL,
        user_type VARCHAR(256) DEFAULT NULL,
        PRIMARY KEY (id)
    );
"""


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / 'db.sqlite'
    monkeypatch.setattr(config, 'DB_PATH', str(path))
    return path


def query(db_path, sql):
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def columns(db_path, table):
    return [row[1] for row in query(db_path, f'PRAGMA table_info({table})')]


def make_table(db_path, sql='CREATE TABLE thing (id INT)'):
    connection = sqlite3.connect(db_path)
    connection.execute(sql)
    connection.commit()
    connection.close()


def recording(log, version, name='step', fail=False):
    async def apply(db, cursor):
        if fail:
            raise RuntimeError('boom')
        log.append(version)
    return Migration(version, name, apply)


def test_migrations_run_in_version_order_and_are_recorded(db_path):
    log = []
    applied = asyncio.run(run_migrations([recording(log, 2, 'second'), recording(log, 1, 'first')]))
    assert applied == [1, 2]
    assert log == [1, 2]
    assert query(db_path, 'SELECT version, name FROM schema_migrations ORDER BY version') == [
        (1, 'first'), (2, 'second')]


def test_a_migration_runs_only_once(db_path):
    log = []
    asyncio.run(run_migrations([recording(log, 1)]))
    applied = asyncio.run(run_migrations([recording(log, 1), recording(log, 2)]))
    assert applied == [2]
    assert log == [1, 2]


def test_a_failed_migration_stops_startup_and_is_retried_next_time(db_path):
    log = []
    with pytest.raises(RuntimeError, match='boom'):
        asyncio.run(run_migrations([recording(log, 1), recording(log, 2, fail=True), recording(log, 3)]))
    assert log == [1]                                # 3 never ran after 2 failed
    assert query(db_path, 'SELECT version FROM schema_migrations') == [(1,)]

    applied = asyncio.run(run_migrations([recording(log, 1), recording(log, 2), recording(log, 3)]))
    assert applied == [2, 3]


def test_duplicate_versions_are_rejected(db_path):
    with pytest.raises(ValueError, match='version 1'):
        asyncio.run(run_migrations([recording([], 1), recording([], 1)]))


def test_add_column_if_missing_adds_once(db_path):
    make_table(db_path)
    step = Migration(1, 'add note', lambda db, cursor: add_column_if_missing(cursor, 'thing', 'note', 'VARCHAR(10) DEFAULT NULL'))
    again = Migration(2, 'add note again', step.apply)
    asyncio.run(run_migrations([step, again]))       # second one finds it already there
    assert columns(db_path, 'thing') == ['id', 'note']


def test_shipped_migrations_have_unique_increasing_versions():
    versions = [migration.version for migration in MIGRATIONS]
    assert versions == sorted(set(versions))


def test_startup_brings_an_old_database_up_to_date_and_keeps_its_rows(db_path):
    make_table(db_path, OLD_MESSAGE_TABLE)
    connection = sqlite3.connect(db_path)
    connection.execute(
        "INSERT INTO twitch_message (id, content, channel, display_name, emotes, timestamp, user_id) "
        "VALUES ('old', 'Kappa', 42, 'someone', '25:0-4', '2026-01-01 00:00:00', 7)")
    connection.commit()
    connection.close()

    async def run():
        await initialize_models()
        await initialize_models()                    # a second startup changes nothing
        return await Message.get(id='old')
    old = asyncio.run(run())

    assert columns(db_path, 'twitch_message')[-1] == 'third_party_emotes'
    assert old.emotes == '25:0-4' and old.third_party_emotes is None
    assert len(query(db_path, 'SELECT version FROM schema_migrations')) == len(MIGRATIONS)


def test_startup_on_a_new_database_records_every_migration(db_path):
    asyncio.run(initialize_models())
    assert columns(db_path, 'twitch_message').count('third_party_emotes') == 1
    assert [row[0] for row in query(db_path, 'SELECT version FROM schema_migrations ORDER BY version')] == [
        migration.version for migration in MIGRATIONS]
