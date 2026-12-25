"""
Helpers shared by the extraction repositories.

The finalization and immutability rules are enforced by SQLite triggers (see
schema.sql). The repositories translate the triggers' error messages into
typed exceptions here instead of re-implementing the rules in Python.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from researchvault.extraction.exceptions import (
    ExtractionFinalizedError,
    ExtractionJobNotFoundError,
    ExtractionNotFinalizableError,
    StaleRunError,
)

_FINALIZED_MESSAGE = "extraction job is finalized"
_NOT_FINALIZABLE_PREFIX = "cannot finalize extraction job: "


@contextmanager
def translate_lifecycle_errors() -> Iterator[None]:
    """Turn trigger-raised IntegrityErrors into typed lifecycle exceptions."""
    try:
        yield
    except sqlite3.IntegrityError as exc:
        message = str(exc)

        if _FINALIZED_MESSAGE in message:
            raise ExtractionFinalizedError(
                "The extraction generation is finalized and cannot be modified."
            ) from exc

        if message.startswith(_NOT_FINALIZABLE_PREFIX):
            raise ExtractionNotFinalizableError(
                message.removeprefix(_NOT_FINALIZABLE_PREFIX)
            ) from exc

        raise


def require_run_owner(
    connection: sqlite3.Connection,
    job_id: UUID,
    run_token: UUID,
) -> None:
    """
    Raise unless `run_token` currently owns the unfinalized job.

    Only used to explain why a fenced write did not apply. It must not be used
    to decide whether to write: the fence has to be part of the write itself.
    """
    row = connection.execute(
        "SELECT run_token, finalized_at FROM extraction_jobs WHERE id = ?",
        (str(job_id),),
    ).fetchone()

    if row is None:
        raise ExtractionJobNotFoundError(f"Extraction job {job_id} does not exist.")

    if row[1] is not None:
        raise ExtractionFinalizedError(
            f"Extraction job {job_id} is finalized and cannot be modified."
        )

    if row[0] != str(run_token):
        raise StaleRunError(
            f"The run no longer owns extraction job {job_id}; "
            "it expired and was taken over, or was released."
        )
