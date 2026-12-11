import uuid


class ResearchVaultError(Exception):
    """Base exception for all application errors."""


class DocumentNotFoundError(ResearchVaultError):
    """Raised when a requested document does not exist in the database."""

    def __init__(self, document_id: uuid.UUID | str) -> None:
        self.document_id = document_id
        super().__init__(f"Document not found: {document_id}")

class ContentNotFoundError(ResearchVaultError) :
    """Raised when a requested content does not exist in the database."""

    def __init__(self, content_id: uuid.UUID | str) -> None:
        self.content_id = content_id
        super().__init__(f"Content not found: {content_id}")

class DocumentVersionNotFoundError(ResearchVaultError):
    """Raised when a requested document version does not exist in the database."""

    def __init__(self, version : uuid.UUID | str) -> None :
        self.version = version
        super().__init__(f"Document version not found : {version}")


class VersionActivationError(Exception):
    """Base exception for version activation failures."""


class VersionNotReadyError(VersionActivationError):
    """Raised when the target version's content is not ready."""


class VersionAlreadySupersededError(VersionActivationError):
    """Raised when attempting to activate a superseded version."""


class VersionOwnershipError(VersionActivationError):
    """Raised when a version does not belong to the specified document."""



