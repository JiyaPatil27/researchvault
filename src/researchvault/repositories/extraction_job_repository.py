
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from researchvault.database.connection import connection_scope
from researchvault.extraction.exceptions import (
    ExtractionAlreadyRunningError,
    ExtractionFinalizedError,
    ExtractionJobNotFoundError,
    UnfinishedGenerationError,
)
from researchvault.models.extraction_enums import ExtractionJobStatus
from researchvault.models.extraction_job import ExtractionJob, utc_now
from researchvault.repositories.lifecycle_errors import (
    require_run_owner,
    translate_lifecycle_errors,
)


class ExtractionJobRepository:
    """
    Persistence for extraction jobs and their lifecycle.

    A job is one *generation* of an extraction identity
    (content, extractor, version, config). Instead of a generic update, the
    repository exposes explicit lifecycle operations, every one of which is a
    single conditional statement:

    * claim_run / release_run / complete_run / fail_run / set_total_pages
      are fenced by the run token of the run that owns the job;
    * finalize_run / finalize_abandoned freeze a generation, and the triggers
      in schema.sql validate its pages inside the same statement.

    Connection ownership: with no `connection`, each method uses its own
    transaction (committed, or rolled back on error, and closed). A supplied
    connection is never committed, rolled back or closed here.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------

    def create_next_generation(
        self,
        job: ExtractionJob,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """
        Atomically create the next generation of `job`'s extraction identity.

        `job` is a template: only its id, identity and timestamps are used, and
        the generation is allocated by the database, never by the caller. The
        first generation is 1.

        The generation number and the "no unfinished generation" rule are
        evaluated inside one INSERT ... SELECT statement. The unique indexes in
        schema.sql are the backstop, so concurrent callers cannot create
        conflicting generations or two unfinished ones.

        Raises UnfinishedGenerationError if an unfinished generation of the
        same identity already exists (including one created concurrently).
        """
        if not isinstance(job, ExtractionJob):
            raise TypeError("job must be an ExtractionJob")

        if (
            job.status != ExtractionJobStatus.PENDING
            or job.total_pages is not None
            or job.run_token is not None
            or job.finalized_at is not None
        ):
            raise ValueError("A new generation must start from a fresh pending job")

        query = """
            INSERT INTO extraction_jobs (
                id,
                content_id,
                extractor_name,
                extractor_version,
                config_json,
                config_hash,
                generation,
                status,
                total_pages,
                created_at,
                updated_at
            )
            SELECT
                :id,
                :content_id,
                :extractor_name,
                :extractor_version,
                :config_json,
                :config_hash,
                COALESCE(
                    (
                        SELECT MAX(generation)
                        FROM extraction_jobs
                        WHERE content_id = :content_id
                          AND extractor_name = :extractor_name
                          AND extractor_version = :extractor_version
                          AND config_hash = :config_hash
                    ),
                    0
                ) + 1,
                :status,
                NULL,
                :created_at,
                :updated_at
            WHERE NOT EXISTS (
                SELECT 1
                FROM extraction_jobs
                WHERE content_id = :content_id
                  AND extractor_name = :extractor_name
                  AND extractor_version = :extractor_version
                  AND config_hash = :config_hash
                  AND finalized_at IS NULL
            )
        """

        params = {
            "id": str(job.id),
            "content_id": str(job.content_id),
            "extractor_name": job.extractor_name,
            "extractor_version": job.extractor_version,
            "config_json": job.config_json,
            "config_hash": job.config_hash,
            "status": ExtractionJobStatus.PENDING.value,
            "created_at": job.created_at.isoformat(),
            "updated_at": job.updated_at.isoformat(),
        }

        with connection_scope(self.db_path, connection) as conn:
            try:
                cursor = conn.execute(query, params)
            except sqlite3.IntegrityError as exc:
                if self._is_identity_conflict(exc):
                    raise UnfinishedGenerationError(
                        "A conflicting generation of this extraction was "
                        "created concurrently."
                    ) from exc
                raise

            if cursor.rowcount != 1:
                raise UnfinishedGenerationError(
                    "An unfinished generation of this extraction already exists."
                )

            return self.get_job_by_id(job.id, connection=conn)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get_job_by_id(
        self,
        job_id: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        return self._fetch_one(
            "SELECT * FROM extraction_jobs WHERE id = ?",
            (str(job_id),),
            connection,
        )

    def get_job_by_identity(
        self,
        content_id: UUID,
        extractor_name: str,
        extractor_version: str,
        config_hash: str,
        generation: int,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        """Return one specific generation of an extraction identity."""
        return self._fetch_one(
            """
            SELECT *
            FROM extraction_jobs
            WHERE content_id = ?
              AND extractor_name = ?
              AND extractor_version = ?
              AND config_hash = ?
              AND generation = ?
            """,
            (
                str(content_id),
                extractor_name,
                extractor_version,
                config_hash,
                generation,
            ),
            connection,
        )

    def get_latest_job(
        self,
        content_id: UUID,
        extractor_name: str,
        extractor_version: str,
        config_hash: str,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        """Return the highest generation of an identity, finalized or not."""
        return self._fetch_one(
            """
            SELECT *
            FROM extraction_jobs
            WHERE content_id = ?
              AND extractor_name = ?
              AND extractor_version = ?
              AND config_hash = ?
            ORDER BY generation DESC
            LIMIT 1
            """,
            (str(content_id), extractor_name, extractor_version, config_hash),
            connection,
        )

    def get_unfinished_job(
        self,
        content_id: UUID,
        extractor_name: str,
        extractor_version: str,
        config_hash: str,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        """Return the generation that can be resumed, if there is one."""
        return self._fetch_one(
            """
            SELECT *
            FROM extraction_jobs
            WHERE content_id = ?
              AND extractor_name = ?
              AND extractor_version = ?
              AND config_hash = ?
              AND finalized_at IS NULL
            """,
            (str(content_id), extractor_name, extractor_version, config_hash),
            connection,
        )

    def get_latest_finalized_job(
        self,
        content_id: UUID,
        extractor_name: str,
        extractor_version: str,
        config_hash: str,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        return self._fetch_one(
            """
            SELECT *
            FROM extraction_jobs
            WHERE content_id = ?
              AND extractor_name = ?
              AND extractor_version = ?
              AND config_hash = ?
              AND finalized_at IS NOT NULL
            ORDER BY generation DESC
            LIMIT 1
            """,
            (str(content_id), extractor_name, extractor_version, config_hash),
            connection,
        )

    def get_finalized_jobs(
        self,
        content_id: UUID,
        extractor_name: str,
        extractor_version: str,
        config_hash: str,
        connection: sqlite3.Connection | None = None,
    ) -> list[ExtractionJob]:
        """Return every finalized generation of an identity, oldest first."""
        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(
                """
                SELECT *
                FROM extraction_jobs
                WHERE content_id = ?
                  AND extractor_name = ?
                  AND extractor_version = ?
                  AND config_hash = ?
                  AND finalized_at IS NOT NULL
                ORDER BY generation ASC
                """,
                (str(content_id), extractor_name, extractor_version, config_hash),
            )
            return [self._row_to_model(cursor, row) for row in cursor.fetchall()]

    # ------------------------------------------------------------------
    # Run ownership
    # ------------------------------------------------------------------

    def claim_run(
        self,
        job_id: UUID,
        run_timeout: timedelta,
        now: datetime | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        """
        Atomically claim an unfinished job for one run.

        A job can be claimed when nothing owns it, or when its current claim is
        older than `run_timeout` (the owner is presumed dead). A reclaim
        replaces the run token, which fences out the previous owner: its later
        writes are rejected with StaleRunError.

        Returns the claimed job (with its new `run_token`, status PROCESSING),
        or None if the job is finalized, actively owned, or does not exist.
        """
        now = self._validated_now(now)
        self._validate_timeout(run_timeout)

        now_iso = now.isoformat()
        cutoff_iso = (now - run_timeout).isoformat()
        run_token = uuid4()

        query = """
            UPDATE extraction_jobs
            SET
                run_token = ?,
                run_claimed_at = ?,
                status = ?,
                updated_at = ?
            WHERE id = ?
              AND finalized_at IS NULL
              AND (
                    run_token IS NULL
                    OR run_claimed_at <= ?
              )
        """

        params = (
            str(run_token),
            now_iso,
            ExtractionJobStatus.PROCESSING.value,
            now_iso,
            str(job_id),
            cutoff_iso,
        )

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)

            if cursor.rowcount != 1:
                return None

            return self.get_job_by_id(job_id, connection=conn)

    def set_total_pages(
        self,
        job_id: UUID,
        run_token: UUID,
        total_pages: int,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """Record the page count of the document. Requires run ownership."""
        if isinstance(total_pages, bool) or not isinstance(total_pages, int):
            raise TypeError("total_pages must be an integer")
        if total_pages < 0:
            raise ValueError("total_pages cannot be negative")

        return self._run_fenced(
            job_id,
            run_token,
            """
            UPDATE extraction_jobs
            SET total_pages = ?, updated_at = ?
            WHERE id = ?
              AND run_token = ?
              AND finalized_at IS NULL
            """,
            (total_pages, utc_now().isoformat(), str(job_id), str(run_token)),
            connection,
        )

    def complete_run(
        self,
        job_id: UUID,
        run_token: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """
        End a processing pass that finished: status COMPLETED, claim released.

        The generation stays unfinalized, so a later run resumes it.
        """
        return self._end_run(job_id, run_token, ExtractionJobStatus.COMPLETED, connection)

    def fail_run(
        self,
        job_id: UUID,
        run_token: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """
        End a processing attempt that failed: status FAILED, claim released.

        The generation stays unfinalized, so a later run retries it.
        """
        return self._end_run(job_id, run_token, ExtractionJobStatus.FAILED, connection)

    def release_run(
        self,
        job_id: UUID,
        run_token: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """Give up the claim without changing the job's status."""
        return self._run_fenced(
            job_id,
            run_token,
            """
            UPDATE extraction_jobs
            SET run_token = NULL, run_claimed_at = NULL, updated_at = ?
            WHERE id = ?
              AND run_token = ?
              AND finalized_at IS NULL
            """,
            (utc_now().isoformat(), str(job_id), str(run_token)),
            connection,
        )

    # ------------------------------------------------------------------
    # Finalization
    # ------------------------------------------------------------------

    def finalize_run(
        self,
        job_id: UUID,
        run_token: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """
        Freeze the generation after a pass that left only terminal pages.

        Requires run ownership. The pages are validated inside the freezing
        statement by the schema's triggers, so they cannot change in between.
        Raises ExtractionNotFinalizableError if any page is pending,
        processing or retryable-failed, or the page set is incomplete; the
        job is then left exactly as it was.
        """
        now_iso = utc_now().isoformat()

        return self._run_fenced(
            job_id,
            run_token,
            """
            UPDATE extraction_jobs
            SET
                status = ?,
                finalized_at = ?,
                finalization_reason = NULL,
                run_token = NULL,
                run_claimed_at = NULL,
                updated_at = ?
            WHERE id = ?
              AND run_token = ?
              AND finalized_at IS NULL
            """,
            (
                ExtractionJobStatus.COMPLETED.value,
                now_iso,
                now_iso,
                str(job_id),
                str(run_token),
            ),
            connection,
        )

    def finalize_abandoned(
        self,
        job_id: UUID,
        run_timeout: timedelta,
        reason: str,
        status: ExtractionJobStatus,
        now: datetime | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """
        Explicitly freeze a generation the caller has decided not to continue.

        Unlike finalize_run this is not done by a run, so it must not
        interfere with one: it applies only if the job has no live claim (none
        at all, or one older than `run_timeout`). Clearing an expired claim
        fences that run out.

        `status` is COMPLETED for a result that has pages, retryable failures
        included: their statuses and error details are preserved untouched. It
        is FAILED only for a job whose document was never opened. The reason is
        recorded. Pages that are pending or processing still block this.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A finalization reason is required")

        if status not in (ExtractionJobStatus.COMPLETED, ExtractionJobStatus.FAILED):
            raise ValueError("A finalized job must be completed or failed")

        now = self._validated_now(now)
        self._validate_timeout(run_timeout)

        now_iso = now.isoformat()
        cutoff_iso = (now - run_timeout).isoformat()

        query = """
            UPDATE extraction_jobs
            SET
                status = ?,
                finalized_at = ?,
                finalization_reason = ?,
                run_token = NULL,
                run_claimed_at = NULL,
                updated_at = ?
            WHERE id = ?
              AND finalized_at IS NULL
              AND (
                    run_token IS NULL
                    OR run_claimed_at <= ?
              )
        """

        params = (
            status.value,
            now_iso,
            reason.strip(),
            now_iso,
            str(job_id),
            cutoff_iso,
        )

        with connection_scope(self.db_path, connection) as conn:
            with translate_lifecycle_errors():
                cursor = conn.execute(query, params)

            if cursor.rowcount != 1:
                job = self.get_job_by_id(job_id, connection=conn)

                if job is None:
                    raise ExtractionJobNotFoundError(
                        f"Extraction job {job_id} does not exist."
                    )
                if job.is_finalized:
                    raise ExtractionFinalizedError(
                        f"Extraction job {job_id} is already finalized."
                    )
                raise ExtractionAlreadyRunningError(
                    f"Extraction job {job_id} is being processed by an active run."
                )

            return self.get_job_by_id(job_id, connection=conn)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _end_run(
        self,
        job_id: UUID,
        run_token: UUID,
        status: ExtractionJobStatus,
        connection: sqlite3.Connection | None,
    ) -> ExtractionJob:
        return self._run_fenced(
            job_id,
            run_token,
            """
            UPDATE extraction_jobs
            SET
                status = ?,
                run_token = NULL,
                run_claimed_at = NULL,
                updated_at = ?
            WHERE id = ?
              AND run_token = ?
              AND finalized_at IS NULL
            """,
            (status.value, utc_now().isoformat(), str(job_id), str(run_token)),
            connection,
        )

    def _run_fenced(
        self,
        job_id: UUID,
        run_token: UUID,
        query: str,
        params: tuple,
        connection: sqlite3.Connection | None,
    ) -> ExtractionJob:
        """
        Run an UPDATE whose WHERE clause checks the run token.

        If it applied to no row, find out why and raise: the check lives in
        the statement itself, the lookup only explains a rejection.
        """
        if not isinstance(run_token, UUID):
            raise TypeError("run_token must be a UUID")

        with connection_scope(self.db_path, connection) as conn:
            with translate_lifecycle_errors():
                cursor = conn.execute(query, params)

            if cursor.rowcount != 1:
                require_run_owner(conn, job_id, run_token)
                raise RuntimeError(
                    f"Extraction job {job_id} could not be updated."
                )

            return self.get_job_by_id(job_id, connection=conn)

    def _fetch_one(
        self,
        query: str,
        params: tuple,
        connection: sqlite3.Connection | None,
    ) -> ExtractionJob | None:
        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)
            row = cursor.fetchone()

            if row is None:
                return None

            return self._row_to_model(cursor, row)

    @staticmethod
    def _is_identity_conflict(exc: sqlite3.IntegrityError) -> bool:
        message = str(exc)
        return "UNIQUE constraint failed" in message and (
            "extraction_jobs.generation" in message
            or "extraction_jobs.config_hash" in message
        )

    @staticmethod
    def _validated_now(now: datetime | None) -> datetime:
        if now is None:
            return datetime.now(timezone.utc)

        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")

        return now.astimezone(timezone.utc)

    @staticmethod
    def _validate_timeout(timeout: timedelta) -> None:
        if not isinstance(timeout, timedelta):
            raise TypeError("run_timeout must be a timedelta")

        if timeout <= timedelta(0):
            raise ValueError("run_timeout must be positive")

    @staticmethod
    def _row_to_model(
        cursor: sqlite3.Cursor,
        row: sqlite3.Row,
    ) -> ExtractionJob:
        data = ExtractionJobRepository._row_to_dict(cursor, row)

        return ExtractionJob(
            id=UUID(data["id"]),
            content_id=UUID(data["content_id"]),
            extractor_name=data["extractor_name"],
            extractor_version=data["extractor_version"],
            config_json=data["config_json"],
            generation=data["generation"],
            status=ExtractionJobStatus(data["status"]),
            total_pages=data["total_pages"],
            run_token=UUID(data["run_token"]) if data["run_token"] else None,
            run_claimed_at=(
                datetime.fromisoformat(data["run_claimed_at"])
                if data["run_claimed_at"]
                else None
            ),
            finalized_at=(
                datetime.fromisoformat(data["finalized_at"])
                if data["finalized_at"]
                else None
            ),
            finalization_reason=data["finalization_reason"],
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
