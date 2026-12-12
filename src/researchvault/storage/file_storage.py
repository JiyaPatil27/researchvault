from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import tempfile
from typing import BinaryIO

from researchvault.storage.exceptions import InvalidContentHashError, StorageIntegrityError, StoredFileNotFoundError


@dataclass(frozen=True)
class StoredFile:
    content_hash: str
    storage_path: Path


class FileStorage :

    def __init__(self, storage_dir: str | Path, shard_depth = 1, shard_width = 2 ):
        self.storage_dir = Path(storage_dir)
        self.shard_depth = shard_depth
        self.shard_width = shard_width
        self.storage_dir.mkdir(parents=True, exist_ok=True)

        if shard_depth < 1 or shard_width < 1:
            raise ValueError("Sharding depth and width must be positive")

        if shard_depth * shard_width >= 64:
            raise ValueError("Sharding configuration is too large")


    def path_for(self, digest : str) -> Path :
        digest = digest.lower()
        min_len = self.shard_width * self.shard_depth
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest) or len(digest) <= min_len: 
            raise InvalidContentHashError(digest)
        
        parts =[
            digest[i * self.shard_width : (i + 1) * self.shard_width]
            for i in range(self.shard_depth)
        ]
        return self.storage_dir.joinpath(*parts, digest)
    
    
    def put_stream(self, stream : BinaryIO, chunk_size : int = 1024 * 1024) -> StoredFile:
        if not isinstance(chunk_size, int) or isinstance(chunk_size, bool) or chunk_size <= 0:
            raise ValueError("chunk_size must be a positive integer")
        
        
        hasher = hashlib.sha256()
        tmp_path: Path | None = None
       
        try :
            with tempfile.NamedTemporaryFile(
                dir=self.storage_dir,
                delete=False
            ) as tmp:
                
                tmp_path = Path(tmp.name)
                while chunk := stream.read(chunk_size):
                    hasher.update(chunk) #processes bytes for hashing.
                    tmp.write(chunk)    #writes those same bytes into temporary file
                tmp.flush()
                os.fsync(tmp.fileno())
            

            digest = hasher.hexdigest()
            dest = self.path_for(digest)
            dest.parent.mkdir(parents=True, exist_ok=True)

            if dest.exists():
                if not self.verify(digest):
                    raise StorageIntegrityError(digest)

                tmp_path.unlink(missing_ok=True)
            else:
                os.replace(tmp_path, dest)
            
            return StoredFile(
            content_hash=digest,
            storage_path=dest
             )
        
        except BaseException:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
    
    
    def store_bytes(self, content: bytes) -> StoredFile:
        from io import BytesIO
        return self.put_stream(BytesIO(content))

    def read_bytes(self, content_hash: str) -> bytes:
        path = self.path_for(content_hash)

        try:
            content = path.read_bytes()

        except FileNotFoundError:
            raise StoredFileNotFoundError(content_hash)

        if hashlib.sha256(content).hexdigest() != content_hash.lower():
            raise StorageIntegrityError(content_hash)

        return content
    
    def exists(self, digest: str) -> bool:
        return self.path_for(digest).is_file()
    
    def verify(self, digest: str, chunk_size: int = 1024 * 1024) -> bool:
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        path = self.path_for(digest)
        hasher = hashlib.sha256()

        try:
            with path.open("rb") as f:
                while chunk := f.read(chunk_size):
                    hasher.update(chunk)
        except FileNotFoundError:
            raise StoredFileNotFoundError(digest)

        return hasher.hexdigest() == digest.lower()