
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

from researchvault.database.connection import get_connection
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import DocumentVersionNotFoundError


class DocumentVersionRepository:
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

    def create_version(self, version : DocumentVersion) -> DocumentVersion :
        connection = get_connection(self.db_path)
        try :
            with connection : 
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
                connection.execute(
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
        finally : 
            connection.close()

    def get_version_by_id(self, document_version : uuid.UUID | str) -> DocumentVersion | None :
        connection= get_connection(self.db_path)

        try : 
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
            row = connection.execute(query, (str(document_version),)).fetchone()

            if row is None :
                return None 
            
            return self._row_to_version(row)
        finally :
            connection.close()

    def get_versions_by_document_id(self, document_id :uuid.UUID | str ) -> list[DocumentVersion] :
         
        connection = get_connection(self.db_path)

        try :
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
             rows = connection.execute(query, (str(document_id),)).fetchall()
             
             return [self._row_to_version(row) for row in rows]
             
        finally :
                connection.close()

    def get_versions_by_content_id(self, content_id :uuid.UUID | str ) -> list[DocumentVersion] :
         
        connection = get_connection(self.db_path)

        try :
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
             rows = connection.execute(query, (str(content_id),)).fetchall()
             
             return [self._row_to_version(row) for row in rows]
             
        finally :
                connection.close()

    def supersede_version(self, version_id : uuid.UUID | str) -> DocumentVersion :
         
        connection = get_connection(self.db_path)
        
        try :
             with connection :
                  superseded_at = datetime.now(timezone.utc).isoformat()

                  #COALESCE(a, b) returns a if it isn't NULL; otherwise it returns b.
                  query = """
                            UPDATE document_versions
                            SET superseded_at = COALESCE(superseded_at, ?) 
                            WHERE id = ?
                          """
                  cursor = connection.execute(query, (superseded_at, str(version_id)))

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
                  row = connection.execute(query, (str(version_id),)).fetchone()

                  return self._row_to_version(row)              
                 
                  
        finally :
             connection.close()

         



