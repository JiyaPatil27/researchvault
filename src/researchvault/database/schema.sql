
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
