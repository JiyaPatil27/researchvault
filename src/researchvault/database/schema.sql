
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL CHECK (length(trim(filename)) > 0),
    active_version_id TEXT,

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    -- composite foreign keys : prevents logical document pointing to a document version that does not belong to that document
    FOREIGN KEY (id, active_version_id) 
        REFERENCES document_versions(document_id, id)
);

CREATE TABLE IF NOT EXISTS document_contents (
    id TEXT PRIMARY KEY,

    content_hash TEXT NOT NULL UNIQUE
        CHECK (
            length(content_hash) = 64
            AND content_hash NOT GLOB '*[^0-9a-fA-F]*'
        ),

    storage_path TEXT NOT NULL UNIQUE,

    status TEXT NOT NULL
        CHECK (status IN ('uploaded', 'processing', 'ready', 'failed')),

    processing_stage TEXT
        CHECK (
            processing_stage IS NULL
            OR processing_stage IN (
                'extraction',
                'chunking',
                'embedding',
                'indexing'
            )
        ),

    error_message TEXT,

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    CHECK (
        (status = 'uploaded'
            AND processing_stage IS NULL
            AND error_message IS NULL)

        OR

        (status = 'processing'
            AND processing_stage IS NOT NULL
            AND error_message IS NULL)

        OR

        (status = 'ready'
            AND processing_stage IS NULL
            AND error_message IS NULL)

        OR

        (status = 'failed'
            AND processing_stage IS NOT NULL
            AND error_message IS NOT NULL
            AND length(trim(error_message)) > 0)
    )
);

CREATE TABLE IF NOT EXISTS document_versions (
    id TEXT PRIMARY KEY,

    document_id TEXT NOT NULL,
    content_id TEXT NOT NULL,

    created_at TEXT NOT NULL,
    superseded_at TEXT,

    UNIQUE (document_id, id),

    FOREIGN KEY (document_id)
        REFERENCES documents(id)
        ON DELETE CASCADE,
        --removes a document's versions when that logical document is deleted. Before deleting a document with an active version, our repository must first clear its active pointer.

    FOREIGN KEY (content_id)
        REFERENCES document_contents(id)
        ON DELETE RESTRICT
        -- prevents deleting content while versions still reference it.
);

CREATE INDEX IF NOT EXISTS idx_document_versions_document_id
    ON document_versions(document_id);

CREATE INDEX IF NOT EXISTS idx_document_versions_content_id
    ON document_versions(content_id);

CREATE INDEX IF NOT EXISTS idx_documents_active_version_id
    ON documents(active_version_id);

CREATE INDEX IF NOT EXISTS idx_document_contents_status
    ON document_contents(status);

--Notes :
-- The important question is: what happens when the identity of a record depends on more than one column? :
--      That's where composite keys become useful : A composite key is a key made up of two or more columns that collectively identify a row.

-- Extraction persistence
-- One row per generation of a unique (content, extractor, version, config)
-- identity. A generation is mutable until finalized_at is set; after that it
-- is permanently immutable (enforced by the triggers further down).
--
-- status      : execution state of the latest processing pass
--               (completed = a pass finished, failed = the attempt failed).
-- finalized_at: whether the result is frozen. Independent of status.
-- run_token   : fencing token of the run that currently owns the job.
--               NULL when no run is active.

CREATE TABLE IF NOT EXISTS extraction_jobs (
    id TEXT PRIMARY KEY,

    content_id TEXT NOT NULL,

    extractor_name TEXT NOT NULL
        CHECK (length(trim(extractor_name)) > 0),

    extractor_version TEXT NOT NULL
        CHECK (length(trim(extractor_version)) > 0),

    config_json TEXT NOT NULL
        CHECK (json_valid(config_json) AND json_type(config_json) = 'object'),
        --ensure configuration is valid JSON representing an object

    config_hash TEXT NOT NULL
        CHECK (
            length(config_hash) = 64
            AND config_hash NOT GLOB '*[^0-9a-f]*'
        ),

    generation INTEGER NOT NULL DEFAULT 1
        CHECK (generation >= 1),

    status TEXT NOT NULL
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),

    total_pages INTEGER
        CHECK (total_pages IS NULL OR total_pages >= 0),

    run_token TEXT,
    run_claimed_at TEXT,

    finalized_at TEXT,
    finalization_reason TEXT,

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    UNIQUE (
        content_id,
        extractor_name,
        extractor_version,
        config_hash,
        generation
    ),

    -- a claim is either complete or absent
    CHECK ((run_token IS NULL) = (run_claimed_at IS NULL)),

    -- a frozen result holds no claim and is in a terminal job status
    CHECK (
        finalized_at IS NULL
        OR (run_token IS NULL AND status IN ('completed', 'failed'))
    ),

    -- a reason only exists for a finalized job, and is never blank
    CHECK (
        finalization_reason IS NULL
        OR (finalized_at IS NOT NULL AND length(trim(finalization_reason)) > 0)
    ),

    FOREIGN KEY (content_id)
        REFERENCES document_contents(id)
        ON DELETE RESTRICT
);


