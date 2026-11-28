"""Small request-validation helpers. Every failure is a 422 ValidationError."""
import math
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from app.core.errors import ValidationError

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")


def require_dict(body: Any) -> dict:
    if not isinstance(body, dict):
        raise ValidationError("Request body must be a JSON object.")
    return body


def text(body: dict, key: str, *, required: bool = True, max_len: int = 2000, default: str = "") -> str:
    value = body.get(key, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise ValidationError(f"'{key}' must be a string.", {"field": key})
    value = value.strip()
    if required and not value:
        raise ValidationError(f"'{key}' is required.", {"field": key})
    if len(value) > max_len:
        raise ValidationError(f"'{key}' must be at most {max_len} characters.", {"field": key})
    return value


def email(body: dict, key: str = "email") -> str:
    value = text(body, key, max_len=320).lower()
    if not EMAIL_RE.match(value):
        raise ValidationError("A valid email address is required.", {"field": key})
    return value


def number(
    body: dict,
    key: str,
    *,
    required: bool = True,
    default: Optional[float] = None,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
    exclusive_min: bool = False,
) -> Optional[float]:
    if key not in body or body[key] is None or body[key] == "":
        if required and default is None:
            raise ValidationError(f"'{key}' is required.", {"field": key})
        return default
    value = body[key]
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValidationError(f"'{key}' must be a number.", {"field": key})
    try:
        value = float(value)
    except ValueError:
        raise ValidationError(f"'{key}' must be a number.", {"field": key})
    if math.isnan(value) or math.isinf(value):
        raise ValidationError(f"'{key}' must be a finite number.", {"field": key})
    if minimum is not None and (value <= minimum if exclusive_min else value < minimum):
        raise ValidationError(f"'{key}' must be {'greater than' if exclusive_min else 'at least'} {minimum}.", {"field": key})
    if maximum is not None and value > maximum:
        raise ValidationError(f"'{key}' must be at most {maximum}.", {"field": key})
    return round(value, 4)


def integer(body: dict, key: str, *, default: Optional[int] = None, minimum: int = 0, maximum: int = 10**6) -> int:
    value = number(body, key, required=default is None, default=default, minimum=minimum, maximum=maximum)
    if value != int(value):
        raise ValidationError(f"'{key}' must be a whole number.", {"field": key})
    return int(value)


def choice(body: dict, key: str, allowed: Iterable[str], *, default: Optional[str] = None) -> str:
    allowed = tuple(allowed)
    value = body.get(key, default)
    if value is None or value == "":
        if default is None:
            raise ValidationError(f"'{key}' is required.", {"field": key})
        value = default
    if value not in allowed:
        raise ValidationError(f"'{key}' must be one of: {', '.join(allowed)}.", {"field": key})
    return value


def parse_iso(value: str, key: str = "date") -> datetime:
    if not isinstance(value, str) or not value:
        raise ValidationError(f"'{key}' must be an ISO-8601 date-time.", {"field": key})
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError(f"'{key}' must be an ISO-8601 date-time.", {"field": key})
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_datetime(body: dict, key: str) -> str:
    return parse_iso(text(body, key, max_len=64), key).isoformat()


def query_int(query: dict, key: str, default: int, minimum: int, maximum: int) -> int:
    raw = query.get(key, [None])[0]
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValidationError(f"'{key}' must be an integer.", {"field": key})
    return max(minimum, min(maximum, value))
