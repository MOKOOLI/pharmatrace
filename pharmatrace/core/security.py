"""Security primitives built on the Python standard library only.

* Password hashing: PBKDF2-HMAC-SHA256 with per-user salt.
* Tokens: compact HMAC-SHA256 signed tokens with strict claim validation.
* RBAC: explicit role -> permission map, deny by default.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import time
from enum import Enum

PBKDF2_ITERATIONS = 600_000
MAX_TOKEN_LENGTH = 4096
MAX_PBKDF2_ITERATIONS = 10_000_000


class Role(str, Enum):
    REGULATOR = "regulator"
    MANUFACTURER = "manufacturer"
    DISTRIBUTOR = "distributor"
    PHARMACY = "pharmacy"


PERMISSIONS: dict[Role, set[str]] = {
    Role.REGULATOR: {"drug:approve", "audit:read", "ledger:verify", "anomaly:read"},
    Role.MANUFACTURER: {"drug:register", "unit:create", "unit:transfer"},
    Role.DISTRIBUTOR: {"unit:transfer"},
    Role.PHARMACY: {"unit:transfer", "unit:dispense"},
}


class AuthError(Exception):
    """Raised for any authentication / authorization failure."""


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    if not 1 <= iterations <= MAX_PBKDF2_ITERATIONS:
        raise ValueError("invalid PBKDF2 iteration count")
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Verify a stored password hash without trusting its encoded parameters."""
    try:
        algo, iters_text, salt_hex, hash_hex = encoded.split("$")
        iterations = int(iters_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        if (algo != "pbkdf2_sha256" or not 1 <= iterations <= MAX_PBKDF2_ITERATIONS
                or len(salt) != 16 or len(expected) != hashlib.sha256().digest_size):
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class TokenSigner:
    def __init__(self, secret: str | None = None, ttl_seconds: int = 3600):
        self.secret = (secret or secrets.token_hex(32)).encode()
        if not self.secret:
            raise ValueError("token signing secret must not be empty")
        if ttl_seconds <= 0:
            raise ValueError("token lifetime must be positive")
        self.ttl = ttl_seconds

    def issue(self, user_id: str, role: Role, org_id: str) -> str:
        if not user_id or not org_id:
            raise ValueError("token subject and organization are required")
        if not isinstance(role, Role):
            role = Role(role)
        payload = {"sub": user_id, "role": role.value, "org": org_id,
                   "exp": int(time.time()) + self.ttl, "jti": secrets.token_hex(8)}
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        sig = _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def verify(self, token: str) -> dict:
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise AuthError("malformed token")
        try:
            body, sig = token.split(".")
            if not body or not sig:
                raise ValueError("empty token component")
            expected = _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(sig, expected):
                raise AuthError("invalid signature")
            payload = json.loads(_unb64(body))
        except AuthError:
            raise
        except (ValueError, TypeError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError):
            raise AuthError("malformed token") from None

        if not isinstance(payload, dict):
            raise AuthError("malformed token claims")
        if not isinstance(payload.get("sub"), str) or not payload["sub"]:
            raise AuthError("invalid token subject")
        if not isinstance(payload.get("org"), str) or not payload["org"]:
            raise AuthError("invalid token organization")
        if payload.get("role") not in {r.value for r in Role}:
            raise AuthError("unknown role")
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, int) or exp <= int(time.time()):
            raise AuthError("token expired or has invalid expiry")
        if not isinstance(payload.get("jti"), str) or not payload["jti"]:
            raise AuthError("invalid token identifier")
        return payload


def require(claims: dict, permission: str) -> None:
    try:
        role = Role(claims["role"])
    except (KeyError, ValueError, TypeError):
        raise AuthError("invalid role claim") from None
    if permission not in PERMISSIONS.get(role, set()):
        raise AuthError(f"role '{role.value}' lacks permission '{permission}'")
