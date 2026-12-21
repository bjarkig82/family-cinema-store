"""Persistent state for one household Jellyfin connection."""
import os
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from pydantic import SecretStr
from sqlalchemy import CheckConstraint, DateTime, LargeBinary, String, false, text, true, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .credentials import credential_cipher
from .db import Base

JellyfinStatus = Literal["disconnected", "connected", "reauthorization_required"]


class JellyfinAccount(Base):
    __tablename__ = "jellyfin_account"
    __table_args__ = (CheckConstraint("id = 1", name="ck_jellyfin_account_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String(32))
    server_url: Mapped[str | None] = mapped_column(String(2048))
    browser_url: Mapped[str | None] = mapped_column(String(2048))
    server_id: Mapped[str | None] = mapped_column(String(64))
    server_name: Mapped[str | None] = mapped_column(String(120))
    server_version: Mapped[str | None] = mapped_column(String(32))
    user_id: Mapped[str | None] = mapped_column(String(64))
    user_name: Mapped[str | None] = mapped_column(String(120))
    token_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    reauthorization_required: Mapped[bool] = mapped_column(server_default=false())
    administrator: Mapped[bool] = mapped_column(server_default=false())
    transcoding_allowed: Mapped[bool] = mapped_column(server_default=true())
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)

    @property
    def status(self) -> JellyfinStatus:
        if self.reauthorization_required:
            return "reauthorization_required"
        return "connected" if self.token_ciphertext is not None else "disconnected"


class JellyfinCredentialError(RuntimeError):
    """The saved Jellyfin credentials could not be read or written."""


def jellyfin_device_id(session: Session) -> str:
    session.execute(text("BEGIN IMMEDIATE"))
    row = session.get(JellyfinAccount, 1)
    if row is None:
        row = JellyfinAccount(id=1, device_id=uuid4().hex)
        session.add(row)
    return row.device_id


def _binding(row: JellyfinAccount) -> bytes:
    return b"family-cinema:jellyfin:account:v1\x00" + row.device_id.encode("ascii")


def read_jellyfin_token(row: JellyfinAccount, data_dir: Path) -> SecretStr:
    payload = row.token_ciphertext
    if not payload:
        raise JellyfinCredentialError
    try:
        cipher = credential_cipher(data_dir / "jellyfin.key")
        return SecretStr(cipher.decrypt(payload[:12], payload[12:], _binding(row)).decode("ascii"))
    except (InvalidTag, OSError, ValueError):
        raise JellyfinCredentialError from None


def save_jellyfin_token(session: Session, data_dir: Path, row: JellyfinAccount, token: SecretStr) -> None:
    try:
        cipher = credential_cipher(data_dir / "jellyfin.key", create=row.token_ciphertext is None)
        nonce = os.urandom(12)
        row.token_ciphertext = nonce + cipher.encrypt(
            nonce, token.get_secret_value().encode("ascii"), _binding(row),
        )
        row.reauthorization_required = False
    except (OSError, ValueError):
        raise JellyfinCredentialError from None


def expire_jellyfin_token(session: Session, ciphertext: bytes) -> None:
    session.execute(update(JellyfinAccount).where(JellyfinAccount.token_ciphertext == ciphertext).values(
        token_ciphertext=None, reauthorization_required=True,
    ))
