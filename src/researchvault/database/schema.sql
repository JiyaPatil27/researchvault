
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
-- One row per unique combination of content, extractor and configuration.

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

    status TEXT NOT NULL
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),

    total_pages INTEGER
        CHECK (total_pages IS NULL OR total_pages >= 0),

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    UNIQUE (
        content_id,
        extractor_name,
        extractor_version,
        config_hash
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

