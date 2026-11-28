import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Any, Optional

from app.core.errors import RateLimitError, UnauthorizedError, ValidationError

PBKDF2_ITERATIONS = 310_000
_COMMON_PASSWORDS = {
    "password", "password1", "password123", "passw0rd", "1234567890", "qwertyuiop",
    "letmein123", "welcome123", "admin12345", "iloveyou123", "changeme123",
}


# --------------------------------------------------------------------------- #
# Passwords
# --------------------------------------------------------------------------- #
def validate_password_strength(password: str) -> None:
    if not isinstance(password, str) or len(password) < 10:
        raise ValidationError("Password must be at least 10 characters long.")
    if len(password) > 256:
        raise ValidationError("Password is too long.")
    classes = sum(
        bool(re.search(p, password)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]")
    )
    if classes < 3 or password.lower() in _COMMON_PASSWORDS:
        raise ValidationError(
            "Password is too weak. Use 10+ characters mixing upper/lower case, digits and symbols."
        )


def hash_password(password: str, salt: Optional[bytes] = None, iterations: Optional[int] = None) -> str:
    iterations = iterations or PBKDF2_ITERATIONS
    if salt is None:
        salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def password_needs_rehash(encoded: str) -> bool:
    try:
        return int(encoded.split("$")[1]) < PBKDF2_ITERATIONS
    except Exception:
        return True


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iter_str, salt_b64, hash_b64 = encoded.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iter_str))
        return hmac.compare_digest(candidate, expected)
    except Exception:
        return False


# A pre-computed hash used to equalise timing for unknown e-mail addresses.
DUMMY_HASH = hash_password("not-a-real-password", salt=b"\x00" * 16)


# --------------------------------------------------------------------------- #
# Tokens (HS256 JWT) and one-time secrets
# --------------------------------------------------------------------------- #
def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(payload: dict, secret_key: str, ttl_seconds: int = 28800) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    claims = {**payload, "iat": now, "exp": now + ttl_seconds, "jti": secrets.token_hex(12)}
    h = _b64url_encode(json.dumps(header, separators=(",", ":")).encode())
    c = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret_key.encode(), f"{h}.{c}".encode("ascii"), hashlib.sha256).digest()
    return f"{h}.{c}.{_b64url_encode(sig)}"


def decode_access_token(token: str, secret_key: str) -> dict:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise UnauthorizedError("Malformed authentication token.")
        h, c, s = parts
        header = json.loads(_b64url_decode(h))
        if header.get("alg") != "HS256":
            raise UnauthorizedError("Unsupported token algorithm.")
        expected = hmac.new(secret_key.encode(), f"{h}.{c}".encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(s)):
            raise UnauthorizedError("Invalid token signature.")
        claims = json.loads(_b64url_decode(c))
        if int(claims.get("exp", 0)) < int(time.time()):
            raise UnauthorizedError("Session has expired. Please sign in again.")
        return claims
    except UnauthorizedError:
        raise
    except Exception as exc:
        raise UnauthorizedError("Unable to verify authentication token.") from exc


def new_one_time_token() -> tuple:
    """Return (token_to_send, sha256_to_store)."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Hashing primitives used by the ledger
# --------------------------------------------------------------------------- #
def compute_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def compute_mac(key: str, message: str) -> str:
    return hmac.new(key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------- #
# Rate limiting (in-process sliding window)
# --------------------------------------------------------------------------- #
class RateLimiter:
    """Sliding-window limiter. In-memory: per worker process (see README)."""

    def __init__(self) -> None:
        self._hits: dict = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window_seconds:
                q.popleft()
            if len(q) >= limit:
                retry = int(window_seconds - (now - q[0])) + 1
                raise RateLimitError("Too many attempts. Please try again later.", retry_after=retry)
            q.append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = RateLimiter()
