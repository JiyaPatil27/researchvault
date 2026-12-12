
import hashlib
import io
from pathlib import Path

import pytest

from researchvault.storage.file_storage import FileStorage, StoredFile
from researchvault.storage.exceptions import (
    InvalidContentHashError,
    StorageIntegrityError,
    StoredFileNotFoundError,
)


@pytest.fixture
def storage(tmp_path):
    return FileStorage(tmp_path / "storage")


# --------------------------------------------------
# Initialization
# --------------------------------------------------

def test_storage_directory_is_created(tmp_path):
    storage_dir = tmp_path / "nested" / "storage"

    FileStorage(storage_dir)

    assert storage_dir.exists()
    assert storage_dir.is_dir()


def test_storage_accepts_string_path(tmp_path):
    storage_dir = str(tmp_path / "storage")

    storage = FileStorage(storage_dir)

    assert storage.storage_dir == Path(storage_dir)


def test_invalid_sharding_configuration(tmp_path):
    with pytest.raises(ValueError):
        FileStorage(tmp_path / "storage", shard_depth=0)

    with pytest.raises(ValueError):
        FileStorage(tmp_path / "storage", shard_width=0)

    with pytest.raises(ValueError):
        FileStorage(tmp_path / "storage", shard_depth=32, shard_width=2)


# --------------------------------------------------
# Path generation
# --------------------------------------------------

def test_path_for_generates_sharded_path(storage):
    digest = hashlib.sha256(b"hello").hexdigest()

    path = storage.path_for(digest)

    assert path == storage.storage_dir / digest[:2] / digest


def test_path_for_normalizes_uppercase_hash(storage):
    digest = hashlib.sha256(b"hello").hexdigest()

    path = storage.path_for(digest.upper())

    assert path == storage.path_for(digest)


@pytest.mark.parametrize(
    "invalid_hash",
    [
        "",
        "abc",
        "g" * 64,
        "a" * 63,
        "a" * 65,
        "../" + "a" * 64,
    ],
)
def test_path_for_rejects_invalid_hash(storage, invalid_hash):
    with pytest.raises(InvalidContentHashError):
        storage.path_for(invalid_hash)


# --------------------------------------------------
# Storing content
# --------------------------------------------------

def test_store_bytes_returns_stored_file(storage):
    content = b"Hello ResearchVault"

    result = storage.store_bytes(content)

    expected_hash = hashlib.sha256(content).hexdigest()

    assert isinstance(result, StoredFile)
    assert result.content_hash == expected_hash
    assert result.storage_path.exists()
    assert result.storage_path.read_bytes() == content


def test_store_empty_bytes(storage):
    result = storage.store_bytes(b"")

    assert result.content_hash == hashlib.sha256(b"").hexdigest()
    assert result.storage_path.exists()
    assert result.storage_path.read_bytes() == b""


def test_storing_same_content_reuses_existing_file(storage):
    content = b"Same PDF content"

    first = storage.store_bytes(content)
    second = storage.store_bytes(content)

    assert first.content_hash == second.content_hash
    assert first.storage_path == second.storage_path

    stored_files = [
        path for path in storage.storage_dir.rglob("*")
        if path.is_file()
    ]

    assert len(stored_files) == 1


def test_storing_different_content_creates_different_files(storage):
    first = storage.store_bytes(b"Document A")
    second = storage.store_bytes(b"Document B")

    assert first.content_hash != second.content_hash
    assert first.storage_path != second.storage_path
    assert first.storage_path.exists()
    assert second.storage_path.exists()


def test_store_stream_processes_content_in_chunks(storage):
    content = b"A" * 10000
    stream = io.BytesIO(content)

    result = storage.put_stream(stream, chunk_size=128)

    assert result.content_hash == hashlib.sha256(content).hexdigest()
    assert result.storage_path.read_bytes() == content


def test_store_stream_rejects_non_binary_stream(storage):
    class InvalidStream:
        def read(self, size=-1):
            return "not bytes"

    with pytest.raises(TypeError):
        storage.put_stream(InvalidStream())

    assert list(storage.storage_dir.rglob("tmp*")) == []


@pytest.mark.parametrize("chunk_size", [0, -1, 1.5, True, "100"])
def test_store_stream_rejects_invalid_chunk_size(storage, chunk_size):
    with pytest.raises(ValueError):
        storage.put_stream(io.BytesIO(b"hello"), chunk_size=chunk_size)


# --------------------------------------------------
# Reading content
# --------------------------------------------------

def test_read_bytes_returns_original_content(storage):
    content = b"Original PDF content"

    stored = storage.store_bytes(content)

    result = storage.read_bytes(stored.content_hash)

    assert result == content


def test_read_bytes_raises_when_file_does_not_exist(storage):
    digest = hashlib.sha256(b"missing").hexdigest()

    with pytest.raises(StoredFileNotFoundError):
        storage.read_bytes(digest)


def test_read_bytes_detects_corrupted_content(storage):
    content = b"Original content"
    stored = storage.store_bytes(content)

    stored.storage_path.write_bytes(b"Modified content")

    with pytest.raises(StorageIntegrityError):
        storage.read_bytes(stored.content_hash)


# --------------------------------------------------
# Existence checks
# --------------------------------------------------

def test_exists_returns_true_for_existing_file(storage):
    stored = storage.store_bytes(b"Existing content")

    assert storage.exists(stored.content_hash) is True


def test_exists_returns_false_for_missing_file(storage):
    digest = hashlib.sha256(b"missing").hexdigest()

    assert storage.exists(digest) is False


# --------------------------------------------------
# Integrity verification
# --------------------------------------------------

def test_verify_returns_true_for_valid_file(storage):
    stored = storage.store_bytes(b"Valid content")

    assert storage.verify(stored.content_hash) is True


def test_verify_returns_false_for_corrupted_file(storage):
    stored = storage.store_bytes(b"Original content")

    stored.storage_path.write_bytes(b"Corrupted content")

    assert storage.verify(stored.content_hash) is False


def test_verify_raises_when_file_is_missing(storage):
    digest = hashlib.sha256(b"missing").hexdigest()

    with pytest.raises(StoredFileNotFoundError):
        storage.verify(digest)


def test_verify_rejects_invalid_chunk_size(storage):
    stored = storage.store_bytes(b"Some content")

    with pytest.raises(ValueError):
        storage.verify(stored.content_hash, chunk_size=0)


# --------------------------------------------------
# Existing destination integrity
# --------------------------------------------------

def test_store_detects_corrupted_existing_destination(storage):
    content = b"Original content"
    digest = hashlib.sha256(content).hexdigest()

    destination = storage.path_for(digest)
    destination.parent.mkdir(parents=True, exist_ok=True)

    # Simulate corruption of an existing stored file.
    destination.write_bytes(b"Corrupted content")

    with pytest.raises(StorageIntegrityError):
        storage.store_bytes(content)

    # The corrupted destination must not be silently overwritten.
    assert destination.read_bytes() == b"Corrupted content"


# --------------------------------------------------
# Failure cleanup
# --------------------------------------------------

def test_failed_write_cleans_up_temporary_file(storage, monkeypatch):
    def fail_fsync(fd):
        raise OSError("Simulated disk failure")

    monkeypatch.setattr("researchvault.storage.file_storage.os.fsync", fail_fsync)

    with pytest.raises(OSError, match="Simulated disk failure"):
        storage.store_bytes(b"Some content")

    files = [
        path for path in storage.storage_dir.rglob("*")
        if path.is_file()
    ]

    assert files == []
