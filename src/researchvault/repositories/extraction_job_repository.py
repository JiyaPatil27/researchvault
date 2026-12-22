
import sqlite3
from datetime import datetime
from pathlib import Path
from uuid import UUID

from researchvault.database.connection import connection_scope
from researchvault.models.extraction_enums import ExtractionJobStatus
from researchvault.models.extraction_job import ExtractionJob


class ExtractionJobRepository:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def create_or_get(
        self,
        job: ExtractionJob,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob:
        """
        Create an extraction job if its identity does not exist.

        If an identical extraction job already exists, return it
        without modifying its existing state.
        """
        query = """
            INSERT INTO extraction_jobs (
                id,
                content_id,
                extractor_name,
                extractor_version,
                config_json,
                config_hash,
                status,
                total_pages,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (
                content_id,
                extractor_name,
                extractor_version,
                config_hash
            ) DO NOTHING
        """

        params = (
            str(job.id),
            str(job.content_id),
            job.extractor_name,
            job.extractor_version,
            job.config_json,
            job.config_hash,
            job.status.value,
            job.total_pages,
            job.created_at.isoformat(),
            job.updated_at.isoformat(),
        )

        with connection_scope(self.db_path, connection) as conn:
            conn.execute(query, params)

            return self.get_job_by_identity(
                content_id=job.content_id,
                extractor_name=job.extractor_name,
                extractor_version=job.extractor_version,
                config_hash=job.config_hash,
                connection=conn,
            )

    def get_job_by_id(
        self,
        job_id: UUID,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        query = """
            SELECT *
            FROM extraction_jobs
            WHERE id = ?
        """

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, (str(job_id),))
            row = cursor.fetchone()

            if row is None:
                return None

            return self._row_to_model(cursor, row)

    #return job belonging to particualr content id, configuration, version.
    def get_job_by_identity(
        self,
        content_id: UUID,
        extractor_name: str,
        extractor_version: str,
        config_hash: str,
        connection: sqlite3.Connection | None = None,
    ) -> ExtractionJob | None:
        query = """
            SELECT *
            FROM extraction_jobs
            WHERE content_id = ?
              AND extractor_name = ?
              AND extractor_version = ?
              AND config_hash = ?
        """

        params = (
            str(content_id),
            extractor_name,
            extractor_version,
            config_hash,
        )

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)
            row = cursor.fetchone()

            if row is None:
                return None

            return self._row_to_model(cursor, row)

    def update_job(
        self,
        job: ExtractionJob,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        """
        Update mutable job fields.

        Returns False if the job does not exist.
        Extraction identity fields are intentionally immutable.
        """
        query = """
            UPDATE extraction_jobs
            SET
                status = ?,
                total_pages = ?,
                updated_at = ?
            WHERE id = ?
        """

        params = (
            job.status.value,
            job.total_pages,
            job.updated_at.isoformat(),
            str(job.id),
        )

        with connection_scope(self.db_path, connection) as conn:
            cursor = conn.execute(query, params)
            return cursor.rowcount == 1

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
            status=ExtractionJobStatus(data["status"]),
            total_pages=data["total_pages"],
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
