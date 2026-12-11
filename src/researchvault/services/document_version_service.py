
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

from researchvault.database.connection import get_connection
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import (
    DocumentNotFoundError,
    DocumentVersionNotFoundError,
    VersionNotReadyError,
    VersionAlreadySupersededError,
    VersionOwnershipError,
    VersionActivationError,
)


class DocumentVersionService:

    def __init__(self, db_path: str | Path):
        self.db_path = db_path

    def _row_to_version(self, row: sqlite3.Row) -> DocumentVersion:
        return DocumentVersion(
            id=uuid.UUID(row["id"]),
            document_id=uuid.UUID(row["document_id"]),
            content_id=uuid.UUID(row["content_id"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            superseded_at=(
                datetime.fromisoformat(row["superseded_at"])
                if row["superseded_at"] is not None
                else None
            )
        )

    def activate_version(
        self,
        document_id: uuid.UUID | str,
        version_id: uuid.UUID | str
    ) -> DocumentVersion:

        connection = get_connection(self.db_path)

        try:
            with connection:

                # Acquire the write reservation before reading state.
                # This prevents another writer from changing the activation
                # state between our reads and writes.
                connection.execute("BEGIN IMMEDIATE")

                # 1. Verify that the document exists.
                document = connection.execute(
                    """
                    SELECT id, active_version_id
                    FROM documents
                    WHERE id = ?
                    """,
                    (str(document_id),)
                ).fetchone()

                if document is None:
                    raise DocumentNotFoundError(document_id)

                # 2. Fetch the target version and its content status.
                target = connection.execute(
                    """
                    SELECT
                        v.id,
                        v.document_id,
                        v.content_id,
                        v.created_at,
                        v.superseded_at,
                        c.status AS content_status
                    FROM document_versions AS v
                    JOIN document_contents AS c
                        ON c.id = v.content_id
                    WHERE v.id = ?
                    """,
                    (str(version_id),)
                ).fetchone()

                if target is None:
                    raise DocumentVersionNotFoundError(version_id)

                # 3. Verify ownership.
                if target["document_id"] != str(document_id):
                    raise VersionOwnershipError(
                        "The target version does not belong to this document."
                    )

                # 4. Reject previously superseded versions.
                if target["superseded_at"] is not None:
                    raise VersionAlreadySupersededError(
                        "A superseded version cannot be activated."
                    )

                # 5. Only READY content can be activated.
                if target["content_status"] != "ready":
                    raise VersionNotReadyError(
                        f"Cannot activate version: content status is "
                        f"{target['content_status']}."
                    )

                current_active_id = document["active_version_id"]

                # 6. Idempotency: activating the current version again
                # must not modify timestamps or database state.
                if current_active_id == str(version_id):
                    return self._row_to_version(target)

                superseded_at = datetime.now(timezone.utc).isoformat()

                # 7. Supersede the previously active version.
                if current_active_id is not None:

                    previous = connection.execute(
                        """
                        SELECT id, superseded_at
                        FROM document_versions
                        WHERE id = ? AND document_id = ?
                        """,
                        (current_active_id, str(document_id))
                    ).fetchone()

                    if previous is None:
                        raise VersionActivationError(
                            "The document references an invalid active version."
                        )

                    if previous["superseded_at"] is not None:
                        raise VersionActivationError(
                            "The current active version is already superseded."
                        )

                    cursor = connection.execute(
                        """
                        UPDATE document_versions
                        SET superseded_at = ?
                        WHERE id = ?
                          AND document_id = ?
                          AND superseded_at IS NULL
                        """,
                        (
                            superseded_at,
                            current_active_id,
                            str(document_id)
                        )
                    )

                    if cursor.rowcount != 1:
                        raise VersionActivationError(
                            "Could not supersede the previous active version."
                        )

                # 8. Update the active version pointer.
                updated_at = datetime.now(timezone.utc).isoformat()

                cursor = connection.execute(
                    """
                    UPDATE documents
                    SET active_version_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(version_id),
                        updated_at,
                        str(document_id)
                    )
                )

                if cursor.rowcount != 1:
                    raise DocumentNotFoundError(document_id)

                # 9. Fetch the final version state.
                row = connection.execute(
                    """
                    SELECT id, document_id, content_id,
                           created_at, superseded_at
                    FROM document_versions
                    WHERE id = ?
                    """,
                    (str(version_id),)
                ).fetchone()

                return self._row_to_version(row)

        finally:
            connection.close()
