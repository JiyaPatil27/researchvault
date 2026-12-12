from datetime import datetime
from pathlib import Path
import sqlite3
import uuid

from researchvault.database.connection import connection_scope
from researchvault.models.document import Document
from researchvault.models.exceptions import DocumentNotFoundError


class DocumentRepository:

    # Every public method accepts an optional `connection`. When supplied, the
    # repository reuses it and never commits, rolls back or closes it: the
    # caller owns the connection and its transaction. When omitted, the method
    # opens its own connection, commits on success and closes it.

    def __init__(self, db_path: str | Path):
        self.db_path = db_path

#core Document CRUD operations :


    #insert a logical document
    def create_document(
        self,
        document: Document,
        *,
        connection: sqlite3.Connection | None = None
    ) -> Document:

        with connection_scope(self.db_path, connection) as conn:
            conn.execute(
                """
                INSERT INTO documents (
                    id,
                    filename,
                    active_version_id,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    str(document.id),
                    document.filename,
                    (
                        str(document.active_version_id)
                        if document.active_version_id is not None
                        else None
                    ),
                    document.created_at.isoformat(),
                    document.updated_at.isoformat()
                )
            )
            return document

    # When no record is found, .fetchone() returns None, not an empty sequence. Calling len(row) when row is None will raise a TypeError: object of type 'NoneType' has no len(). Use if row is None: instead.

    def get_document_by_id(
        self,
        document_id : uuid.UUID,
        *,
        connection: sqlite3.Connection | None = None
    ) -> Document | None :

        with connection_scope(self.db_path, connection) as conn:
            query = """
                SELECT id, filename, active_version_id, created_at, updated_at
                FROM documents
                WHERE id = ?
            """
            row = conn.execute(
                query,(str(document_id),)
            ).fetchone()

            # if len(row) == 0 : return None (wrong)
            if row is None :
                return None

            return self._row_to_document(row)


    # deserialize SQLite's str values into uuid.UUID and datetime objects in repository layer before instantiating Document
    def _row_to_document(self, row: sqlite3.Row) -> Document:
        return Document(
            id=uuid.UUID(row["id"]),
            filename=row["filename"],
            active_version_id=(
                uuid.UUID(row["active_version_id"])
                if row["active_version_id"] is not None
                else None
            ),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_all_documents(
        self,
        *,
        connection: sqlite3.Connection | None = None
    ) -> list[Document]:
        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute("SELECT * FROM documents")
            return [self._row_to_document(row) for row in cursor.fetchall()]


    def update_document(
        self,
        document: Document,
        *,
        connection: sqlite3.Connection | None = None
    ) -> Document:

        with connection_scope(self.db_path, connection) as conn:
            updateQuery = '''
                UPDATE documents
                SET filename = ?,
                updated_at = ?
                WHERE id = ?
            '''

            cursor = conn.execute(
                updateQuery,
                (   document.filename,
                    document.updated_at.isoformat(), #To serialize a Python datetime object for SQL, call .isoformat() to convert it into an ISO 8601 string (YYYY-MM-DDTHH:MM:SS+00:00)
                    str(document.id)
                )
            )

            if cursor.rowcount == 0 :
                raise DocumentNotFoundError(document.id)

            return document


    def delete_document(
        self,
        document_id: uuid.UUID | str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> None:

        with connection_scope(self.db_path, connection) as conn:
            doc_id_str = str(document_id)

            conn.execute(
                """
                UPDATE documents
                SET active_version_id = NULL
                WHERE id = ?
                """,
                (doc_id_str,)
            )

            cursor = conn.execute(
                """
                DELETE FROM documents
                WHERE id = ?
                """,
                (doc_id_str,)
            )

            if cursor.rowcount == 0:
                raise DocumentNotFoundError(document_id)

#core Document CRUD operations end here
