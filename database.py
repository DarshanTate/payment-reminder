"""Small parameterized SQL adapter for PostgreSQL and local SQLite."""
import os
import sqlite3
import threading
import hashlib
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DB = os.getenv('DATABASE_URL') or os.getenv('REMINDER_DB', 'reminders.db')
SCHEMA = 'public'
_pools = {}
_pool_lock = threading.Lock()

def postgres():
    return DB.startswith(('postgres://','postgresql://'))

class Connection:
    def __init__(self, raw, pg):
        self.raw, self.pg = raw, pg
    def execute(self, sql, params=()):
        if self.pg:
            ignore = 'INSERT OR IGNORE INTO' in sql
            sql = sql.replace('INSERT OR IGNORE INTO','INSERT INTO').replace('?', '%s')
            if ignore:
                sql += ' ON CONFLICT DO NOTHING'
        return self.raw.execute(sql, params)
    def executescript(self, sql):
        for statement in sql.split(';'):
            if statement.strip():
                self.execute(statement)
    def lock(self, name):
        if self.pg:
            key = int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], 'big', signed=True)
            self.raw.execute('SELECT pg_advisory_xact_lock(%s)', (key,))

@contextmanager
def transaction():
    if postgres():
        with _pool_lock:
            if (DB, SCHEMA) not in _pools:
                _pools[(DB, SCHEMA)] = ConnectionPool(DB, min_size=1, max_size=10, timeout=10, open=True,
                    kwargs={'row_factory':dict_row, 'connect_timeout':10, 'client_encoding':'utf8',
                            'options':f'-c statement_timeout=15000 -c lock_timeout=5000 -c search_path={SCHEMA}'})
            pool = _pools[(DB, SCHEMA)]
        with pool.connection() as raw:
            with raw.transaction():
                yield Connection(raw, True)
    else:
        raw = sqlite3.connect(DB, timeout=10, check_same_thread=False)
        raw.row_factory = sqlite3.Row
        raw.execute('PRAGMA foreign_keys=ON')
        raw.execute('BEGIN IMMEDIATE')
        try:
            yield Connection(raw, False)
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            raw.close()
