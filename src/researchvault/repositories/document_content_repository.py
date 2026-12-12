from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid
from researchvault.database.connection import connection_scope
from researchvault.models.document_contents import ContentStatus, DocumentContent, ProcessingStage
from researchvault.models.exceptions import ContentNotFoundError

class DocumentContentRepository :

    # Every public method accepts an optional `connection`. When supplied, the
    # repository reuses it and never commits, rolls back or closes it: the
    # caller owns the connection and its transaction. When omitted, the method
    # opens its own connection, commits on success and closes it.

    def __init__(self, db_path: str | Path):
        self.db_path = db_path

#helpers
    #serialize SQL row
    def _row_to_content(
        self,
        row: sqlite3.Row
    ) -> DocumentContent:
        return DocumentContent(
            id = uuid.UUID(row["id"]),
            content_hash= row["content_hash"],
            storage_path= Path(row["storage_path"]),
            status = ContentStatus(row["status"]),
            processing_stage= (
                ProcessingStage(row["processing_stage"])
                if row["processing_stage"] is not None
                else None
            ),
            error_message= (
                row["error_message"]
                if row["error_message"] is not None
                else None
            ),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

#CRUD operations

    #either we create new entry or don't do anything if the content already exists
    def create_content(
        self,
        content: DocumentContent,
        *,
        connection: sqlite3.Connection | None = None
    ) -> tuple[DocumentContent, bool]:

        with connection_scope(self.db_path, connection) as conn:
            query = """
                    INSERT INTO document_contents(
                        id,
                        content_hash,
                        storage_path,
                        status,
                        processing_stage,
                        error_message,
                        created_at,
                        updated_at
                    )
                    VALUES(?,?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(content_hash) DO NOTHING
            """
            cursor = conn.execute(
                query, (
                                str(content.id),
                                content.content_hash,
                                str(content.storage_path),
                                str(content.status.value),
                                (
                                    content.processing_stage.value
                                    if content.processing_stage is not None
                                    else None
                                ),
                                (
                                    content.error_message
                                    if content.error_message is not None
                                    else None
                                ),
                                content.created_at.isoformat(),
                                content.updated_at.isoformat()
                        )
                    )
            if cursor.rowcount == 1 :
                return (content, True)
            else :
                # row = cursor.fetchone() (wrong : When a conflict occurs, SQLite simply does nothing.)
                query = '''
                            SELECT *
                            from document_contents
                            WHERE content_hash = ?
                        '''
                row = conn.execute(query, (content.content_hash,)).fetchone()
                if row is None :
                    raise RuntimeError("Conflict occured but existing record was not found")

                existing_row = self._row_to_content(row)

                # if existing_row.storage_path == content.storage_path :
                #     raise sqlite3.IntegrityError(
                #         "Content hash already exists with a different storage path."
                #     )

                return (existing_row, False)



    def get_content_by_id(
        self,
        content_id: uuid.UUID | str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> DocumentContent | None :
        with connection_scope(self.db_path, connection) as conn:
            query = '''
                        SELECT
                            id,
                            content_hash,
                            storage_path,
                            status,
                            processing_stage,
                            error_message,
                            created_at,
                            updated_at
                        FROM document_contents
                        WHERE id = ?
                    '''
            row = conn.execute(query, (str(content_id),)).fetchone()

            if row is None :
                return None
            else :
                return self._row_to_content(row)

    def get_content_by_hash(
        self,
        content_hash: str,
        *,
        connection: sqlite3.Connection | None = None
    ) -> DocumentContent | None:
        with connection_scope(self.db_path, connection) as conn:
            query = '''
                        SELECT
                            id,
                            content_hash,
                            storage_path,
                            status,
                            processing_stage,
                            error_message,
                            created_at,
                            updated_at
                        FROM document_contents
                        WHERE content_hash = ?
                    '''
            row = conn.execute(query, (content_hash,)).fetchone()

            if row is None :
                return None
            else :
                return self._row_to_content(row)



    def update_content_status(
            self,
            content_id: uuid.UUID | str,
            status: ContentStatus,
            processing_stage: ProcessingStage | None = None,
            error_message: str | None = None,
            *,
            connection: sqlite3.Connection | None = None
    ) -> DocumentContent:
        with connection_scope(self.db_path, connection) as conn:
            updated_at = datetime.now(timezone.utc).isoformat()
            query = '''
                        UPDATE document_contents
                        SET
                            status = ?,
                            processing_stage = ?,
                            error_message = ?,
                            updated_at = ?
                        WHERE id = ?
                    '''
            cursor = conn.execute(query, (
                status.value,
                (
                    processing_stage.value
                    if processing_stage is not None
                    else None
                ),
                (
                    error_message
                    if error_message is not None
                    else None
                ),
                updated_at,
                str(content_id)
            ))

            if cursor.rowcount == 0 :
                raise ContentNotFoundError(content_id)

            query = '''
                    SELECT
                        id,
                        content_hash,
                        storage_path,
                        status,
                        processing_stage,
                        error_message,
                        created_at,
                        updated_at
                    FROM document_contents
                    WHERE id = ?
                '''
            row = conn.execute(query, (str(content_id),)).fetchone()

            if row is None :
                raise ContentNotFoundError(content_id)
            else :
                return self._row_to_content(row)
