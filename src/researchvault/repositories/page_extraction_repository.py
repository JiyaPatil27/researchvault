
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from researchvault.database.connection import connection_scope
from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.models.page_extraction import PageExtraction
from researchvault.repositories.lifecycle_errors import (
    require_run_owner,
    translate_lifecycle_errors,
)

# Statuses a run may record as the result of processing a page.
_RESULT_STATUSES = frozenset(
    {
        PageExtractionStatus.SUCCEEDED,
        PageExtractionStatus.RETRYABLE_FAILURE,
        PageExtractionStatus.PERMANENT_FAILURE,
        PageExtractionStatus.NEEDS_OCR,
    }
)

# A page belongs to a job; this fragment is true only while `run_token` owns
# that job and the job is not finalized. It is part of every fenced write.
_JOB_OWNED_BY_RUN = """
    EXISTS (
        SELECT 1
        FROM extraction_jobs
        WHERE extraction_jobs.id = page_extractions.job_id
          AND extraction_jobs.run_token = ?
          AND extraction_jobs.finalized_at IS NULL
    )
"""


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

        Raises ExtractionFinalizedError if the job is finalized: a finalized
        generation accepts no inserts at all, not even one that would only
        have returned an existing record.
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
            with translate_lifecycle_errors():
                conn.execute(query, params)

            return self.get_page_by_number(
                job_id=page.job_id,
                page_number=page.page_number,
                connection=conn,
            )

    def initialize_pages(
        self,
        job_id: UUID,
        run_token: UUID,
        page_count: int,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        """
        Create the missing pending records for pages 1..page_count.

        Requires run ownership. Existing records are never modified, so this
        is safe to repeat after an interruption. All records are created in
        one transaction (or in the caller's, if a connection is supplied).

        The ownership check is a write to the job row, which takes the
        database write lock before any page is inserted; the lock is held
        until commit, so ownership cannot change in between.
        """
        if not isinstance(run_token, UUID):
            raise TypeError("run_token must be a UUID")

        if isinstance(page_count, bool) or not isinstance(page_count, int):
            raise TypeError("page_count must be an integer")

        if page_count < 0:
            raise ValueError("page_count cannot be negative")

        now_iso = datetime.now(timezone.utc).isoformat()

        insert_query = """
            INSERT INTO page_extractions (
                id,
                job_id,
                page_number,
                status,
                attempt_count,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT (job_id, page_number) DO NOTHING
        """

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(
                """
                UPDATE extraction_jobs
                SET updated_at = updated_at
                WHERE id = ?
                  AND run_token = ?
                  AND finalized_at IS NULL
                """,
                (str(job_id), str(run_token)),
            )

            if cursor.rowcount != 1:
                require_run_owner(conn, job_id, run_token)
                raise RuntimeError(f"Extraction job {job_id} could not be locked.")

            for page_number in range(1, page_count + 1):
                conn.execute(
                    insert_query,
                    (
                        str(uuid4()),
                        str(job_id),
                        page_number,
                        PageExtractionStatus.PENDING.value,
                        now_iso,
                        now_iso,
                    ),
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

    def save_page_result(
        self,
        page: PageExtraction,
        run_token: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        """
        Record the result of processing a page.

        Only a page that is currently PROCESSING can receive a result, and only
        from the run that owns its job: if the run's claim expired and was
        taken over, StaleRunError is raised and nothing is written. Writing to
        a finalized job raises ExtractionFinalizedError.

        Returns False if the page does not exist or is not being processed.
        Page identity fields are intentionally immutable.
        """
        if not isinstance(run_token, UUID):
            raise TypeError("run_token must be a UUID")

        if page.status not in _RESULT_STATUSES:
            raise ValueError(
                f"{page.status.value!r} is not a valid page result status"
            )

        query = f"""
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
              AND status = ?
              AND {_JOB_OWNED_BY_RUN}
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
            PageExtractionStatus.PROCESSING.value,
            str(run_token),
        )

        with connection_scope(self.db_path, connection) as conn:
            with translate_lifecycle_errors():
                cursor = conn.execute(query, params)

            if cursor.rowcount == 1:
                return True

            # Not applied: either the run lost ownership (an error) or the
            # page simply is not being processed (False).
            require_run_owner(conn, page.job_id, run_token)
            return False

    def claim_page_for_processing(
        self,
        page_id: UUID,
        recovery_timeout: timedelta,
        run_token: UUID,
        now: datetime | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> PageExtraction | None:
        """
        Atomically claim a page for processing on behalf of a run.

        A page can be claimed when:
        - It is pending.
        - It has a retryable failure.
        - It is processing but its previous attempt is abandoned.

        The claim only applies while `run_token` owns the page's job and the
        job is not finalized.

        Returns the claimed page, or None if the page is not eligible.
        Raises StaleRunError if the run no longer owns the job, and
        ExtractionFinalizedError if the job is finalized.
        """

        if not isinstance(run_token, UUID):
            raise TypeError("run_token must be a UUID")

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

        query = f"""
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
              AND {_JOB_OWNED_BY_RUN}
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
            str(run_token),
        )

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)

            if cursor.rowcount != 1:
                # Distinguish "not eligible" (None) from "this run no longer
                # owns the job" (an error). Ownership never returns to a run
                # that has lost it, so checking after the fact is sound.
                page = self.get_page_by_id(page_id, connection=conn)
                if page is not None:
                    require_run_owner(conn, page.job_id, run_token)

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
