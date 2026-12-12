class StorageError(Exception):
    """Base exception for file storage errors."""


class StorageIntegrityError(StorageError):
    """Stored content does not match its expected hash."""
    def __init__(self, content_hash : str) :
        self.content_hash = content_hash
        super().__init__(f"Storage Integrity Error{content_hash}")


class StoredFileNotFoundError(StorageError):
    """Requested content does not exist in storage."""
    def __init__(self, content_hash : str) :
        self.content_hash = content_hash
        super().__init__(f"File not found for {content_hash}")


class InvalidContentHashError(StorageError):
    """Supplied content hash is invalid."""
    def __init__(self, content_hash : str) :
        self.content_hash = content_hash
        super().__init__(f"Invalid content hash{content_hash}")