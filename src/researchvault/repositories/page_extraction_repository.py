
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from researchvault.database.connection import connection_scope
from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.models.page_extraction import PageExtraction


class PageExtractionRepository:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def create_or_get(
        self,
        page: PageExtraction,
        connection: sqlite3.Connection | None = None,
    ) -> PageExtraction:
        """
        Create a page record if one does not already exist
        for this job and page number.

        Existing records are returned without modification.
        """
        query = """
            INSERT INTO page_extractions (
                id,
                job_id,
                page_number,
                status,
                text,
                method,
                error_type,
                error_message,
                attempt_count,
                processing_started_at,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (job_id, page_number) DO NOTHING
        """

        params = (
            str(page.id),
            str(page.job_id),
            page.page_number,
            page.status.value,
            page.text,
            page.method,
            page.error_type,
            page.error_message,
            page.attempt_count,
            page.processing_started_at.isoformat()
            if page.processing_started_at
            else None,
            page.created_at.isoformat(),
            page.updated_at.isoformat(),
        )

        with connection_scope(self.db_path, connection) as conn:
            conn.execute(query, params)

            return self.get_page_by_number(
                job_id=page.job_id,
                page_number=page.page_number,
                connection=conn,
            )

    def get_page_by_id(
        self,
        page_id: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> PageExtraction | None:
        query = """
            SELECT *
            FROM page_extractions
            WHERE id = ?
        """

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, (str(page_id),))
            row = cursor.fetchone()

            if row is None:
                return None

            return self._row_to_model(cursor, row)

    def get_page_by_number(
        self,
        job_id: UUID,
        page_number: int,
        connection: sqlite3.Connection | None = None,
    ) -> PageExtraction | None:
        query = """
            SELECT *
            FROM page_extractions
            WHERE job_id = ?
              AND page_number = ?
        """

        params = (str(job_id), page_number)

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)
            row = cursor.fetchone()

            if row is None:
                return None

            return self._row_to_model(cursor, row)

    def get_pages_by_job_id(
        self,
        job_id: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> list[PageExtraction]:
        query = """
            SELECT *
            FROM page_extractions
            WHERE job_id = ?
            ORDER BY page_number ASC
        """

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, (str(job_id),))
            rows = cursor.fetchall()

            return [
                self._row_to_model(cursor, row)
                for row in rows
            ]

    def update_page(
        self,
        page: PageExtraction,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        """
        Update mutable page extraction fields.

        Returns False if the page does not exist.
        Page identity fields are intentionally immutable.
        """
        query = """
            UPDATE page_extractions
            SET
                status = ?,
                text = ?,
                method = ?,
                error_type = ?,
                error_message = ?,
                attempt_count = ?,
                updated_at = ?,
                processing_started_at = ?
            WHERE id = ?
        """

        params = (
            page.status.value,
            page.text,
            page.method,
            page.error_type,
            page.error_message,
            page.attempt_count,
            page.updated_at.isoformat(),
            page.processing_started_at.isoformat()
            if page.processing_started_at
            else None,
            str(page.id),
        )

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)
            return cursor.rowcount == 1

    def claim_page_for_processing(
        self,
        page_id: UUID,
        recovery_timeout: timedelta,
        now: datetime | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> PageExtraction | None:
        """
        Atomically claim a page for processing.

        A page can be claimed when:
        - It is pending.
        - It has a retryable failure.
        - It is processing but its previous attempt is abandoned.

        Returns the claimed page, or None if another attempt currently
        owns it or the page is not eligible for processing.
        """

        if not isinstance(recovery_timeout, timedelta):
            raise TypeError("recovery_timeout must be a timedelta")

        if recovery_timeout <= timedelta(0):
            raise ValueError("recovery_timeout must be positive")

        if now is None:
            now = datetime.now(timezone.utc)

        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")

        now = now.astimezone(timezone.utc)
        cutoff = now - recovery_timeout

        now_iso = now.isoformat()
        cutoff_iso = cutoff.isoformat()

        query = """
            UPDATE page_extractions
            SET
                status = ?,
                processing_started_at = ?,
                attempt_count = attempt_count + 1,
                error_type = NULL,
                error_message = NULL,
                updated_at = ?
            WHERE id = ?
              AND (
                    status IN (?, ?)
                    OR (
                        status = ?
                        AND processing_started_at IS NOT NULL
                        AND processing_started_at <= ?
                    )
              )
        """

        params = (
            PageExtractionStatus.PROCESSING.value,
            now_iso,
            now_iso,
            str(page_id),
            PageExtractionStatus.PENDING.value,
            PageExtractionStatus.RETRYABLE_FAILURE.value,
            PageExtractionStatus.PROCESSING.value,
            cutoff_iso,
        )

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)

            if cursor.rowcount != 1:
                return None

            return self.get_page_by_id(
                page_id=page_id,
                connection=conn,
            )

    @staticmethod
    def _row_to_model(
        cursor: sqlite3.Cursor,
        row: sqlite3.Row,
    ) -> PageExtraction:
        data = PageExtractionRepository._row_to_dict(cursor, row)

        return PageExtraction(
            id=UUID(data["id"]),
            job_id=UUID(data["job_id"]),
            page_number=data["page_number"],
            status=PageExtractionStatus(data["status"]),
            text=data["text"],
            method=data["method"],
            error_type=data["error_type"],
            error_message=data["error_message"],
            attempt_count=data["attempt_count"],
            processing_started_at=(
                datetime.fromisoformat(data["processing_started_at"])
                if data["processing_started_at"]
                else None
            ),
            created_at=datetime.fromisoformat(data["created_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
        )

    @staticmethod
    def _row_to_dict(
        cursor: sqlite3.Cursor,
        row: sqlite3.Row,
    ) -> dict:
        try:
            return dict(row)
        except (TypeError, ValueError):
            columns = [column[0] for column in cursor.description]
            return dict(zip(columns, row))