-- One row per page within an extraction job.

CREATE TABLE IF NOT EXISTS page_extractions (
    id TEXT PRIMARY KEY,

    job_id TEXT NOT NULL,

    page_number INTEGER NOT NULL
        CHECK (page_number >= 1),

    status TEXT NOT NULL
        CHECK (
            status IN (
                'pending',
                'processing',
                'succeeded',
                'retryable_failure',
                'permanent_failure',
                'needs_ocr'
            )
        ),

    text TEXT,
    method TEXT
        CHECK (method IS NULL OR length(trim(method)) > 0),

    error_type TEXT,
    error_message TEXT,

    attempt_count INTEGER NOT NULL DEFAULT 0
        CHECK (attempt_count >= 0),

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    processing_started_at TEXT,

    UNIQUE (job_id, page_number),

    CHECK (
        (
            status IN ('retryable_failure', 'permanent_failure')
            AND error_type IS NOT NULL
            AND length(trim(error_type)) > 0
            AND error_message IS NOT NULL
            AND length(trim(error_message)) > 0
        )
        OR
        (
            status NOT IN ('retryable_failure', 'permanent_failure')
            AND error_type IS NULL
            AND error_message IS NULL
        )
    ),

    FOREIGN KEY (job_id)
        REFERENCES extraction_jobs(id)
        ON DELETE CASCADE
);


CREATE INDEX IF NOT EXISTS idx_extraction_jobs_content_id
    ON extraction_jobs(content_id);

CREATE INDEX IF NOT EXISTS idx_extraction_jobs_status
    ON extraction_jobs(status);

CREATE INDEX IF NOT EXISTS idx_page_extractions_job_id
    ON page_extractions(job_id);

CREATE INDEX IF NOT EXISTS idx_page_extractions_status
    ON page_extractions(status);

-- At most one unfinished generation per extraction identity. Together with
-- the UNIQUE (..., generation) constraint this stops concurrent callers from
-- allocating conflicting generations or two open generations.
CREATE UNIQUE INDEX IF NOT EXISTS uq_extraction_jobs_one_unfinished
    ON extraction_jobs(
        content_id,
        extractor_name,
        extractor_version,
        config_hash
    )
    WHERE finalized_at IS NULL;


-- Immutability of finalized extraction generations.
--
-- These triggers are the enforcement point; the repositories translate their
-- error messages into typed exceptions and must not re-implement the rules.
-- Error message prefixes are part of that contract.

-- Identity never changes, finalized or not.
CREATE TRIGGER IF NOT EXISTS trg_extraction_jobs_identity_immutable
BEFORE UPDATE OF
    id, content_id, extractor_name, extractor_version,
    config_json, config_hash, generation, created_at
ON extraction_jobs
WHEN NEW.id IS NOT OLD.id
  OR NEW.content_id IS NOT OLD.content_id
  OR NEW.extractor_name IS NOT OLD.extractor_name
  OR NEW.extractor_version IS NOT OLD.extractor_version
  OR NEW.config_json IS NOT OLD.config_json
  OR NEW.config_hash IS NOT OLD.config_hash
  OR NEW.generation IS NOT OLD.generation
  OR NEW.created_at IS NOT OLD.created_at
BEGIN
    SELECT RAISE(ABORT, 'extraction job identity is immutable');
END;

