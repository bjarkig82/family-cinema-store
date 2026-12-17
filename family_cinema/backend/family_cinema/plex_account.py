"""Persistent state for one household Plex connection."""
import os
from pathlib import Path
from typing import Literal
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from pydantic import SecretStr
from sqlalchemy import CheckConstraint, LargeBinary, String, false, text, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .credentials import credential_cipher
from .db import Base

PlexStatus = Literal["disconnected", "connected", "reauthorization_required"]


class PlexAccount(Base):
    __tablename__ = "plex_account"
    __table_args__ = (CheckConstraint("id = 1", name="ck_plex_account_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[str] = mapped_column(String(32))
    token_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    reauthorization_required: Mapped[bool] = mapped_column(server_default=false())
    cast_profile_id: Mapped[str | None] = mapped_column(String(64))

    @property
    def status(self) -> PlexStatus:
        if self.reauthorization_required:
            return "reauthorization_required"
        return "connected" if self.token_ciphertext is not None else "disconnected"


class PlexCredentialError(RuntimeError):
    """The saved Plex credentials could not be read or written."""


def plex_client_id(session: Session) -> str:
    session.execute(text("BEGIN IMMEDIATE"))
    row = session.get(PlexAccount, 1)
    if row is None:
        row = PlexAccount(id=1, client_id=uuid4().hex)
        session.add(row)
    return row.client_id


def _binding(row: PlexAccount) -> bytes:
    return b"family-cinema:plex:account:v1\x00" + row.client_id.encode("ascii")


def read_plex_token(row: PlexAccount, data_dir: Path) -> SecretStr:
    payload = row.token_ciphertext
    if not payload:
        raise PlexCredentialError
    try:
        cipher = credential_cipher(data_dir / "plex.key")
        return SecretStr(cipher.decrypt(payload[:12], payload[12:], _binding(row)).decode("ascii"))
    except (InvalidTag, OSError, ValueError):
        raise PlexCredentialError from None


def save_plex_token(session: Session, data_dir: Path, row: PlexAccount, token: SecretStr) -> None:
    try:
        cipher = credential_cipher(data_dir / "plex.key", create=row.token_ciphertext is None)
        nonce = os.urandom(12)
        row.token_ciphertext = nonce + cipher.encrypt(
            nonce, token.get_secret_value().encode("ascii"), _binding(row),
        )
        row.reauthorization_required = False
    except (OSError, ValueError):
        raise PlexCredentialError from None


def expire_plex_token(session: Session, ciphertext: bytes) -> None:
    session.execute(update(PlexAccount).where(PlexAccount.token_ciphertext == ciphertext).values(
        token_ciphertext=None, reauthorization_required=True, cast_profile_id=None,
    ))
