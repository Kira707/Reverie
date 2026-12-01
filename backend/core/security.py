"""Authentication, CSRF, invite hashing, and AES-256-GCM BYOK encryption."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.core.errors import AuthError, PermissionDeniedError, ValidationError

_password_hasher = PasswordHasher()
_GCM_NONCE_LEN = 12


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValidationError("Password must be at least 8 characters long")
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def hash_invite_code(raw_code: str) -> str:
    normalized = raw_code.strip()
    if not normalized:
        raise ValidationError("Invite code must not be empty")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    user_id: str,
    role: str,
    secret: str,
    algorithm: str = "HS256",
    expire_minutes: int = 60 * 24 * 7,
) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user_id,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=algorithm)


def decode_access_token(
    token: str,
    *,
    secret: str,
    algorithm: str = "HS256",
) -> dict[str, Any]:
    try:
        payload = jwt.decode(token, secret, algorithms=[algorithm])
    except jwt.PyJWTError as exc:
        raise AuthError("Invalid or expired authentication token") from exc
    if not payload.get("sub"):
        raise AuthError("Malformed authentication token")
    return payload


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def verify_csrf_token(cookie_token: str | None, header_token: str | None) -> None:
    if not cookie_token or not header_token:
        raise PermissionDeniedError("Missing CSRF token")
    if not hmac.compare_digest(cookie_token, header_token):
        raise PermissionDeniedError("Invalid CSRF token")


def _derive_aes256_key(master_key: str) -> bytes:
    """Accept 64-char hex or base64 encoding representing exactly 32 raw bytes."""
    raw = master_key.strip()
    if len(raw) == 64:
        try:
            key = bytes.fromhex(raw)
            if len(key) == 32:
                return key
        except ValueError:
            pass
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception as exc:
        raise ValidationError("Invalid BYOK master key encoding") from exc
    if len(key) != 32:
        raise ValidationError("BYOK master key must decode to exactly 32 bytes")
    return key


def encrypt_api_key(plaintext: str, master_key: str, *, aad: bytes | None = None) -> bytes:
    secret = plaintext.strip()
    if not secret:
        raise ValidationError("API key must not be empty")
    return encrypt_secret(secret, master_key, aad=aad)


def encrypt_secret(plaintext: str, master_key: str, *, aad: bytes | None = None) -> bytes:
    """Encrypt a UTF-8 value exactly as supplied, including whitespace or empty strings."""
    key = _derive_aes256_key(master_key)
    nonce = os.urandom(_GCM_NONCE_LEN)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return nonce + ciphertext


def decrypt_api_key(blob: bytes, master_key: str, *, aad: bytes | None = None) -> str:
    if len(blob) <= _GCM_NONCE_LEN:
        raise ValidationError("Corrupted encrypted API key payload")
    key = _derive_aes256_key(master_key)
    nonce, ciphertext = blob[:_GCM_NONCE_LEN], blob[_GCM_NONCE_LEN:]
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise AuthError("Failed to decrypt API key (key mismatch or tampered data)") from exc
    return plaintext.decode("utf-8")


def mask_api_key(plaintext: str) -> str:
    trimmed = plaintext.strip()
    if len(trimmed) <= 8:
        return "*" * max(4, len(trimmed))
    return f"{trimmed[:3]}...{trimmed[-4:]}"
