from pathlib import Path
from typing import BinaryIO
import uuid

from researchvault.database.connection import get_connection
from researchvault.models.document import Document
from researchvault.models.document_contents import DocumentContent
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import DocumentNotFoundError
from researchvault.repositories.document_content_repository import DocumentContentRepository
from researchvault.repositories.document_repository import DocumentRepository
from researchvault.repositories.document_version_repository import DocumentVersionRepository
from researchvault.services.ingestion_result import IngestionResult
from researchvault.storage.file_storage import FileStorage


class DocumentIngestionService:

    def __init__(
            self,
            db_path : str | Path,
            file_storage: FileStorage,
    )-> None:
        self.db_path = Path(db_path)
        self.file_storage = file_storage

        self.document_repository = DocumentRepository(self.db_path)
        self.version_repository = DocumentVersionRepository(self.db_path)
        self.content_repository = DocumentContentRepository(self.db_path)

    @staticmethod
    def _validate_stream(stream : BinaryIO) -> None :
        if not callable(getattr(stream, "read", None)):
            raise TypeError("stream must provide a read() method")
        
    
    def ingest_document(self, filename: str, stream : BinaryIO) -> IngestionResult :
        document = Document(filename= filename)
        self._validate_stream(stream)

        stored_file = self.file_storage.put_stream(stream)
        
        content = DocumentContent(
            content_hash= stored_file.content_hash,
            storage_path= stored_file.storage_path
        )

        connection = get_connection(self.db_path)

        try : 
            connection.execute("BEGIN IMMEDIATE")

            persisted_content, content_created = (self.content_repository.create_content(
                content=content,
                connection= connection
            ))

            self.document_repository.create_document(
                document= document,
                connection= connection
            )

            version = DocumentVersion(
                document_id= document.id,
                content_id= persisted_content.id
            )

            self.version_repository.create_version(
                version, 
                
                connection=connection
            )
            connection.commit()

            return IngestionResult(
                document=document,
                content=persisted_content,
                version=version,
                content_reused=not content_created,
            )
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def ingest_new_version(self, document_id: uuid.UUID | str,stream: BinaryIO,) -> IngestionResult :

        self._validate_stream(stream)

        stored_file = self.file_storage.put_stream(stream)

        content = DocumentContent(
            content_hash=stored_file.content_hash,
            storage_path=stored_file.storage_path,
        )
        connection = get_connection(self.db_path)

        try :
            connection.execute("BEGIN IMMEDIATE")

            document = self.document_repository.get_document_by_id(
                document_id,
                connection=connection,
            )

            if document is None:
                raise DocumentNotFoundError(document_id)
            
            persisted_content, content_created = (
                self.content_repository.create_content(
                    content,
                    connection=connection,
                )
            )

            version = DocumentVersion(
                document_id=document.id,
                content_id=persisted_content.id,
            )

            self.version_repository.create_version(
                version,
                connection=connection,
            )

            connection.commit()

            return IngestionResult(
                document=document,
                content=persisted_content,
                version=version,
                content_reused=not content_created,
            )
        except BaseException:
            connection.rollback()
            raise

        finally:
            connection.close()
        
            


        




