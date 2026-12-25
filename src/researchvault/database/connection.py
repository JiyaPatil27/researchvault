#A connection represents an active interaction between your Python application and a SQLite database.
import sqlite3

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from researchvault.database.migrations import apply_migrations

PROJECT_ROOT = Path(__file__).resolve().parents[3] #access 3rd parent directory (src)
PARENT_DIRECTORY = Path(__file__).resolve().parents[0]

DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "research_vault.db"
SCHEMA_PATH = Path(__file__).with_name("schema.sql")

def get_connection(
        db_path : str | Path = DEFAULT_DB_PATH
) ->sqlite3.Connection:
    
    path = Path(db_path)
    #mkdir() creates the directory, not the database file. SQLite creates the database file when sqlite3.connect(path) runs if it doesn't already exist.
    path.parent.mkdir(parents = True, exist_ok= True)

    connection = sqlite3.connect(path)

    #configures your SQLite database connection to return query results as dictionary-like objects instead of plain Python tuples
    connection.row_factory = sqlite3.Row

    connection.execute("PRAGMA foreign_keys = ON") 
    #enables foreign-key enforcment for this connection

    return connection

@contextmanager
def connection_scope(
        db_path : str | Path,
        connection : sqlite3.Connection | None = None
) -> Iterator[sqlite3.Connection]:
    """Yield a connection for a repository operation.

    - No connection supplied: open one, commit on success, roll back on
      exception, and always close it.
    - Connection supplied: yield it untouched. The caller owns the connection
      and its transaction, so we never commit, roll back or close it.
    """
    if connection is not None:
        yield connection
        return

    owned = get_connection(db_path)
    try:
        with owned:
            yield owned
    finally:
        owned.close()

def initialize_database(
        db_path : str | Path = DEFAULT_DB_PATH,
        schema_path : str | Path = SCHEMA_PATH
) -> None:
    connection = get_connection(db_path)

    with open(schema_path, "r", encoding="utf-8") as file:
        schema_sql = file.read()

    try:
        # Upgrade databases created by an older schema first: schema.sql only
        # creates what is missing and cannot alter an existing table.
        apply_migrations(connection)
        connection.executescript(schema_sql)
    finally:
        connection.close()


