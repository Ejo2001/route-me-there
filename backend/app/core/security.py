"""Argon2 password hashing, JWT session tokens, Fernet encryption and API key hashing."""
from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import hmac
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

API_KEY_PREFIX = "rmt-sk-"
API_KEY_RANDOM_LENGTH = 40
DISPLAY_PREFIX_LENGTH = 8
JWT_ALGORITHM = "HS256"

_password_hasher = PasswordHasher()
# Argon2 is slow on purpose (tens of ms and 64 MiB per hash). Request handlers run it on these threads: off the event
# loop that serves both listeners (a burst of logins would otherwise stall /v1), and never more than this many at
# once, so a flood cannot exhaust memory or starve the default executor (DNS lookups of upstream connections).
ARGON2_WORKERS = 2
_argon2_pool = ThreadPoolExecutor(max_workers=ARGON2_WORKERS, thread_name_prefix="rmt-argon2")


# ---------------------------------------------------------------------------
# Secret key management
# ---------------------------------------------------------------------------
def load_or_create_secret_key(secret_file: Path, provided: str | None = None) -> str:
    """Return the application secret, generating and persisting one if necessary."""
    if provided:
        return provided
    if secret_file.is_file():
        value = secret_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(48)
    write_private_file(secret_file, value.encode("utf-8"))
    return value


def write_private_file(path: Path, data: bytes) -> None:
    """Write a file only its owner may read (0600) from the first byte on: created with that mode rather than chmod-ed
    once the secret is already on disk with the umask's mode."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.chmod(path, 0o600)  # a file that already existed keeps its old mode through os.open
    except OSError:  # pragma: no cover - platform without POSIX modes
        pass
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


# ---------------------------------------------------------------------------
# Passwords (Argon2)
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def hash_password_async(password: str) -> str:
    """`hash_password` for request handlers: runs on the Argon2 threads, never on the event loop."""
    return await asyncio.get_running_loop().run_in_executor(_argon2_pool, hash_password, password)


@functools.cache
def _decoy_hash() -> str:
    return hash_password(secrets.token_urlsafe(32))


def _verify_or_decoy(password: str, password_hash: str | None) -> bool:
    return verify_password(password, password_hash or _decoy_hash()) and password_hash is not None


async def verify_password_async(password: str, password_hash: str | None) -> bool:
    """`verify_password` for request handlers: runs on the Argon2 threads, never on the event loop. `None` (no such
    account) is checked against a decoy hash and never matches, so it takes as long as a wrong password and the
    response time does not tell which usernames exist."""
    return await asyncio.get_running_loop().run_in_executor(_argon2_pool, _verify_or_decoy, password, password_hash)


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _password_hasher.check_needs_rehash(password_hash)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# JWT session tokens
# ---------------------------------------------------------------------------
def create_session_token(secret: str, user_id: int, username: str, expires_minutes: int, epoch: int = 0, ref: str | None = None) -> str:
    """`epoch` is the account's `User.session_epoch`: once it moves on (logout, password change or reset,
    deactivation) the token is refused, however long it still has to run. `ref` is the account's `identity_ref`: the
    token belongs to that account, not to whichever account later gets its id."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "username": username,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
        "type": "session",
        "sep": epoch,
    }
    if ref is not None:
        payload["ref"] = ref
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_session_token(secret: str, token: str) -> dict:
    """Decode and validate a session token. Raises jwt.PyJWTError on failure."""
    payload = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    if payload.get("type") != "session":
        raise jwt.InvalidTokenError("wrong token type")
    return payload


def create_kiosk_token(secret: str, passcode_version: str, expires_minutes: int) -> str:
    """Read-only kiosk session: no user behind it, only valid for the kiosk topology endpoints and only while
    the passcode it was unlocked with (`passcode_version`) is still the current one."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "kiosk",
        "pcv": passcode_version,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
        "type": "kiosk",
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_kiosk_token(secret: str, token: str) -> dict:
    payload = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    if payload.get("type") != "kiosk":
        raise jwt.InvalidTokenError("wrong token type")
    return payload


# ---------------------------------------------------------------------------
# First-run setup code
# ---------------------------------------------------------------------------
def setup_code(secret: str) -> str:
    """The code the first-run wizard asks for, printed in the log at start-up while no account exists: only someone
    who can read that log claims a fresh instance, however reachable its admin port is. Derived from the application
    secret, so every replica and every restart prints the same one. 80 bits, grouped for typing (ABCD-EFGH-JKLM-NPQR)."""
    digest = hmac.new(secret.encode("utf-8"), b"rmt-setup-code-v1", hashlib.sha256).digest()
    chars = base64.b32encode(digest).decode("ascii")[:16]
    return "-".join(chars[i : i + 4] for i in range(0, 16, 4))


def setup_code_matches(secret: str, given: str) -> bool:
    """Case, spaces and dashes do not matter: the code is copied from a log line."""

    def canonical(code: str) -> bytes:
        return "".join(ch for ch in code.upper() if ch.isalnum()).encode("utf-8")

    return hmac.compare_digest(canonical(given), canonical(setup_code(secret)))


# ---------------------------------------------------------------------------
# Fernet encryption for upstream credentials
# ---------------------------------------------------------------------------
def derive_fernet_key(secret: str) -> bytes:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"rmt-fernet-v1")
    return base64.urlsafe_b64encode(hkdf.derive(secret.encode("utf-8")))


class SecretBox:
    """Encrypts/decrypts upstream API keys and webhook tokens."""

    def __init__(self, secret: str):
        self._fernet = Fernet(derive_fernet_key(secret))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("unable to decrypt stored secret (RMT_SECRET_KEY changed?)") from exc


# ---------------------------------------------------------------------------
# Client API keys
# ---------------------------------------------------------------------------
def generate_api_key() -> tuple[str, str]:
    """Return (raw_key, display_prefix)."""
    random_part = secrets.token_urlsafe(API_KEY_RANDOM_LENGTH)[:API_KEY_RANDOM_LENGTH]
    raw = f"{API_KEY_PREFIX}{random_part}"
    return raw, random_part[:DISPLAY_PREFIX_LENGTH]


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def display_api_key(prefix: str) -> str:
    return f"{API_KEY_PREFIX}{prefix}…"
