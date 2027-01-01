"""Shared file I/O helpers for atomic JSON writes and chunked SHA-256 hashing."""

import hashlib
import json
import os
import tempfile
from pathlib import Path


def atomic_write_json(path, payload):
    """Write JSON atomically via temp file, fsync, and replace; return ``payload``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return payload


def file_sha256(path):
    """Return the SHA-256 hex digest of ``path``, read in 64 KiB chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
