"""Apply SQL migrations in order. Each file runs once, in its own transaction.

Usage: python -m ada_llm.migrate    (or: make migrate)
"""

import sys
from importlib import resources

import psycopg

from ada_llm.config import get_settings

LOCK_KEY = 0x414441  # any constant: serializes concurrent migrators


def pending(conn: psycopg.Connection) -> list[tuple[str, str]]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    files = sorted(
        (item.name, item.read_text(encoding="utf-8"))
        for item in resources.files("ada_llm.migrations").iterdir()
        if item.name.endswith(".sql")
    )
    return [(name, sql) for name, sql in files if name not in applied]


def migrate(database_url: str) -> list[str]:
    """Apply what is missing. Returns the names applied, empty when up to date."""
    done: list[str] = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        try:
            for name, sql in pending(conn):
                with conn.transaction():
                    conn.execute(sql)  # type: ignore[arg-type]
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (name,))
                done.append(name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
    return done


def main() -> int:
    applied = migrate(get_settings().database_url)
    print(f"Applied: {', '.join(applied)}" if applied else "Database is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
