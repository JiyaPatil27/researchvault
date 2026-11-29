import sqlite3

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3] #access 3rd parent directory (src)

DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "research_vault.db"

def get_connection(
        db_path : str | Path = DEFAULT_DB_PATH
) ->sqlite3.Connection:
    
    path = Path(db_path)
    path.parent.mkdir(parents = True, exist_ok= True)

    connection = sqlite3.connect(path)

    #configures your SQLite database connection to return query results as dictionary-like objects instead of plain Python tuples
    connection.row_factory = sqlite3.Row

    connection.execute("PRAGMA foreign_keys = ON") 
    #enables foreign-key enforcment for this connection

    return connection

def initialize_database(
        db_path : str | Path = DEFAULT_DB_PATH
) -> None:
    connection = get_connection(db_path)

    try:
        connection.executescript(
        '''
        CREATE TABLE IF NOT EXISTS documents(
        id INTEGER PRIMARY KEY
        filename TEXT NOT NULL
        active_version_id TEXT NOT NULL
        created_at TEXT NOT NULL
        updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS document_versions(
        id INTEGER PRIMARY KEY
        document_id INTEGER NOT NULL UNIQUE
        file_path TEXT NOT NULL
        content_hash TEXT NOT NULL UNIQUE
        status TEXT NOT NULL
        processing_stage TEXT 
        error_message TEXT
        created_at TEXT NOT NULL
        updated_at TEXT NOT NULL

        FOREIGN KEY (document_id)
        REFRENCES documents(id)
        ON DELETE RESTRICT 

        );
        '''
        )
    finally:    
        connection.close()


