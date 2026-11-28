from typing import Any, Optional


class AppError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "BAD_REQUEST",
        details: Optional[dict] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details or {}


class ValidationError(AppError):
    def __init__(self, message: str, details: Optional[dict] = None) -> None:
        super().__init__(message, status_code=422, code="VALIDATION_ERROR", details=details)


class UnauthorizedError(AppError):
    def __init__(self, message: str = "Authentication required.") -> None:
        super().__init__(message, status_code=401, code="UNAUTHORIZED")


class ForbiddenError(AppError):
    def __init__(self, message: str = "You do not have permission to perform this action.") -> None:
        super().__init__(message, status_code=403, code="FORBIDDEN")


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found.") -> None:
        super().__init__(message, status_code=404, code="NOT_FOUND")


class ConflictError(AppError):
    def __init__(self, message: str = "State conflict detected.", details: Optional[dict] = None) -> None:
        super().__init__(message, status_code=409, code="CONFLICT", details=details)


class PayloadTooLargeError(AppError):
    def __init__(self, message: str = "Request body is too large.") -> None:
        super().__init__(message, status_code=413, code="PAYLOAD_TOO_LARGE")


class RateLimitError(AppError):
    def __init__(self, message: str = "Too many requests. Please slow down.", retry_after: int = 60) -> None:
        super().__init__(message, status_code=429, code="RATE_LIMITED", details={"retry_after": retry_after})
        self.retry_after = retry_after
