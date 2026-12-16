"""Provision a private AES-GCM key for an app-owned credential store."""
import os
from pathlib import Path
from tempfile import mkstemp

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def credential_cipher(path: Path, *, create: bool = False) -> AESGCM:
    try:
        with path.open("rb") as key_file:
            key = key_file.read(33)
    except FileNotFoundError:
        if not create:
            raise
        # Callers hold a SQLite write transaction while provisioning the key.
        key = AESGCM.generate_key(bit_length=256)
        descriptor, temporary_name = mkstemp(dir=path.parent, prefix=f".{path.stem}-")
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as key_file:
                key_file.write(key)
                key_file.flush()
                os.fsync(key_file.fileno())
            temporary.replace(path)
            if os.name == "posix":
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)
    if len(key) != 32:
        raise ValueError("Invalid key length")
    return AESGCM(key)
