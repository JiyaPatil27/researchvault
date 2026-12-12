
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

from researchvault.database.connection import connection_scope
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import DocumentVersionNotFoundError


class DocumentVersionRepository:

    # Every public method accepts an optional `connection`. When supplied, the
    # repository reuses it and never commits, rolls back or closes it: the
    # caller owns the connection and its transaction. When omitted, the method
    # opens its own connection, commits on success and closes it.

    def __init__(self, db_path: str | Path):
        self.db_path = db_path

    def _row_to_version(self, row: sqlite3.Row) -> DocumentVersion:
        return DocumentVersion(
            id = uuid.UUID(row["id"]),
            document_id = uuid.UUID(row["document_id"]),
            content_id = uuid.UUID(row["content_id"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            superseded_at=(
                datetime.fromisoformat(row["superseded_at"])
                if row["superseded_at"] is not None
                else None
            )
        )

    def create_version(
        self,
        version : DocumentVersion,
        *,
        connection: sqlite3.Connection | None = None
    ) -> DocumentVersion :
        with connection_scope(self.db_path, connection) as conn:
            query = '''
                        INSERT INTO document_versions(
                            id,
                            document_id,
                            content_id,
                            created_at,
                            superseded_at
                        )
                        VALUES(?, ?, ?, ?, ?)
                    '''
            conn.execute(
                query,
                (
                    str(version.id),
                    str(version.document_id),
                    str(version.content_id),
                    version.created_at.isoformat(),
                    (
                        version.superseded_at.isoformat()
                        if version.superseded_at is not None
                        else None
                    )
                )
            )
            return version

    def get_version_by_id(
        self,
        document_version : uuid.UUID | str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> DocumentVersion | None :
        with connection_scope(self.db_path, connection) as conn:
            query = '''
                    SELECT
                    id,
                    document_id,
                    content_id,
                    created_at,
                    superseded_at
                    FROM document_versions
                    WHERE id = ?
                    '''
            row = conn.execute(query, (str(document_version),)).fetchone()

            if row is None :
                return None

            return self._row_to_version(row)

    def get_versions_by_document_id(
        self,
        document_id :uuid.UUID | str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> list[DocumentVersion] :
        with connection_scope(self.db_path, connection) as conn:
            query = '''
                    SELECT
                    id,
                    document_id,
                    content_id,
                    created_at,
                    superseded_at
                    FROM document_versions
                    WHERE document_id = ?
                    ORDER BY created_at ASC, id ASC
                    '''
            rows = conn.execute(query, (str(document_id),)).fetchall()

            return [self._row_to_version(row) for row in rows]

    def get_versions_by_content_id(
        self,
        content_id :uuid.UUID | str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> list[DocumentVersion] :
        with connection_scope(self.db_path, connection) as conn:
            query = '''
                    SELECT
                    id,
                    document_id,
                    content_id,
                    created_at,
                    superseded_at
                    FROM document_versions
                    WHERE content_id = ?
                    ORDER BY created_at ASC, id ASC
                    '''
            rows = conn.execute(query, (str(content_id),)).fetchall()

            return [self._row_to_version(row) for row in rows]

    def supersede_version(
        self,
        version_id : uuid.UUID | str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> DocumentVersion :
        with connection_scope(self.db_path, connection) as conn:
            superseded_at = datetime.now(timezone.utc).isoformat()

            #COALESCE(a, b) returns a if it isn't NULL; otherwise it returns b.
            query = """
                      UPDATE document_versions
                      SET superseded_at = COALESCE(superseded_at, ?)
                      WHERE id = ?
                    """
            cursor = conn.execute(query, (superseded_at, str(version_id)))

            if cursor.rowcount == 0 :
                raise DocumentVersionNotFoundError(version_id)
            query = '''
                      SELECT
                      id,
                      document_id,
                      content_id,
                      created_at,
                      superseded_at
                      FROM document_versions
                      WHERE id = ?
            '''
            row = conn.execute(query, (str(version_id),)).fetchone()

            return self._row_to_version(row)
