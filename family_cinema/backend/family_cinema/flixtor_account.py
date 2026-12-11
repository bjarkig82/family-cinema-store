"""Singleton Flixtor settings and backend-only credential access."""
from datetime import UTC, datetime
from hashlib import sha256
import os
from pathlib import Path
from tempfile import mkstemp
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, StrictBool, field_validator
from sqlalchemy import CheckConstraint, DateTime, LargeBinary, String, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base


class FlixtorAccount(Base):
    __tablename__ = "flixtor_account"
    __table_args__ = (CheckConstraint("id = 1", name="ck_flixtor_account_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool]
    email: Mapped[str] = mapped_column(String(254))
    password_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    last_successful_connection_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FlixtorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool
    email: EmailStr | None = Field(default=None, max_length=254)
    password: SecretStr = Field(default=SecretStr(""), max_length=1024)

    @field_validator("password")
    @classmethod
    def validate_password(cls, password: SecretStr) -> SecretStr:
        try:
            password.get_secret_value().encode("utf-8")
        except UnicodeError:
            raise ValueError("Password must be valid UTF-8") from None
        return password


class FlixtorSettings(BaseModel):
    enabled: bool = False
    email: str | None = None
    password_saved: bool = False
    status: Literal["disabled", "unverified"] = "disabled"
    last_successful_connection_at: datetime | None = None
    can_manage: bool
    credential_revision: str | None = None


class FlixtorCredentialError(RuntimeError):
    """The local key or ciphertext could not be used safely."""


class FlixtorSettingsError(ValueError):
    """The requested change would leave an incomplete account."""


class FlixtorRevisionError(ValueError):
    """The credential pair has changed since the settings were loaded."""


def _credential_revision(account: FlixtorAccount | None) -> str:
    # Each encrypted replacement uses a fresh nonce. The opaque tag survives a
    # restart and stays stable across enable-only writes without a schema change.
    return f'"{sha256(account.password_ciphertext).hexdigest()}"' if account else '"none"'


def public_settings(account: FlixtorAccount | None) -> FlixtorSettings:
    if account is None:
        return FlixtorSettings(can_manage=True, credential_revision=_credential_revision(None))
    last_success = account.last_successful_connection_at
    return FlixtorSettings(
        enabled=account.enabled, email=account.email, password_saved=True,
        status="unverified" if account.enabled else "disabled", can_manage=True,
        last_successful_connection_at=last_success.replace(tzinfo=UTC) if last_success else None,
        credential_revision=_credential_revision(account),
    )


def _cipher(data_dir: Path, *, create: bool = False) -> AESGCM:
    path = data_dir / "flixtor.key"
    try:
        try:
            with path.open("rb") as key_file:
                key = key_file.read(33)
        except FileNotFoundError:
            if not create:
                raise
            # The SQLite write transaction serializes all account writers before
            # provisioning the key. Publish only a complete, flushed key file.
            key = AESGCM.generate_key(bit_length=256)
            descriptor, temporary_name = mkstemp(dir=data_dir, prefix=".flixtor-")
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "wb") as key_file:
                    key_file.write(key)
                    key_file.flush()
                    os.fsync(key_file.fileno())
                temporary.replace(path)
                if os.name == "posix":
                    directory = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
            finally:
                temporary.unlink(missing_ok=True)
        if len(key) != 32:
            raise ValueError("Invalid key length")
        return AESGCM(key)
    except (OSError, ValueError):
        raise FlixtorCredentialError("Flixtor credential storage is unavailable.") from None


def _associated_data(email: str) -> bytes:
    return b"family-cinema:flixtor:password:v1\x00" + email.encode("utf-8")


def _decrypt(cipher: AESGCM, account: FlixtorAccount) -> SecretStr:
    payload = account.password_ciphertext
    try:
        return SecretStr(cipher.decrypt(payload[:12], payload[12:], _associated_data(account.email)).decode("utf-8"))
    except (InvalidTag, ValueError):
        raise FlixtorCredentialError("Flixtor credential storage is unavailable.") from None


def load_flixtor_credentials(session: Session, data_dir: Path) -> tuple[str, SecretStr] | None:
    """Return credentials only for an enabled account. Call from trusted backend code."""
    account = session.get(FlixtorAccount, 1)
    if account is None or not account.enabled:
        return None
    return account.email, _decrypt(_cipher(data_dir), account)


def save_flixtor_settings(
    session: Session, data_dir: Path, update: FlixtorUpdate, expected_revision: str | None,
) -> FlixtorSettings:
    session.execute(text("BEGIN IMMEDIATE"))
    account = session.get(FlixtorAccount, 1)
    password = update.password.get_secret_value()
    if "email" in update.model_fields_set or password:
        if expected_revision != _credential_revision(account):
            raise FlixtorRevisionError
        if not update.email:
            raise FlixtorSettingsError("Enter a Flixtor email address.")
        if not password and (account is None or update.email != account.email):
            raise FlixtorSettingsError("Enter a Flixtor password for this email address.")
        if password:
            cipher = _cipher(data_dir, create=account is None)
            if account is None:
                account = FlixtorAccount(id=1)
                session.add(account)
            else:
                _decrypt(cipher, account)
            nonce = os.urandom(12)
            account.password_ciphertext = nonce + cipher.encrypt(
                nonce, password.encode("utf-8"), _associated_data(update.email),
            )
            account.email = update.email
            account.last_successful_connection_at = None
    if account is None:
        if update.enabled:
            raise FlixtorSettingsError("Enter a Flixtor email address and password.")
        return public_settings(None)
    account.enabled = update.enabled
    return public_settings(account)


def remove_flixtor_settings(session: Session, expected_revision: str | None) -> None:
    session.execute(text("BEGIN IMMEDIATE"))
    account = session.get(FlixtorAccount, 1)
    if expected_revision != _credential_revision(account):
        raise FlixtorRevisionError
    if account is not None:
        session.delete(account)
