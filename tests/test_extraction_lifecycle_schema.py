"""
Database-level guarantees for extraction generations, finalization and
immutability. These tests use raw SQL on purpose: they prove the rules hold
even if no repository code is involved.
"""

import sqlite3

import pytest

from researchvault.database.connection import get_connection, initialize_database
from tests.db_helpers import (
    LATER,
    NOW,
    TERMINAL_STATUSES,
    config_hash,
    freeze,
    insert_content,
    insert_job,
    insert_page,
    new_id,
)


@pytest.fixture
def conn(tmp_path):
    db_path = tmp_path / "lifecycle.db"
    initialize_database(db_path)
    connection = get_connection(db_path)
    yield connection
    connection.close()


@pytest.fixture
def content_id(conn):
    return insert_content(conn)


def finalized_job(conn, content_id, pages=2, **job_overrides):
    """A frozen job with `pages` succeeded pages."""
    job_id = insert_job(conn, content_id, status="processing", total_pages=pages, **job_overrides)
    for number in range(1, pages + 1):
        insert_page(conn, job_id, number, "succeeded")
    freeze(conn, job_id)
    return job_id


# ---------------------------------------------------------
# Generation identity
# ---------------------------------------------------------

def test_generation_defaults_to_one(conn, content_id):
    job_id = new_id()
    conn.execute(
        """
        INSERT INTO extraction_jobs (
            id, content_id, extractor_name, extractor_version,
            config_json, config_hash, status, created_at, updated_at
        )
        VALUES (?, ?, 'pymupdf', '1.0.0', '{}', ?, 'pending', ?, ?)
        """,
        (job_id, content_id, config_hash(), NOW, NOW),
    )

    row = conn.execute(
        "SELECT generation FROM extraction_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    assert row["generation"] == 1


@pytest.mark.parametrize("generation", [0, -1])
def test_non_positive_generation_rejected(conn, content_id, generation):
    with pytest.raises(sqlite3.IntegrityError):
        insert_job(conn, content_id, generation=generation)


def test_duplicate_generation_of_same_identity_rejected(conn, content_id):
    finalized_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError):
        insert_job(conn, content_id, generation=1)


def test_second_unfinished_generation_rejected(conn, content_id):
    insert_job(conn, content_id, generation=1)

    with pytest.raises(sqlite3.IntegrityError):
        insert_job(conn, content_id, generation=2)


def test_next_generation_allowed_once_previous_is_finalized(conn, content_id):
    finalized_job(conn, content_id)

    second = insert_job(conn, content_id, generation=2)

    rows = conn.execute(
        "SELECT generation FROM extraction_jobs ORDER BY generation"
    ).fetchall()
    assert [row["generation"] for row in rows] == [1, 2]
    assert second


def test_only_one_unfinished_generation_even_after_several_finalized(conn, content_id):
    finalized_job(conn, content_id)
    insert_job(conn, content_id, generation=2)

    with pytest.raises(sqlite3.IntegrityError):
        insert_job(conn, content_id, generation=3)


@pytest.mark.parametrize(
    "changed_fields",
    [
        {"extractor_version": "2.0.0"},
        {"extractor_name": "another_extractor"},
        {"config_json": '{"ocr":true}', "config_hash": config_hash('{"ocr":true}')},
    ],
)
def test_changed_identity_starts_its_own_generation_one(conn, content_id, changed_fields):
    insert_job(conn, content_id)

    other = insert_job(conn, content_id, **changed_fields)

    row = conn.execute(
        "SELECT generation FROM extraction_jobs WHERE id = ?", (other,)
    ).fetchone()
    assert row["generation"] == 1


def test_unfinished_generation_of_another_identity_does_not_block(conn):
    first = insert_content(conn)
    second = insert_content(conn)

    insert_job(conn, first)
    insert_job(conn, second)


# ---------------------------------------------------------
# Row-level constraints on the new columns
# ---------------------------------------------------------

def test_run_token_requires_claim_time(conn, content_id):
    with pytest.raises(sqlite3.IntegrityError):
        insert_job(conn, content_id, run_token=new_id())