-- A job is never created already frozen.
CREATE TRIGGER IF NOT EXISTS trg_extraction_jobs_insert_unfinalized
BEFORE INSERT ON extraction_jobs
WHEN NEW.finalized_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'extraction job cannot be created finalized');
END;

-- Once finalized, no column of the job can change and the job cannot be deleted
-- (deleting it would also cascade into its frozen pages).
CREATE TRIGGER IF NOT EXISTS trg_extraction_jobs_finalized_no_update
BEFORE UPDATE ON extraction_jobs
WHEN OLD.finalized_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'extraction job is finalized');
END;

CREATE TRIGGER IF NOT EXISTS trg_extraction_jobs_finalized_no_delete
BEFORE DELETE ON extraction_jobs
WHEN OLD.finalized_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'extraction job is finalized');
END;

-- Freezing a job validates its pages inside the same statement, so a page
-- cannot change between validation and finalization.
--   normal finalization (no reason): every page is succeeded,
--       permanent_failure or needs_ocr, and the page set is complete.
--   manual finalization (reason given): retryable failures may remain, but
--       never pending or processing pages.
--   a failed result (document never opened) requires a reason and no page count.
CREATE TRIGGER IF NOT EXISTS trg_extraction_jobs_validate_finalization
BEFORE UPDATE OF finalized_at ON extraction_jobs
WHEN OLD.finalized_at IS NULL AND NEW.finalized_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'cannot finalize extraction job: pages are still processing')
    WHERE EXISTS (
        SELECT 1 FROM page_extractions
        WHERE job_id = NEW.id AND status = 'processing'
    );

    SELECT RAISE(ABORT, 'cannot finalize extraction job: pages are still pending')
    WHERE EXISTS (
        SELECT 1 FROM page_extractions
        WHERE job_id = NEW.id AND status = 'pending'
    );

    SELECT RAISE(ABORT, 'cannot finalize extraction job: retryable failures require an explicit finalization reason')
    WHERE NEW.finalization_reason IS NULL
      AND EXISTS (
        SELECT 1 FROM page_extractions
        WHERE job_id = NEW.id AND status = 'retryable_failure'
      );

    SELECT RAISE(ABORT, 'cannot finalize extraction job: a failed result requires a reason and no page count')
    WHERE NEW.status = 'failed'
      AND (NEW.finalization_reason IS NULL OR NEW.total_pages IS NOT NULL);

    SELECT RAISE(ABORT, 'cannot finalize extraction job: normal finalization requires a completed job')
    WHERE NEW.finalization_reason IS NULL AND NEW.status <> 'completed';

    SELECT RAISE(ABORT, 'cannot finalize extraction job: page records are incomplete')
    WHERE NEW.status = 'completed'
      AND (
        NEW.total_pages IS NULL
        OR (SELECT COUNT(*) FROM page_extractions WHERE job_id = NEW.id)
           <> NEW.total_pages
      );
END;

-- Pages of a finalized job can be neither added, changed, moved nor removed.
CREATE TRIGGER IF NOT EXISTS trg_page_extractions_finalized_no_insert
BEFORE INSERT ON page_extractions
WHEN EXISTS (
    SELECT 1 FROM extraction_jobs
    WHERE id = NEW.job_id AND finalized_at IS NOT NULL
)
BEGIN
    SELECT RAISE(ABORT, 'extraction job is finalized');
END;

CREATE TRIGGER IF NOT EXISTS trg_page_extractions_finalized_no_update
BEFORE UPDATE ON page_extractions
WHEN EXISTS (
    SELECT 1 FROM extraction_jobs
    WHERE id IN (OLD.job_id, NEW.job_id) AND finalized_at IS NOT NULL
)
BEGIN
    SELECT RAISE(ABORT, 'extraction job is finalized');
END;

CREATE TRIGGER IF NOT EXISTS trg_page_extractions_finalized_no_delete
BEFORE DELETE ON page_extractions
WHEN EXISTS (
    SELECT 1 FROM extraction_jobs
    WHERE id = OLD.job_id AND finalized_at IS NOT NULL
)
BEGIN
    SELECT RAISE(ABORT, 'extraction job is finalized');
END;


-- Schema version. Databases created before versioning existed are upgraded
-- by researchvault.database.migrations before this script runs.
PRAGMA user_version = 2;

