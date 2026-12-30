"""PostgreSQL connection adapter for the repository's parameterized SQL.

Local development uses sqlite3. This adapter only normalizes parameter markers
and result rows; schema migrations and SQL statements remain explicit.
"""

import sqlite3


class Row(dict):
    def __getitem__(self, key):
        return (
            list(self.values())[key]
            if isinstance(key, int)
            else super().__getitem__(key)
        )

    def __iter__(self):
        return iter(self.values())


def row_factory(cursor):
    names = [column.name for column in cursor.description] if cursor.description else []
    return lambda values: Row(zip(names, values))


class PostgresConnection:
    def __init__(self, url):
        import psycopg

        try:
            self.connection = psycopg.connect(
                url, connect_timeout=10, prepare_threshold=None, row_factory=row_factory
            )
            # Stay in this transaction so transaction poolers retain the setting.
            self.connection.execute("SET LOCAL TIME ZONE 'UTC'")
        except psycopg.Error as error:
            if hasattr(self, "connection"):
                self.connection.close()
            raise sqlite3.DatabaseError("Database connection failed") from error

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        try:
            if kind:
                self.connection.rollback()
            else:
                self.connection.commit()
        finally:
            self.connection.close()

    def execute(self, sql, params=()):
        import psycopg

        try:
            if sql.strip() in {"BEGIN IMMEDIATE", "BEGIN"}:
                # SET LOCAL already opened the transaction.
                return self.connection.cursor()
            return self.connection.execute(sql.replace("?", "%s"), params)
        except psycopg.IntegrityError as error:
            raise sqlite3.IntegrityError("Database constraint failed") from error
        except psycopg.Error as error:
            raise sqlite3.DatabaseError("Database operation failed") from error

    def executescript(self, sql):
        # Migration files contain plain DDL, not user input or procedural SQL.
        for statement in sql.split(";"):
            if statement.strip():
                self.execute(statement)

    def commit(self):
        self.connection.commit()