def test_claim_time_requires_run_token(conn, content_id):
    with pytest.raises(sqlite3.IntegrityError):
        insert_job(conn, content_id, run_claimed_at=NOW)


def test_finalization_reason_requires_finalized_at(conn, content_id):
    job_id = insert_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE extraction_jobs SET finalization_reason = 'because' WHERE id = ?",
            (job_id,),
        )


def test_job_cannot_be_inserted_already_finalized(conn, content_id):
    with pytest.raises(sqlite3.IntegrityError, match="cannot be created finalized"):
        insert_job(conn, content_id, status="completed", total_pages=0, finalized_at=NOW)


def test_finalized_job_cannot_hold_a_run_claim(conn, content_id):
    job_id = insert_job(conn, content_id, status="completed", total_pages=0)

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            UPDATE extraction_jobs
            SET finalized_at = ?, run_token = ?, run_claimed_at = ?
            WHERE id = ?
            """,
            (LATER, new_id(), LATER, job_id),
        )


def test_finalized_job_must_have_terminal_status(conn, content_id):
    job_id = insert_job(conn, content_id, status="processing", total_pages=0)

    with pytest.raises(sqlite3.IntegrityError):
        freeze(conn, job_id, status="processing")


# ---------------------------------------------------------
# Finalization rules
# ---------------------------------------------------------

def make_job_with_pages(conn, content_id, statuses, **job_overrides):
    values = {"status": "completed", "total_pages": len(statuses)}
    values.update(job_overrides)
    job_id = insert_job(conn, content_id, **values)
    for number, status in enumerate(statuses, start=1):
        insert_page(conn, job_id, number, status)
    return job_id


def finalized_at_of(conn, job_id):
    return conn.execute(
        "SELECT finalized_at FROM extraction_jobs WHERE id = ?", (job_id,)
    ).fetchone()["finalized_at"]


def test_finalization_succeeds_when_all_pages_are_terminal(conn, content_id):
    job_id = make_job_with_pages(conn, content_id, list(TERMINAL_STATUSES))

    freeze(conn, job_id)

    assert finalized_at_of(conn, job_id) == LATER


def test_empty_completed_job_can_be_finalized(conn, content_id):
    job_id = make_job_with_pages(conn, content_id, [])

    freeze(conn, job_id)

    assert finalized_at_of(conn, job_id) == LATER


def test_retryable_failure_blocks_normal_finalization(conn, content_id):
    job_id = make_job_with_pages(conn, content_id, ["succeeded", "retryable_failure"])

    with pytest.raises(sqlite3.IntegrityError, match="retryable failures"):
        freeze(conn, job_id)

    assert finalized_at_of(conn, job_id) is None


@pytest.mark.parametrize("status", ["pending", "processing"])
@pytest.mark.parametrize("reason", [None, "Caller gave up"])
def test_unfinished_pages_block_every_kind_of_finalization(
    conn, content_id, status, reason
):
    job_id = make_job_with_pages(conn, content_id, ["succeeded", status])

    with pytest.raises(sqlite3.IntegrityError, match="still"):
        freeze(conn, job_id, reason=reason)

    assert finalized_at_of(conn, job_id) is None


def test_manual_finalization_preserves_retryable_pages_and_errors(conn, content_id):
    job_id = make_job_with_pages(conn, content_id, ["succeeded", "retryable_failure"])
    before = [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM page_extractions WHERE job_id = ? ORDER BY page_number",
            (job_id,),
        )
    ]

    freeze(conn, job_id, reason="Source is flaky; not worth retrying")

    after = [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM page_extractions WHERE job_id = ? ORDER BY page_number",
            (job_id,),
        )
    ]
    job = conn.execute(
        "SELECT * FROM extraction_jobs WHERE id = ?", (job_id,)
    ).fetchone()

    assert after == before
    assert after[1][3] == "retryable_failure"
    assert after[1][6:8] == ("SomeError", "something went wrong")
    assert job["finalization_reason"] == "Source is flaky; not worth retrying"
    assert job["finalized_at"] == LATER


def test_normal_finalization_requires_completed_status(conn, content_id):
    job_id = make_job_with_pages(conn, content_id, ["succeeded"], status="processing")

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE extraction_jobs SET finalized_at = ? WHERE id = ?",
            (LATER, job_id),
        )


def test_finalization_requires_a_complete_page_set(conn, content_id):
    job_id = insert_job(conn, content_id, status="completed", total_pages=3)
    insert_page(conn, job_id, 1, "succeeded")
    insert_page(conn, job_id, 2, "succeeded")

    with pytest.raises(sqlite3.IntegrityError, match="incomplete"):
        freeze(conn, job_id)


def test_finalization_requires_known_page_count(conn, content_id):
    job_id = insert_job(conn, content_id, status="completed", total_pages=None)

    with pytest.raises(sqlite3.IntegrityError, match="incomplete"):
        freeze(conn, job_id)


def test_failed_result_can_be_finalized_with_a_reason(conn, content_id):
    job_id = insert_job(conn, content_id, status="failed", total_pages=None)

    freeze(conn, job_id, status="failed", reason="Document cannot be opened")

    assert finalized_at_of(conn, job_id) == LATER


def test_failed_result_requires_a_reason(conn, content_id):
    job_id = insert_job(conn, content_id, status="failed", total_pages=None)

    with pytest.raises(sqlite3.IntegrityError, match="failed result"):
        freeze(conn, job_id, status="failed")


def test_failed_result_cannot_hide_extracted_pages(conn, content_id):
    job_id = insert_job(conn, content_id, status="failed", total_pages=2)

    with pytest.raises(sqlite3.IntegrityError, match="failed result"):
        freeze(conn, job_id, status="failed", reason="Document cannot be opened")


def test_failed_finalization_leaves_job_unchanged_and_retryable(conn, content_id):
    job_id = make_job_with_pages(conn, content_id, ["pending"], status="processing")

    with pytest.raises(sqlite3.IntegrityError):
        freeze(conn, job_id)

    job = conn.execute(
        "SELECT status, finalized_at FROM extraction_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    assert (job["status"], job["finalized_at"]) == ("processing", None)

    # The job is still mutable.
    conn.execute(
        "UPDATE page_extractions SET status = 'succeeded', text = 't', method = 'm' "
        "WHERE job_id = ?",
        (job_id,),
    )


# ---------------------------------------------------------
# Immutability of a finalized generation
# ---------------------------------------------------------

@pytest.mark.parametrize(
    "assignment",
    [
        "status = 'failed'",
        "total_pages = 5",
        "finalized_at = NULL",
        "finalized_at = '2030-01-01T00:00:00+00:00'",
        "finalization_reason = 'rewritten'",
        "run_token = 'abc', run_claimed_at = '2030-01-01T00:00:00+00:00'",
        "updated_at = '2030-01-01T00:00:00+00:00'",
    ],
)
def test_finalized_job_cannot_be_modified(conn, content_id, assignment):
    job_id = finalized_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute(f"UPDATE extraction_jobs SET {assignment} WHERE id = ?", (job_id,))


@pytest.mark.parametrize(
    "assignment",
    [
        "id = 'another-id'",
        "extractor_name = 'other'",
        "extractor_version = '9.9.9'",
        "config_json = '{\"a\":1}'",
        f"config_hash = '{'f' * 64}'",
        "generation = 7",
        "content_id = '{other_content}'",
        "created_at = '2030-01-01T00:00:00+00:00'",
    ],
)
def test_job_identity_is_immutable_even_before_finalization(
    conn, content_id, assignment
):
    other_content = insert_content(conn)
    job_id = insert_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE extraction_jobs SET "
            + assignment.replace("{other_content}", other_content)
            + " WHERE id = ?",
            (job_id,),
        )


def test_unfinished_job_state_can_still_change(conn, content_id):
    job_id = insert_job(conn, content_id)

    conn.execute(
        "UPDATE extraction_jobs SET status = 'processing', total_pages = 4 WHERE id = ?",
        (job_id,),
    )


def test_finalized_job_cannot_be_deleted(conn, content_id):
    job_id = finalized_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute("DELETE FROM extraction_jobs WHERE id = ?", (job_id,))

    assert conn.execute("SELECT COUNT(*) FROM page_extractions").fetchone()[0] == 2


def test_finalized_pages_cannot_be_updated(conn, content_id):
    job_id = finalized_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute(
            "UPDATE page_extractions SET text = 'tampered' WHERE job_id = ?", (job_id,)
        )

    texts = {
        row["text"]
        for row in conn.execute("SELECT text FROM page_extractions WHERE job_id = ?", (job_id,))
    }
    assert texts == {"text"}


def test_finalized_pages_cannot_be_claimed(conn, content_id):
    job_id = finalized_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute(
            """
            UPDATE page_extractions
            SET status = 'processing', processing_started_at = ?
            WHERE job_id = ? AND page_number = 1
            """,
            (LATER, job_id),
        )


def test_finalized_job_rejects_new_page_records(conn, content_id):
    job_id = finalized_job(conn, content_id, pages=2)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        insert_page(conn, job_id, 3, "pending")

    assert conn.execute("SELECT COUNT(*) FROM page_extractions").fetchone()[0] == 2


def test_finalized_pages_cannot_be_deleted(conn, content_id):
    job_id = finalized_job(conn, content_id)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute("DELETE FROM page_extractions WHERE job_id = ?", (job_id,))

    assert conn.execute("SELECT COUNT(*) FROM page_extractions").fetchone()[0] == 2


def test_page_cannot_be_moved_into_a_finalized_job(conn, content_id):
    finalized = finalized_job(conn, content_id)
    other_content = insert_content(conn)
    open_job = insert_job(conn, other_content, status="processing", total_pages=1)
    page_id = insert_page(conn, open_job, 1, "pending")

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute(
            "UPDATE page_extractions SET job_id = ?, page_number = 9 WHERE id = ?",
            (finalized, page_id),
        )


def test_page_cannot_be_moved_out_of_a_finalized_job(conn, content_id):
    finalized = finalized_job(conn, content_id)
    other_content = insert_content(conn)
    open_job = insert_job(conn, other_content, status="processing", total_pages=1)

    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute(
            "UPDATE page_extractions SET job_id = ?, page_number = 9 WHERE job_id = ?",
            (open_job, finalized),
        )


def test_pages_of_unfinished_jobs_remain_mutable(conn, content_id):
    job_id = insert_job(conn, content_id, status="processing", total_pages=1)
    page_id = insert_page(conn, job_id, 1, "pending")

    conn.execute(
        "UPDATE page_extractions SET status = 'processing', processing_started_at = ? "
        "WHERE id = ?",
        (NOW, page_id),
    )
    conn.execute("DELETE FROM page_extractions WHERE id = ?", (page_id,))
    insert_page(conn, job_id, 1, "pending")


def test_deleting_unfinished_job_still_cascades_to_pages(conn, content_id):
    job_id = insert_job(conn, content_id, status="processing", total_pages=1)
    insert_page(conn, job_id, 1, "pending")

    conn.execute("DELETE FROM extraction_jobs WHERE id = ?", (job_id,))

    assert conn.execute("SELECT COUNT(*) FROM page_extractions").fetchone()[0] == 0


def test_finalization_sees_page_changes_made_in_the_same_transaction(conn, content_id):
    """Validation happens inside the freezing statement, on current data."""
    job_id = make_job_with_pages(conn, content_id, ["succeeded", "succeeded"])

    # A page regresses just before the freeze: the freeze must see it.
    conn.execute(
        "UPDATE page_extractions SET status = 'pending', text = NULL, method = NULL "
        "WHERE job_id = ? AND page_number = 2",
        (job_id,),
    )

    with pytest.raises(sqlite3.IntegrityError, match="pending"):
        freeze(conn, job_id)
